"""FIFO writes per bot, with separate capacity for live traffic and imports.

Callers submit an op (a function of the connection) and await its future. The
writer takes the first queued op plus whatever else is already waiting (up to
max_batch), runs them in one transaction on its own connection inside a worker
thread, so the event loop never waits on the disk. Retry individual operations
after a rolled-back batch. On connection errors the commit outcome can be
unknown, so callers must recover from the persisted checkpoint instead.
"""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor

import psycopg

from store import postgres_pool

log = logging.getLogger(__name__)


class WriterPool:
    """Each bot gets its own queue. Only active transactions use a thread and a DB session."""

    def __init__(self, store, name, parallelism=4, *, max_batch=500):
        self.store = store
        self.name = name
        self.max_batch = max_batch
        # SQLite serializes writes to the file. More threads would only wait on its lock.
        limit = parallelism if store.is_postgres else 1
        self.executor = ThreadPoolExecutor(max_workers=limit, thread_name_prefix=name)
        self.pool = postgres_pool(store.path, min_size=0, max_size=limit) if store.is_postgres else None

    def open(self, bot_id):
        writer = Writer(self.store.open_writer(pool=self.pool), self.max_batch, executor=self.executor)
        writer.start(f"{self.name}:{bot_id}")
        return writer

    def close(self):
        # The supervisor drains each bot's writers before shutting down shared resources.
        self.executor.shutdown()
        if self.pool is not None:
            self.pool.close()


class Writer:
    def __init__(self, conn, max_batch=500, *, executor=None):
        self.conn = conn
        self.max_batch = max_batch
        self.executor = executor
        self.queue = asyncio.Queue()
        self.task = None
        self.closed = False

    def start(self, name):
        self.task = asyncio.create_task(self.run(), name=name)

    def submit(self, op):
        if self.closed:
            raise RuntimeError("Writer is closed")
        future = asyncio.get_running_loop().create_future()
        self.queue.put_nowait((op, future))
        return future

    async def run(self):
        while True:
            batch = [await self.queue.get()]
            while len(batch) < self.max_batch and not self.queue.empty():
                batch.append(self.queue.get_nowait())
            try:
                await self._apply(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    async def _apply(self, batch):
        live = [(op, future) for op, future in batch if not future.cancelled()]
        if not live:
            return
        loop = asyncio.get_running_loop()
        try:
            results = await loop.run_in_executor(self.executor, self._transaction, [op for op, _ in live])
        except Exception as exc:
            # An interrupted COMMIT has an unknown outcome. Only split a batch
            # after a definite rollback, never replay a lost connection here.
            if len(live) > 1 and not isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
                for item in live:
                    await self._apply([item])
                return
            log.warning("Database operation failed (%s)", type(exc).__name__)
            for _, future in live:
                if not future.done():
                    future.set_exception(exc)
            return
        for (_, future), result in zip(live, results):
            if not future.done():
                future.set_result(result)

    def _transaction(self, ops):
        with self.conn:
            return [op(self.conn) for op in ops]

    async def close(self):
        self.closed = True
        await self.queue.join()
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.conn.close()
