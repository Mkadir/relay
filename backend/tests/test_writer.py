import asyncio
import sqlite3

import psycopg
import pytest

from writer import Writer


async def test_uncertain_commit_is_not_replayed(writer, store):
    calls = []

    def uncertain(conn):
        calls.append(1)
        raise psycopg.OperationalError("connection broken during commit")

    with pytest.raises(psycopg.OperationalError):
        await writer.submit(uncertain)
    assert len(calls) == 1
    await writer.submit(insert_gap("recovered"))
    assert store.one("SELECT reason FROM gaps")[0] == "recovered"


def insert_gap(reason):
    return lambda c: c.execute("INSERT INTO gaps(bot_id, scope, reason) VALUES ('b','common',?)", (reason,))


async def test_batch_commits_together(store):
    w = Writer(store.open_writer())
    task = asyncio.create_task(w.run())
    await asyncio.gather(*[w.submit(insert_gap(str(i))) for i in range(3)])
    assert store.one("SELECT COUNT(*) c FROM gaps")["c"] == 3
    await w.close()
    task.cancel()


async def test_bad_op_is_isolated(store):
    w = Writer(store.open_writer())
    task = asyncio.create_task(w.run())
    good = w.submit(insert_gap("ok"))
    bad = w.submit(lambda c: c.execute("INSERT INTO no_such_table VALUES (1)"))
    await good
    with pytest.raises(sqlite3.OperationalError):
        await bad
    assert store.one("SELECT COUNT(*) c FROM gaps")["c"] == 1
    await w.close()
    task.cancel()


async def test_failed_op_leaves_no_partial_writes(store):
    w = Writer(store.open_writer())
    task = asyncio.create_task(w.run())

    def op(c):
        c.execute("INSERT INTO gaps(bot_id, scope, reason) VALUES ('b','common','half')")
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        await w.submit(op)
    assert store.one("SELECT COUNT(*) c FROM gaps")["c"] == 0
    await w.close()
    task.cancel()
