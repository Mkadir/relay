import asyncio
import sqlite3
import time

import pytest
from telethon import errors
from telethon.tl import types

from history_restore import begin, pause, record_wait, restore, save_batch, status
from store import Store
from tests.tl import FakeClient, msg


async def stop_after_page(_seconds):
    raise asyncio.CancelledError


async def test_skip_full_page_then_request_only_missing_private_ids(store, writer):
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('b',205,205,'running')")
    with store.db:
        store.db.executemany("""
            INSERT INTO messages(bot_id,user_id,chat_id,message_id,text) VALUES ('b','7','7',?,'live')
        """, [(str(i),) for i in [1, 3, *range(6, 206)]])
    # Neither a different bot nor a non-private chat can cover an ID.
    store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id)
                   VALUES ('a','7','7','2'),('b','7','-100','4'),('b','8','8','1')""")
    batch = types.messages.Messages(messages=[msg(2, 7), msg(4, 7), types.MessageEmpty(id=5, peer_id=None)],
                                    topics=[], chats=[], users=[])
    client = FakeClient([batch])
    delays = []

    async def step(delay):
        delays.append(delay)
        if len(delays) == 1:
            assert not client.requests
            row = status(store, "b")
            assert (row["next_id"], row["skipped_ids"], row["skipped_batches"]) == (5, 200, 1)
            assert row["added_messages"] == 0 and row["last_request_ms"] is None
        else:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=step)
    assert delays[0] < 1 and delays[1] == 1
    assert [[item.id for item in r.id] for r in client.requests] == [[2, 4, 5]]
    row = status(store, "b")
    assert (row["next_id"], row["state"], row["added_messages"]) == (0, "complete", 2)
    assert (row["skipped_ids"], row["skipped_batches"]) == (202, 1)
    assert row["last_request_ms"] >= 0
    assert store.one("SELECT count(*) FROM messages WHERE text='live'")[0] == 202


async def test_no_rpc_even_for_a_short_final_page_and_no_stale_skip(store, writer):
    store.write("INSERT INTO messages(bot_id,user_id,chat_id,message_id) VALUES ('b','7','7','1')")
    begin(store, "b")
    client = FakeClient([])
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop_after_page)
    assert client.requests == []
    await writer.submit(lambda c: save_batch(c, "b", 1, 1, None, skipped=1))
    row = status(store, "b")
    assert (row["state"], row["skipped_batches"], row["skipped_ids"]) == ("complete", 1, 1)
    assert row["added_users"] == row["added_messages"] == 0


@pytest.mark.parametrize("seconds", [30, 120])
async def test_wait_is_durable_and_does_not_advance_or_double_count(store, writer, seconds):
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('b',2,2,'running')")
    store.write("INSERT INTO messages(bot_id,user_id,chat_id,message_id) VALUES ('b','7','7','2')")
    client = FakeClient([errors.FloodWaitError(request=None, capture=seconds)])
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop_after_page)
    assert len(client.requests) == 1 and client.requests[0].id[0].id == 1
    pause(store, "b")
    begin(store, "b")
    row = status(store, "b")
    assert seconds - 3 < row["retry_in"] <= seconds
    assert row["next_id"] == 2 and row["skipped_ids"] == 0
    assert (row["wait_count"], row["wait_seconds"], row["last_wait_seconds"]) == (1, seconds, seconds)
    assert store.one("SELECT detail FROM bot_events WHERE kind='flood_wait'")[0] == f"Tarixni tiklash · {seconds} s"
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop_after_page)
    assert len(client.requests) == 1
    store.write("UPDATE history_restore SET retry_at=?", time.time() - 1)
    client.responses.append(types.messages.Messages(messages=[msg(1, 7)], topics=[], chats=[], users=[]))
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop_after_page)
    await writer.submit(lambda c: record_wait(c, "b", 2, 10))
    row = status(store, "b")
    assert (row["state"], row["retry_at"], row["wait_count"], row["skipped_ids"]) == ("complete", 0, 1, 1)
    assert row["added_messages"] == 1 and row["wait_seconds"] == seconds


async def test_paused_page_keeps_checkpoint_and_an_in_flight_wait(store, writer):
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('b',1,1,'running')")
    pause(store, "b")
    await writer.submit(lambda c: save_batch(c, "b", 1, 1, None, skipped=1))
    await writer.submit(lambda c: record_wait(c, "b", 1, 18))
    row = status(store, "b")
    assert (row["state"], row["next_id"], row["skipped_ids"]) == ("paused", 1, 0)
    assert begin(store, "b")["retry_in"] > 0


def test_upgrade_keeps_existing_history_checkpoint(tmp_path):
    path = tmp_path / "legacy.sqlite"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE history_restore(bot_id TEXT PRIMARY KEY,upper_id INTEGER,next_id INTEGER,
                state TEXT,added_users INTEGER,added_messages INTEGER,retry_at INTEGER,error TEXT)""")
    db.execute("INSERT INTO history_restore VALUES ('b',1200,600,'running',25,555,0,NULL)")
    db.commit()
    db.close()
    for _ in range(2):
        upgraded = Store(path)
        try:
            row = status(upgraded, "b")
            assert (row["next_id"], row["added_messages"], row["skipped_ids"], row["wait_seconds"]) == (600, 555, 0, 0)
        finally:
            upgraded.db.close()


async def test_restore_batch_goes_through_writer(store, writer):
    store.write("INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES ('b', 3, 3, 'running')")
    batch = types.messages.Messages(messages=[msg(3, 7, "a"), msg(2, 7, "b", out=True)],
                                    topics=[], chats=[], users=[])

    async def stop(_seconds):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await restore(FakeClient([batch]), store, "b", writer, sleep=stop)
    row = store.one("SELECT state, next_id, added_messages FROM history_restore")
    assert (row["state"], row["next_id"], row["added_messages"]) == ("complete", 0, 2)


async def test_pause_before_queued_write_preserves_rows_and_counts(store, writer):
    store.write("INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES ('b', 3, 3, 'running')")
    batch = types.messages.Messages(messages=[msg(3, 7), msg(2, 7), msg(1, 8)], topics=[], chats=[], users=[])

    class PausingWriter:
        def submit(self, op):
            pause(store, "b")
            return writer.submit(op)

    async def stop(_seconds):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await restore(FakeClient([batch]), store, "b", PausingWriter(), sleep=stop)
    row = status(store, "b")
    assert (row["state"], row["next_id"], row["added_messages"]) == ("paused", 3, 0)
    assert store.one("SELECT COUNT(*) AS n FROM messages")["n"] == 0

    begin(store, "b")
    with pytest.raises(asyncio.CancelledError):
        await restore(FakeClient([batch]), store, "b", writer, sleep=stop)
    row = status(store, "b")
    assert (row["state"], row["next_id"], row["added_messages"], row["added_users"]) == ("complete", 0, 3, 2)


async def test_batch_matches_composite_ids_and_rejects_stale_checkpoint(store, writer):
    store.write("INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES ('b', 201, 201, 'running')")
    store.write("INSERT INTO users(bot_id,user_id) VALUES ('b','7')")
    store.write("INSERT INTO messages(bot_id,user_id,chat_id,message_id) VALUES ('b','7','7','3')")
    batch = types.messages.Messages(messages=[msg(3, 7), msg(3, 8), msg(2, 7), msg(2, 7)],
                                    topics=[], chats=[], users=[])
    await writer.submit(lambda c: save_batch(c, "b", 201, 2, batch))
    row = status(store, "b")
    assert (row["next_id"], row["added_messages"], row["added_users"]) == (1, 2, 1)
    batch.messages = [msg(4, 9)]
    await writer.submit(lambda c: save_batch(c, "b", 201, 2, batch))
    assert store.one("SELECT COUNT(*) AS n FROM messages")["n"] == 3
    assert status(store, "b")["added_messages"] == 2


async def test_failure_rolls_back_the_checkpoint_and_partial_rows(store, writer):
    store.write("INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES ('b', 2, 2, 'running')")
    batch = types.messages.Messages(messages=[msg(2, 7), msg(1, 8)], topics=[], chats=[], users=[])

    store.write("""
        CREATE TRIGGER interrupt_import BEFORE INSERT ON messages WHEN NEW.message_id='1'
        BEGIN SELECT RAISE(ABORT, 'interrupted'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        await writer.submit(lambda c: save_batch(c, "b", 2, 1, batch))
    assert status(store, "b")["next_id"] == 2
    assert store.one("SELECT COUNT(*) FROM users")[0] == 0
    assert store.one("SELECT COUNT(*) AS n FROM messages")["n"] == 0

async def test_bulk_import_preserves_block_flags_live_profiles_and_media(store, writer):
    from tests.tl import NOW

    store.write("INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES ('b', 200, 200, 'running')")
    store.write("INSERT INTO users(bot_id,user_id,blocked_at) VALUES ('b','7',CURRENT_TIMESTAMP)")
    store.write("INSERT INTO users(bot_id,user_id,username,access_hash) VALUES ('b','8','live','123')")
    media = types.Message(id=200, peer_id=types.PeerUser(7), date=NOW, message="",
                          media=types.MessageMediaContact(phone_number="9", first_name="Z", last_name="",
                                                          vcard="", user_id=0))
    batch = types.messages.Messages(
        messages=[media, *[msg(i, i + 7, out=True) for i in range(1, 200)]], topics=[], chats=[],
        users=[types.User(id=7, first_name="Name"), types.User(id=8, username="archive", access_hash=99),
               types.User(id=9, min=True, access_hash=999)])
    await writer.submit(lambda conn: save_batch(conn, "b", 200, 1, batch))
    row = status(store, "b")
    assert (row["added_messages"], row["added_users"]) == (200, 198)
    assert store.one("SELECT first_name FROM users WHERE user_id='7' AND blocked_at IS NOT NULL")[0] == "Name"
    assert tuple(store.one("SELECT username,access_hash FROM users WHERE user_id='8'")) == ("live", "123")
    assert store.one("SELECT access_hash FROM users WHERE user_id='9'")[0] is None
    assert '"contact"' in store.one("SELECT media_json FROM messages WHERE message_id='200'")[0]
    assert store.one("SELECT COUNT(*) FROM messages WHERE direction='out' AND sender='bot'")[0] == 199
