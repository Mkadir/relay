import asyncio
from types import SimpleNamespace

import pytest
from telethon import errors

import listeners as listeners_module
from history_restore import request_messages
from listeners import Listeners, RelayClient


async def test_only_history_surfaces_short_flood_waits(monkeypatch):
    # Exercise Telethon's real RPC/retry path without opening a connection.
    client = RelayClient(None, 1, "hash", receive_updates=False, flood_sleep_threshold=60)
    started = asyncio.Event()
    response = asyncio.get_running_loop().create_future()

    def send(request, ordered=False):
        assert client.flood_sleep_threshold == 0
        started.set()
        return response

    monkeypatch.setattr(client._sender, "send", send)
    task = asyncio.create_task(request_messages(client, [1]))
    try:
        await asyncio.wait_for(started.wait(), 2)
        # Concurrent live requests retain the original auto-sleep policy.
        assert client.flood_sleep_threshold == 60
        response.set_exception(errors.FloodWaitError(request=None, capture=30))
        with pytest.raises(errors.FloodWaitError) as raised:
            await asyncio.wait_for(task, 2)
        assert raised.value.seconds == 30
        assert client.flood_sleep_threshold == 60
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.disconnect()


async def test_client_is_pull_only(store):
    made = {}

    class Fake:
        def __init__(self, *a, **kw):
            made.update(kw)
            self.handlers = []

        def on(self, *a):
            self.handlers.append(a)
            return lambda f: f

        def add_event_handler(self, *a):
            self.handlers.append(a)

        async def start(self, **kw):
            raise RuntimeError("stop here")

        async def disconnect(self):
            pass

    def factory(*a, **kw):
        made["instance"] = Fake(*a, **kw)
        return made["instance"]

    ls = Listeners(store, 1, "h", bytes(32), client_factory=factory)
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n',?)", ls.seal("1:x"))
    await ls.listen(store.one("SELECT * FROM bots WHERE id='b'"))
    assert made["receive_updates"] is False
    assert made["flood_sleep_threshold"] == 60  # short FloodWaits are awaited, not raised
    assert made["instance"].handlers == []


def make(store, outcomes, sleep):
    """Listeners whose connection attempts return the given outcomes in turn."""
    ls = Listeners(store, 1, "h", bytes(32), sleep=sleep)
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n',?)", ls.seal("1:x"))
    calls = iter(outcomes)

    async def listen(row):
        outcome = next(calls)
        store.status("b", "error", "xato")
        return outcome
    ls.listen = listen
    return ls


async def test_failed_connections_are_retried_with_growing_waits(store):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)
    ls = make(store, ["failed", "failed", "disconnected", "failed", "failed", "failed", "failed", "fatal"], sleep)
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    await asyncio.wait_for(ls.tasks["b"], 2)
    # A connection that worked ("disconnected") starts the wait over; the last wait repeats.
    assert waits == [5, 15, 5, 5, 15, 60, 300]
    assert "b" not in ls.tasks
    kinds = [r["kind"] for r in store.all("SELECT kind FROM bot_events WHERE bot_id='b'")]
    assert kinds.count("retry") == 7


async def test_waiting_bot_shows_when_it_retries(store):
    started = asyncio.Event()

    async def sleep(seconds):
        started.set()
        await asyncio.Event().wait()
    ls = make(store, ["failed"], sleep)
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    await asyncio.wait_for(started.wait(), 2)
    row = store.one("SELECT status, last_error FROM bots WHERE id='b'")
    assert row["status"] == "error" and row["last_error"] == "xato · 5 soniyadan keyin qayta ulaniladi"
    await ls.stop("b")


async def test_start_during_a_wait_connects_now(store):
    waiting = asyncio.Event()

    async def sleep(seconds):
        waiting.set()
        await asyncio.Event().wait()  # never ends by itself
    ls = make(store, ["failed", "fatal"], sleep)
    row = store.one("SELECT * FROM bots WHERE id='b'")
    ls.start(row)
    await asyncio.wait_for(waiting.wait(), 2)
    task = ls.tasks["b"]
    ls.start(row)  # the panel's "Ishga tushirish" button
    await asyncio.wait_for(task, 2)
    assert "b" not in ls.tasks


async def test_stop_during_a_wait_sticks(store):
    waiting = asyncio.Event()

    async def sleep(seconds):
        waiting.set()
        await asyncio.Event().wait()
    ls = make(store, ["failed"], sleep)
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    await asyncio.wait_for(waiting.wait(), 2)
    await ls.stop("b")
    assert "b" not in ls.tasks and "b" not in ls.retry_now
    assert store.one("SELECT status FROM bots WHERE id='b'")["status"] == "stopped"


async def test_a_bad_token_is_not_retried(store):
    class Fake:
        def __init__(self, *a, **kw):
            pass

        async def start(self, **kw):
            raise errors.AccessTokenInvalidError(request=None)

        async def disconnect(self):
            pass

    async def sleep(seconds):
        raise AssertionError("must not wait to retry")
    ls = Listeners(store, 1, "h", bytes(32), client_factory=Fake, sleep=sleep)
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n',?)", ls.seal("1:x"))
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    await asyncio.wait_for(ls.tasks["b"], 2)
    row = store.one("SELECT status, last_error FROM bots WHERE id='b'")
    assert row["status"] == "error" and "AccessTokenInvalidError" in row["last_error"]
    assert "tokenni" in row["last_error"]


async def test_a_failing_connection_comes_back(store):
    """The real listen(): a network error, then a fatal one, through the supervisor."""
    attempts = []

    class Fake:
        def __init__(self, *a, **kw):
            pass

        async def start(self, **kw):
            attempts.append(1)
            if len(attempts) == 1:
                raise ConnectionError("tarmoq yo'q")
            raise errors.ApiIdInvalidError(request=None)

        async def disconnect(self):
            pass

    waits = []

    async def sleep(seconds):
        waits.append(seconds)
    ls = Listeners(store, 1, "h", bytes(32), client_factory=Fake, sleep=sleep)
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n',?)", ls.seal("1:x"))
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    await asyncio.wait_for(ls.tasks["b"], 2)
    assert len(attempts) == 2 and waits == [listeners_module.RETRY_DELAYS[0]]


@pytest.mark.parametrize("failure", ["exception", "return", "cancel"])
async def test_worker_exit_restarts_without_parallel_outboxes(store, monkeypatch, failure):
    class Client:
        def __init__(self, *args, **kwargs):
            self.disconnected = asyncio.get_running_loop().create_future()

        async def start(self, **kwargs):
            pass

        async def get_me(self):
            return SimpleNamespace(bot=True, id=1)

        async def disconnect(self):
            if not self.disconnected.done():
                self.disconnected.set_result(None)

    started_again = asyncio.Event()
    active, attempts, waits = [], [], []

    async def idle(*args, **kwargs):
        await asyncio.Event().wait()

    async def outbox(client, *args):
        active.append(client)
        attempts.append(len(active))
        try:
            if len(attempts) == 1:
                if failure == "exception":
                    raise RuntimeError("not shown to the admin")
                if failure == "cancel":
                    raise asyncio.CancelledError
                return
            started_again.set()
            await idle()
        finally:
            active.remove(client)

    async def sleep(delay):
        waits.append((delay, store.one("SELECT status FROM bots")["status"], len(active)))

    for name in ("reconcile", "restore", "backfill_media"):
        monkeypatch.setattr(listeners_module, name, idle)
    monkeypatch.setattr(listeners_module, "run_outbox", outbox)
    ls = Listeners(store, 1, "h", bytes(32), client_factory=Client, sleep=sleep)
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n',?)", ls.seal("1:x"))
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    try:
        await asyncio.wait_for(started_again.wait(), 2)
        assert waits == [(5, "error", 0)]
        assert attempts == [1, 1]
        assert store.one("SELECT status FROM bots")["status"] == "running"
        detail = store.one("SELECT detail FROM bot_events WHERE kind='worker_error'")["detail"]
        assert "outbox" in detail and "not shown" not in detail
    finally:
        await ls.stop("b")
    assert not active and not ls.tasks and not ls.clients
    assert store.one("SELECT status FROM bots")["status"] == "stopped"


async def test_supervisor_retries_even_when_database_status_writes_fail(store, monkeypatch):
    waits = []
    original_one, original_write = store.one, store.write

    def unavailable(*args):
        raise ConnectionError("database offline")

    async def sleep(seconds):
        waits.append(seconds)
        monkeypatch.setattr(store, "one", original_one)
        monkeypatch.setattr(store, "write", original_write)

    ls = make(store, ["fatal"], sleep)
    ls.start(store.one("SELECT * FROM bots WHERE id='b'"))
    monkeypatch.setattr(store, "one", unavailable)
    monkeypatch.setattr(store, "write", unavailable)
    await asyncio.wait_for(ls.tasks["b"], 2)
    assert waits == [5]
    assert store.one("SELECT last_error FROM bots")["last_error"] == "xato"

async def test_each_bot_owns_and_drains_two_independent_queues(store, monkeypatch):
    from threading import Event

    class Client:
        def __init__(self, *args, **kwargs):
            self.disconnected = asyncio.get_running_loop().create_future()

        async def start(self, bot_token):
            self.id = int(bot_token.split(":")[0])

        async def get_me(self):
            return SimpleNamespace(bot=True, id=self.id)

        async def disconnect(self):
            pass

    queues = {}
    ready = asyncio.Event()

    def capture(kind, bot_position, writer_position):
        async def worker(*args, **kwargs):
            queues[args[bot_position], kind] = args[writer_position]
            if len(queues) == 8:
                ready.set()
            await asyncio.Event().wait()
        return worker

    for kind in ("reconcile", "backfill_media", "run_outbox"):
        monkeypatch.setattr(listeners_module, kind, capture(kind, 3, 2))
    monkeypatch.setattr(listeners_module, "restore", capture("restore", 2, 3))
    ls = Listeners(store, 1, "h", bytes(32), client_factory=Client)
    release, entered = Event(), Event()

    def slow(conn):
        entered.set()
        assert release.wait(5)
        conn.execute("INSERT INTO notes(user_id, text) VALUES ('7', 'committed')")

    try:
        for bot in ("1", "2"):
            store.write("INSERT INTO bots(id, name, token_enc) VALUES (?, 'bot', ?)", bot, ls.seal(bot + ":test"))
            ls.start(store.one("SELECT * FROM bots WHERE id=?", bot))
        await asyncio.wait_for(ready.wait(), 3)
        assert len(set(queues.values())) == 4
        for bot in ("1", "2"):
            assert queues[bot, "reconcile"] is queues[bot, "run_outbox"]
            assert queues[bot, "restore"] is queues[bot, "backfill_media"]
            assert queues[bot, "restore"].executor is not queues[bot, "reconcile"].executor
        old = queues["1", "restore"]
        pending = old.submit(slow)
        assert await asyncio.to_thread(entered.wait, 2)
        stopping = asyncio.create_task(ls.stop("1"))
        await asyncio.wait_for(queues["2", "reconcile"].submit(lambda c: c.execute("SELECT 1")), 2)
        assert not stopping.done()
        release.set()
        await asyncio.wait_for(stopping, 2)
        await pending
        assert store.one("SELECT text FROM notes")[0] == "committed"
        assert old.closed and old.task.done()
        with pytest.raises(RuntimeError, match="closed"):
            old.submit(slow)
        assert not queues["2", "restore"].closed
    finally:
        release.set()
        await ls.close()
    assert all(q.closed and q.task.done() for q in queues.values())
