import asyncio
import random

import pytest
from telethon import errors

from message_sync import next_delay, pull_once, reconcile
from tests.tl import FakeClient, diff, empty, msg, state, too_long

CURSOR = "INSERT INTO cursors(bot_id, scope, pts, qts, date) VALUES ('b','common',100,0,1700000000)"


def test_next_delay():
    assert next_delay(5.0, "slice") == 0.25
    assert next_delay(5.0, "full") == 1.0
    assert next_delay(0.25, "empty") == 1.0
    assert next_delay(4.0, "empty") == 8.0
    assert next_delay(20.0, "empty") == 30.0
    assert next_delay(1.0, "error") == 30.0


async def test_messages_and_cursor_commit_together(store, writer):
    store.write(CURSOR)
    c = FakeClient([diff([msg(1, 7, "a"), msg(2, 7, "b", out=True)], pts=102)])
    assert await pull_once(c, store, writer, "b") == "full"
    assert store.one("SELECT COUNT(*) c FROM messages")["c"] == 2
    assert store.one("SELECT pts FROM cursors WHERE bot_id='b'")["pts"] == 102


async def test_cursor_does_not_move_when_write_fails(store, writer, monkeypatch):
    store.write(CURSOR)

    def broken(*a, **k):
        raise RuntimeError("disk")

    monkeypatch.setattr("message_sync.save_private", broken)
    with pytest.raises(RuntimeError):
        await pull_once(FakeClient([diff([msg(1, 7)], pts=101)]), store, writer, "b")
    assert store.one("SELECT pts FROM cursors WHERE bot_id='b'")["pts"] == 100


async def test_too_long_records_gap_and_jumps(store, writer):
    store.write(CURSOR)
    assert await pull_once(FakeClient([too_long(5000)]), store, writer, "b") == "full"
    g = store.one("SELECT from_pts, to_pts, reason FROM gaps")
    assert (g["from_pts"], g["to_pts"], g["reason"]) == (100, 5000, "DifferenceTooLong")
    assert store.one("SELECT pts FROM cursors")["pts"] == 5000


async def test_new_cursor_comes_from_get_state(store, writer):
    await pull_once(FakeClient([state(777), empty()]), store, writer, "b")
    assert store.one("SELECT pts FROM cursors")["pts"] == 777


async def test_first_diff_can_be_retried_after_restart(store, writer):
    with pytest.raises(ConnectionError):
        await pull_once(FakeClient([state(100), ConnectionError()]), store, writer, "b")
    assert store.one("SELECT pts FROM cursors")["pts"] == 100

    # A new client must not request a second GetState, which may be ahead.
    client = FakeClient([diff([msg(1, 7)], pts=105)])
    await pull_once(client, store, writer, "b")
    assert client.requests[0].pts == 100
    assert store.one("SELECT pts FROM cursors")["pts"] == 105
    assert store.one("SELECT COUNT(*) AS n FROM messages")["n"] == 1


async def test_first_get_state_cannot_overwrite_a_concurrent_checkpoint(store, writer):
    class ConcurrentClient(FakeClient):
        async def __call__(self, request):
            if not self.requests:
                store.write(CURSOR)
            return await super().__call__(request)

    client = ConcurrentClient([state(777), empty()])
    await pull_once(client, store, writer, "b")
    assert client.requests[1].pts == 100
    assert store.one("SELECT pts FROM cursors")["pts"] == 100


async def test_flood_wait_is_respected(store, writer):
    store.write(CURSOR)
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)
        raise asyncio.CancelledError

    c = FakeClient([errors.FloodWaitError(request=None, capture=120)])
    with pytest.raises(asyncio.CancelledError):
        await reconcile(c, store, writer, "b", rng=random.Random(0), sleep=fake_sleep)
    assert slept[0] >= 120


async def test_persistent_failure_is_shown_then_cleared(store, writer):
    store.write("INSERT INTO bots (id, name, token_enc, status) VALUES ('b','n','x','running')")
    store.write(CURSOR)
    seen = []

    async def fake_sleep(_seconds):
        row = store.one("SELECT status, last_error FROM bots WHERE id='b'")
        seen.append((row["status"], row["last_error"]))
        if len(seen) == 4:
            raise asyncio.CancelledError

    c = FakeClient([RuntimeError("x"), RuntimeError("x"), RuntimeError("x"), empty()])
    with pytest.raises(asyncio.CancelledError):
        await reconcile(c, store, writer, "b", rng=random.Random(0), sleep=fake_sleep)
    assert seen[1][0] == "running"
    assert seen[2][0] == "error" and "RuntimeError" in seen[2][1]
    assert seen[3] == ("running", None)


async def test_group_messages_are_kept(store, writer):
    from telethon.tl import types
    from tests.tl import NOW

    store.write(CURSOR)
    group = types.Message(id=4, peer_id=types.PeerChat(5), date=NOW, message="guruh")
    await pull_once(FakeClient([diff([group], pts=101)]), store, writer, "b")
    row = store.one("SELECT kind, payload_json FROM updates")
    assert row["kind"] == "Message" and '"chat_id": 5' in row["payload_json"]
    assert store.one("SELECT pts FROM cursors")["pts"] == 101


async def test_bot_stopped_update_marks_user_blocked(store, writer):
    from telethon.tl import types
    from tests.tl import NOW

    store.write(CURSOR)
    store.write("INSERT INTO users (bot_id, user_id) VALUES ('b','7')")
    d = diff([], pts=101)
    d.other_updates = [types.UpdateBotStopped(user_id=7, date=NOW, stopped=True, qts=1)]
    await pull_once(FakeClient([d]), store, writer, "b")
    assert store.one("SELECT blocked_at FROM users WHERE user_id='7'")["blocked_at"]


async def test_block_before_history_survives_contact_import_and_can_be_cleared(store, writer):
    from telethon.tl import types
    from message_sync import save_private
    from tests.tl import NOW

    store.write(CURSOR)
    stopped = diff([], pts=101)
    stopped.other_updates = [types.UpdateBotStopped(user_id=7, date=NOW, stopped=True, qts=1)]
    await pull_once(FakeClient([stopped]), store, writer, "b")
    await writer.submit(lambda c: save_private(c, "b", msg(1, 7), types.User(id=7, first_name="Ali")))
    row = store.one("SELECT * FROM users WHERE user_id='7' AND bot_id='b'")
    assert row["blocked_at"] and row["first_name"] == "Ali"

    resumed = diff([], pts=102)
    resumed.other_updates = [types.UpdateBotStopped(user_id=7, date=NOW, stopped=False, qts=2)]
    await pull_once(FakeClient([resumed]), store, writer, "b")
    row = store.one("SELECT * FROM users WHERE user_id='7' AND bot_id='b'")
    assert row["blocked_at"] is None and row["first_name"] == "Ali"
