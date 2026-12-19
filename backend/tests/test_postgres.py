"""Opt-in real PostgreSQL tests. Only touch a new, unique schema per test."""
import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from threading import Barrier, Event
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from telethon.tl import types

from broadcasts import NewBroadcast, audience_version, enqueue_campaign
import history_restore
from message_sync import pull_once
from migrate_sqlite_to_postgres import BATCH_SIZE, TABLES, migrate
from store import Store, payload_hash
from tests.tl import FakeClient, diff, msg, state
from writer import Writer, WriterPool

AUTH = {"Authorization": "Bearer k"}


@pytest.fixture
def pg_url():
    url = os.getenv("RELAY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set RELAY_TEST_DATABASE_URL to a disposable PostgreSQL database")
    schema = "relay_test_" + uuid4().hex
    options = urlencode({"options": "-csearch_path=" + schema})
    dsn = url + ("&" if "?" in url else "?") + options
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            with psycopg.connect(dsn) as check:
                assert check.execute("SELECT current_schema()").fetchone()[0] == schema
            yield dsn
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def pg_store(pg_url):
    store = Store(pg_url)
    with closing(store.db):
        yield store


def test_manual_archive_stats_and_file_filters_on_postgres(pg_url, monkeypatch):
    import app
    monkeypatch.setenv("DATABASE_URL", pg_url)
    monkeypatch.setenv("ADMIN_API_KEY", "k")
    monkeypatch.setenv("ENCRYPTION_KEY", "00" * 32)
    with TestClient(app.app) as client:
        archive = app.app.state.store
        archive.write("""INSERT INTO bots(id,name,token_enc,telegram_id) VALUES ('a','Bot','x','1'),('b','Empty','x','2')""")
        archive.write("INSERT INTO users(bot_id,user_id) VALUES ('a','42'),('b','42')")
        archive.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,media_type,media_json)
                         VALUES ('a','42','42','4','MessageMediaDocument','{"type":"audio"}'),
                                ('a','42','42','5','MessageMediaDocument','legacy data')""")
        report = client.post("/api/statistics/refresh", headers=AUTH).json()["snapshot"]
        assert report["engine"] == "PostgreSQL" and report["totals"]["users"] == 1
        assert report["totals"]["messages"] == 2 and report["totals"]["contacts"] == 2
        sizes = {r["name"]: r for r in report["tables"]}
        assert set(sizes) == set(TABLES)
        assert sizes["users"]["rows"] == sizes["messages"]["rows"] == 2 and sizes["notes"]["rows"] == 0
        assert report["database_bytes"] >= report["tables_bytes"] == sum(r["total_bytes"] for r in sizes.values())
        assert sizes["messages"]["total_bytes"] == archive.one("SELECT pg_total_relation_size('messages')")[0]
        assert all(r["total_bytes"] == r["data_bytes"] + r["index_bytes"] for r in sizes.values())
        assert [r["message_id"] for r in client.get("/api/media?kind=audio", headers=AUTH).json()["items"]] == ["4"]
    with TestClient(app.app) as reopened:
        assert reopened.get("/api/statistics", headers=AUTH).json()["snapshot"] == report


async def test_reconnect_and_replay_from_persisted_cursor(pg_store, pg_url):
    store = pg_store
    writer = Writer(store.open_writer())
    task = asyncio.create_task(writer.run())
    try:
        await pull_once(FakeClient([state(10), diff([msg(1, 7)], pts=11)]), store, writer, "b")
        # Close this test's own pinned connection, including its uncommitted write.
        with psycopg.connect(pg_url, autocommit=True) as other:
            with pytest.raises(psycopg.OperationalError):
                with store.db:
                    pid = store.one("SELECT pg_backend_pid()")[0]
                    store.db.execute("UPDATE cursors SET pts=999")
                    assert other.execute("SELECT pg_terminate_backend(%s, 2000)", (pid,)).fetchone()[0]
        assert store.one("SELECT pts FROM cursors")[0] == 11
        client = FakeClient([diff([msg(2, 7)], pts=12)])
        await pull_once(client, store, writer, "b")
        assert client.requests[0].pts == 11
        assert store.one("SELECT pts FROM cursors")[0] == 12
        assert store.one("SELECT COUNT(*) FROM messages")[0] == 2
    finally:
        await writer.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_concurrent_confirmations_create_one_campaign(pg_store):
    pg_store.write("INSERT INTO bots(id,name,token_enc) VALUES ('b','Bot','x')")
    pg_store.write("INSERT INTO users(bot_id,user_id) VALUES ('b','1'),('b','2')")
    data = NewBroadcast(bot="b", text="hello", audience={"kind": "all"}, request_id="pg-concurrent-request",
                        audience_version="0" * 64)
    data.audience_version = audience_version(data, ["1", "2"])
    ready = Barrier(4, timeout=5)

    def confirm():
        ready.wait()
        return enqueue_campaign(pg_store, data)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(confirm) for _ in range(4)]
        results = [f.result(timeout=10) for f in futures]
    assert all(r == results[0] for r in results)
    assert pg_store.one("SELECT COUNT(*) FROM campaigns")[0] == 1
    assert pg_store.one("SELECT COUNT(*) FROM outbox")[0] == 2


async def test_adaptive_packed_import_preserves_concurrent_postgres_message(pg_store):
    from history_control import HistoryControl

    store = pg_store
    pool = WriterPool(store, "history", max_batch=1)
    writer = pool.open("b")
    control = HistoryControl()
    control.live_finished("empty", 30, False)
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('b',800,800,'running')")
    store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text)
                   SELECT 'b','7','7',i::text,'live' FROM generate_series(1,800) i WHERE i NOT IN (1,301,790)""")

    async def request(page):
        assert [i.id for i in page.id] == [1, 301, 790]
        store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text)
                       VALUES('b','7','7','301','live')""")
        return SimpleNamespace(messages=[msg(i.id, 7, "archive") for i in page.id], users=[])

    async def stop(_):
        raise asyncio.CancelledError

    try:
        with pytest.raises(asyncio.CancelledError):
            await history_restore.restore(request, store, "b", writer, sleep=stop, control=control)
        row = history_restore.status(store, "b")
        assert (row["next_id"], row["skipped_ids"], row["added_messages"]) == (0, 797, 2)
        assert store.one("SELECT count(*) FROM messages WHERE text='live'")[0] == 798
        assert control.metrics(row)["efficiency"] == 66.7
    finally:
        await writer.close()
        pool.close()


async def test_history_upgrade_and_precheck_on_postgres(pg_url):
    with psycopg.connect(pg_url) as conn:
        conn.execute("""CREATE TABLE history_restore (
            bot_id TEXT PRIMARY KEY, upper_id BIGINT NOT NULL, next_id BIGINT NOT NULL,
            state TEXT NOT NULL, added_users BIGINT NOT NULL DEFAULT 0,
            added_messages BIGINT NOT NULL DEFAULT 0, retry_at DOUBLE PRECISION NOT NULL DEFAULT 0, error TEXT
        )""")
        conn.execute("""INSERT INTO history_restore(bot_id,upper_id,next_id,state,added_messages)
                        VALUES ('a',801,401,'running',320)""")
    store = Store(pg_url)
    pool = WriterPool(store, "history", max_batch=1)
    writer = pool.open("a")
    store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text)
                   SELECT 'a','7','7',i::text,'live' FROM generate_series(1,401) i WHERE i<>5""")
    client = FakeClient([SimpleNamespace(messages=[msg(5, 7)], users=[])])

    async def step(delay):
        if history_restore.status(store, "a")["state"] != "running":
            raise asyncio.CancelledError

    try:
        await writer.submit(lambda c: history_restore.record_wait(c, "a", 401, 30))
        assert history_restore.status(store, "a")["retry_in"] > 0
        assert store.one("SELECT COUNT(*) FROM bot_events WHERE kind='flood_wait'")[0] == 1
        store.write("UPDATE history_restore SET retry_at=0 WHERE bot_id='a'")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(history_restore.restore(client, store, "a", writer, sleep=step), 5)
        assert [[item.id for item in request.id] for request in client.requests] == [[5]]
        row = history_restore.status(store, "a")
        assert (row["state"], row["next_id"], row["added_messages"]) == ("complete", 0, 321)
        assert (row["skipped_ids"], row["skipped_batches"], row["wait_count"]) == (400, 2, 1)
        assert store.one("SELECT COUNT(*) FROM messages WHERE text='live'")[0] == 400
        assert store.one("SELECT to_regclass('messages_restore_lookup') IS NOT NULL")[0]
    finally:
        await writer.close()
        pool.close()
        store.db.close()


def test_postgres_history_pause_and_counters(pg_store):
    store = pg_store
    store.write("INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES ('b', 200, 200, 'running')")
    result = SimpleNamespace(messages=[msg(i, i % 2 + 1) for i in range(1, 201)], users=[])
    history_restore.pause(store, "b")
    with store.db:
        history_restore.save_batch(store.db, "b", 200, 1, result)
    assert store.one("SELECT COUNT(*) FROM messages")[0] == 0
    history_restore.begin(store, "b")
    with store.db:
        history_restore.save_batch(store.db, "b", 200, 1, result)
        history_restore.save_batch(store.db, "b", 200, 1, result)
    row = history_restore.status(store, "b")
    assert (row["state"], row["next_id"], row["added_users"], row["added_messages"]) == ("complete", 0, 2, 200)


def test_postgres_api_reports_paging_and_sends(pg_url, db_path, monkeypatch):
    import app as backend
    from tests.test_api import FakeTelegram

    monkeypatch.setenv("DATABASE_URL", pg_url)
    monkeypatch.setattr(backend, "SEND_WAIT", 0.01)
    with TestClient(backend.app, headers=AUTH) as client:
        store = backend.app.state.store
        backend.app.state.listeners.clients["b"] = FakeTelegram()
        with store.db:
            store.db.execute("INSERT INTO bots(id, name, token_enc, telegram_id) VALUES ('b','Bot','x','1')")
            store.db.execute("INSERT INTO users(bot_id, user_id) VALUES ('b','7'),('b','8')")
            store.db.execute("""
                INSERT INTO messages(bot_id, user_id, chat_id, message_id, text, direction, collected_at)
                VALUES ('b','7','7','11','salom','in',CURRENT_TIMESTAMP),
                       ('b','8','8','12','reply','out',CURRENT_TIMESTAMP)
            """)
            store.db.execute("INSERT INTO updates(bot_id, kind, payload) VALUES ('b','test',?)", (b"update",))
            store.db.execute("INSERT INTO gaps(bot_id, scope, reason) VALUES ('b','common','test')")
        for hours, slots in [(1, 12), (24, 24), (168, 7)]:
            overview = client.get(f"/api/overview?hours={hours}&bot=b").json()
            assert len(overview["activity"]) == slots
            assert sum(r["inn"] + r["out"] for r in overview["activity"]) == 2
            assert overview["totals"]["active_users"] == overview["totals"]["new_users"] == 1
            assert overview["totals"]["latency_median"] == 0
        assert client.get("/api/users?bot=b&blocked=false").json()["total"] == 2
        assert client.get("/api/users/7").json()["messages"] == 1
        assert client.get("/api/bots/b/health").json()["users"] == 2
        assert client.get("/api/bots/b/messages?userId=7").json()[0]["message_id"] == "11"
        page = client.get("/api/conversations?paged=true&limit=1&offset=1").json()
        assert page["total"] == 2 and page["unanswered"] == 1
        assert page["items"][0]["last_message_id"] == "11"
        assert client.post("/api/conversations/b/7/resolve", json={"resolved": True, "message_id": "11"}).is_success
        assert client.get("/api/counts").json()["unanswered"] == 0
        events, params = [], {"limit": 1}
        while len(events) < 5:
            rows = client.get("/api/events", params=params).json()
            if not rows:
                break
            row = rows[0]
            events.append((row["source"], row["id"]))
            params.update(before=row["at"], before_id=row["id"], before_source=row["source"])
        assert len(events) == len(set(events)) == 4
        assert client.get("/api/events?dir=in&q=salom").json()[0]["message_id"] == "11"
        data = {"bot": "b", "audience": {"kind": "active", "days": 1}}
        preview = client.post("/api/broadcasts/preview", json=data).json()
        assert preview["count"] == 1
        data.update(request_id="test-broadcast-pg", audience_version=preview["audience_version"], text="hello")
        created = client.post("/api/broadcasts", json=data).json()
        assert created["total"] == 1 and client.post("/api/broadcasts", json=data).json() == created
        assert client.get("/api/broadcasts").json()[0]["queued"] == 1
        data = {"userId": "7", "text": "hello", "request_id": "test-pg-direct-01"}
        sent = client.post("/api/bots/b/send", json=data).json()
        assert sent["queued"] and client.post("/api/bots/b/send", json=data).json() == sent
        assert store.one("SELECT COUNT(*) FROM outbox")[0] == 2
    with closing(Store(pg_url).db) as db:
        assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 2


def test_migration_copies_batches_binary_data_and_resets_sequences(store, pg_url):
    size = BATCH_SIZE * 2 + 1
    with store.db:
        store.db.execute("INSERT INTO bots(id, name, token_enc) VALUES ('b','Bot','x')")
        store.db.execute("INSERT INTO users(bot_id, user_id) VALUES ('b','7')")
        store.db.executemany("""
            INSERT INTO messages(bot_id,user_id,message_id,text,received_at) VALUES ('b','7',?,?,?)
        """, ((str(i), "o‘zbekcha\n\\", "2026-02-03T05:00:00+05:00") for i in range(1, size + 1)))
        store.db.execute("INSERT INTO updates(bot_id,kind,payload) VALUES ('b','test',?)", (b"\x00\xff",))
        store.db.execute("INSERT INTO message_cursor VALUES ('b',5,1,0),('c',1,1,0)")
        store.db.execute("INSERT INTO cursors(bot_id,scope,pts,qts,date) VALUES ('c','common',9,0,1)")
    counts = migrate(store.path, pg_url)
    assert set(counts) == set(TABLES) and counts["messages"] == size and counts["cursors"] == 2
    with psycopg.connect(pg_url) as db:
        assert db.execute("SELECT payload, payload_hash FROM updates").fetchone() == (b"\x00\xff", payload_hash(b"\x00\xff"))
        assert db.execute("SELECT pts FROM cursors ORDER BY bot_id").fetchall() == [(5,), (9,)]
        row = db.execute("SELECT chat_id,text,received_at FROM messages WHERE id=%s", (size,)).fetchone()
        assert row[:2] == ("7", "o‘zbekcha\n\\") and row[2] == datetime(2026, 2, 3, tzinfo=timezone.utc)
        assert db.execute("""
            INSERT INTO messages(bot_id,user_id,message_id) VALUES ('b','8','10000') RETURNING id
        """).fetchone()[0] == size + 1
    with pytest.raises(RuntimeError, match="bo'sh emas"):
        migrate(store.path, pg_url)


def test_migration_rolls_back_bad_data_after_an_earlier_table(store, pg_store, pg_url):
    store.write("INSERT INTO bots(id, name, token_enc) VALUES ('b','Bot','x')")
    store.write("INSERT INTO messages(bot_id,user_id,message_id,received_at) VALUES ('b','7','11','bad')")
    with pytest.raises((psycopg.DataError, ValueError)):
        migrate(store.path, pg_url)
    assert pg_store.one("SELECT COUNT(*) FROM bots")[0] == 0
    assert store.one("SELECT COUNT(*) FROM bots")[0] == 1

async def test_blocked_import_cannot_starve_other_bots_or_live_sync(pg_store):
    live = WriterPool(pg_store, "live", parallelism=2)
    archive = WriterPool(pg_store, "history", parallelism=2, max_batch=1)
    writers = [pool.open(bot) for pool in (live, archive) for bot in ("a", "b")]
    a, b, old_a, old_b = writers
    release = Event()
    entered = [Event(), Event()]

    def block(conn, index):
        conn.execute("SELECT 1")
        entered[index].set()
        assert release.wait(10)

    try:
        stalled = old_a.submit(lambda c: block(c, 0))
        assert await asyncio.to_thread(entered[0].wait, 3)
        # Bot B can import while bot A's background transaction is held open.
        pg_store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('b',1,1,'running')")
        page = SimpleNamespace(messages=[msg(1, 7)], users=[])
        await asyncio.wait_for(old_b.submit(lambda c: history_restore.save_batch(c, "b", 1, 1, page)), 3)
        assert history_restore.status(pg_store, "b")["added_messages"] == 1

        # Saturate all available background connections and worker threads.
        other = old_b.submit(lambda c: block(c, 1))
        assert await asyncio.to_thread(entered[1].wait, 3)
        await asyncio.wait_for(asyncio.gather(*(
            pull_once(FakeClient([state(10), diff([msg(2, 7)], pts=11)]), pg_store, writer, bot)
            for bot, writer in (("a", a), ("b", b))
        )), 3)
        assert not stalled.done() and not other.done()
        assert pg_store.one("SELECT COUNT(*) FROM cursors WHERE pts=11")[0] == 2
        assert pg_store.one("SELECT COUNT(*) FROM messages WHERE message_id='2'")[0] == 2
        release.set()
        await asyncio.gather(stalled, other)
    finally:
        release.set()
        await asyncio.gather(*(writer.close() for writer in writers))
        live.close()
        archive.close()


async def test_real_time_insert_wins_during_history_lookup(pg_store, monkeypatch):
    store = pg_store
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('a',2,2,'running')")
    live = WriterPool(store, "live")
    archive = WriterPool(store, "history", max_batch=1)
    new, old = live.open("a"), archive.open("a")
    checked, resume = Event(), Event()
    insert = history_restore.insert_contacts

    def hold(conn, *args):
        checked.set()
        assert resume.wait(8)
        return insert(conn, *args)

    monkeypatch.setattr(history_restore, "insert_contacts", hold)
    page = SimpleNamespace(messages=[msg(1, 7, "archive"), msg(2, 7, "old")],
                           users=[types.User(id=7, first_name="Old", last_name="Surname", access_hash=77)])
    try:
        pending = old.submit(lambda c: history_restore.save_batch(c, "a", 2, 1, page))
        assert await asyncio.to_thread(checked.wait, 3)
        tg = FakeClient([state(10), diff([msg(1, 7, "live")], pts=11,
                                          users=[types.User(id=7, first_name="Current", access_hash=88)])])
        await asyncio.wait_for(pull_once(tg, store, new, "a"), 3)
        resume.set()
        await pending
        profile = store.one("SELECT * FROM users")
        assert (profile["first_name"], profile["last_name"], profile["access_hash"]) == ("Current", "Surname", "88")
        row = history_restore.status(store, "a")
        assert (row["added_users"], row["added_messages"], row["state"]) == (0, 1, "complete")
        assert store.one("SELECT text FROM messages WHERE message_id='1'")[0] == "live"
        assert store.one("SELECT COUNT(*) FROM messages")[0] == 2
    finally:
        resume.set()
        await asyncio.gather(old.close(), new.close())
        live.close()
        archive.close()


async def test_import_yields_on_row_lock_without_refetching_telegram(pg_store, pg_url):
    store = pg_store
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('a',1,1,'running')")
    page = SimpleNamespace(messages=[msg(1, 7)], users=[])
    client = FakeClient([page])
    archive = WriterPool(store, "history", max_batch=1)
    writer = archive.open("a")
    waits = []
    with psycopg.connect(pg_url) as other:
        other.execute("SELECT * FROM history_restore FOR UPDATE")

        async def sleep(delay):
            waits.append(delay)
            if len(waits) == 1:
                other.commit()
            else:
                raise asyncio.CancelledError

        try:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(history_restore.restore(client, store, "a", writer, sleep=sleep), 4)
            assert waits == [0.25, 1]
            assert len(client.requests) == 1
            assert history_restore.status(store, "a")["added_messages"] == 1
        finally:
            other.rollback()
            await writer.close()
            archive.close()
