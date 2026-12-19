import asyncio
from types import SimpleNamespace

import pytest
from telethon import errors

from history_control import Deferred, HistoryControl, SIZES
from history_restore import plan_page, request_messages, restore, status
from listeners import Listeners
from media_backfill import backfill_media
from message_sync import reconcile
from tests.tl import FakeClient, diff, empty, msg, slice_, state


@pytest.fixture
def clock():
    return SimpleNamespace(now=0.0)


@pytest.fixture
def control(clock):
    control = HistoryControl(clock=lambda: clock.now)
    control.live_finished("empty", 30, False)
    return control


async def stop(_):
    raise asyncio.CancelledError


def job(store, top):
    store.write("INSERT INTO history_restore(bot_id,upper_id,next_id,state) VALUES ('b',?,?,'running')", top, top)


def seed(store, ids):
    with store.db:
        store.db.executemany("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text)
                              VALUES ('b','7','7',?,'live')""", [(str(i),) for i in ids])


def test_optimization_is_opt_in_by_exact_relay_id(store, monkeypatch):
    for setting, expected in (("", set()), (" a, ab ,", {"a", "ab"})):
        monkeypatch.setenv("HISTORY_ADAPTIVE_BOT_IDS", setting)
        listeners = Listeners(store, 1, "hash", bytes(32))
        assert listeners.adaptive_ids == expected
        listeners.live_writes.close()
        listeners.background_writes.close()


@pytest.mark.parametrize("size", SIZES)
def test_packing_covers_every_hole_once_without_advancing_past_one(store, size):
    existing = {i for i in range(1, 2481) if i % 3 == 0 or 340 <= i < 1300}
    seed(store, sorted(existing))
    high, fetched = 2480, []
    while high:
        low, missing = plan_page(store.db, "b", high, size, True)
        assert missing == [i for i in range(low, high + 1) if i not in existing]
        assert len(missing) <= size and high - low < 800
        fetched.extend(missing)
        high = low - 1
    assert sorted(fetched) == sorted(set(range(1, 2481)) - existing)


async def test_adaptive_restore_packs_sparse_ranges_and_keeps_live_rows(store, writer, control):
    job(store, 800)
    holes = {1, 216, 433, 750}
    seed(store, sorted(set(range(1, 801)) - holes))
    client = FakeClient([SimpleNamespace(messages=[msg(i, 7) for i in holes], users=[])])
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop, control=control)
    assert [[v.id for v in r.id] for r in client.requests] == [sorted(holes)]
    row = status(store, "b")
    assert (row["state"], row["next_id"], row["skipped_ids"], row["added_messages"]) == ("complete", 0, 796, 4)
    assert store.one("SELECT COUNT(*) FROM messages WHERE text='live'")[0] == 796
    assert control.metrics(row)["efficiency"] == 100


async def test_partial_response_does_not_advance_checkpoint(store, writer, control):
    job(store, 2)
    client = FakeClient([SimpleNamespace(messages=[msg(2, 7)], users=[])])
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop, control=control)
    row = status(store, "b")
    assert (row["state"], row["next_id"], row["added_messages"]) == ("error", 2, 0)
    assert store.one("SELECT count(*) FROM messages")[0] == 0


def test_real_elapsed_time_selects_best_size_and_counts_only_commits(control, clock):
    control.start()
    control.committed(200, 200, 150)
    for size, durations in [(200, [31, 1, 31]), (150, [20, 20, 20]), (100, [8, 9, 8]), (50, [5, 5, 5])]:
        assert control.size == size
        for elapsed in durations:
            clock.now += elapsed
            control.committed(size, size, size // 2)
    assert control.size == 100
    row = {"next_id": 3400, "state": "running"}
    metrics = control.metrics(row)
    assert not metrics["sampling"] and metrics["rates_by_size"][100] == 43200
    assert metrics["ids_per_hour"] == round(1700 * 3600 / clock.now)
    assert metrics["messages_per_hour"] == round(900 * 3600 / clock.now)
    assert metrics["efficiency"] == 52.9
    assert metrics["eta_seconds"] == 2 * clock.now
    control.committed(800, 0, 0)
    assert control.metrics(row)["eta_seconds"] == metrics["eta_seconds"]
    clock.now += 3601
    assert control.metrics(row)["eta_seconds"] is None
    control.idle()
    assert control.metrics(row)["ids_per_hour"] is None


async def test_flood_applies_to_history_and_media_but_only_for_one_bot(control, clock):
    bot = FakeClient([errors.FloodWaitError(request=None, capture=30), "ok", "ok"])
    with pytest.raises(errors.FloodWaitError):
        await request_messages(bot, [1], control=control)
    assert control.interval > 1
    clock.now = 29.9
    control.live_finished("empty", 30, False)
    for source in ("history", "backfill", "preview"):
        with pytest.raises(Deferred):
            await request_messages(bot, [2], control=control, source=source)
    assert len(bot.requests) == 1
    other = HistoryControl(clock=lambda: clock.now)
    assert await request_messages(FakeClient(["other"]), [1], control=other, source="preview") == "other"
    clock.now = 30
    for source in ("history", "backfill"):
        with pytest.raises(Deferred):
            await request_messages(bot, [1], control=control, source=source)
    # If the browser closed, the reservation must expire on its own.
    clock.now = 34
    assert await request_messages(bot, [1], control=control) == "ok"
    slower = control.interval
    clock.now += slower
    assert await request_messages(bot, [2], control=control) == "ok"
    assert 1 <= control.interval < slower


async def test_media_flood_holds_history_and_keeps_pending_media(store, writer, control):
    job(store, 1)
    store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,media_type)
                 VALUES ('b','7','7','22','MessageMediaPhoto')""")
    client = FakeClient([errors.FloodWaitError(request=None, capture=25)])
    with pytest.raises(asyncio.CancelledError):
        await backfill_media(client, store, writer, "b", sleep=stop, control=control)
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop, control=control)
    assert len(client.requests) == 1
    assert store.one("SELECT media_json FROM messages")[0] is None
    assert status(store, "b")["next_id"] == 1


async def test_busy_history_does_not_lock_live_poller(store, writer, control):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow():
        entered.set()
        await release.wait()

    history = asyncio.create_task(control.request("history", slow))
    await asyncio.wait_for(entered.wait(), 2)
    preview = asyncio.create_task(control.request("preview", slow))
    try:
        client = FakeClient([state(10), diff([msg(99, 7)], pts=11)])
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(reconcile(client, store, writer, "b", sleep=stop, control=control), 2)
        assert store.one("SELECT pts FROM cursors")[0] == 11
        assert not history.done() and not preview.done()
    finally:
        release.set()
        await history
        await preview


@pytest.mark.parametrize("adaptive", [False, True])
async def test_previews_skip_background_pacing_and_win_after_flood(clock, adaptive):
    control = HistoryControl(adaptive=adaptive, clock=lambda: clock.now)
    control.live_finished("empty", 30, False)
    bot = FakeClient(["page", errors.FloodWaitError(request=None, capture=12), "file", "next"])
    assert await request_messages(bot, [1], control=control) == "page"
    with pytest.raises(errors.FloodWaitError):
        await request_messages(bot, [2], control=control, source="preview")
    clock.now = 12
    with pytest.raises(Deferred):
        await request_messages(bot, [3], control=control)
    assert await request_messages(bot, [2], control=control, source="preview") == "file"
    clock.now = 17
    with control.downloading():
        for source in ("history", "backfill"):
            with pytest.raises(Deferred):
                await request_messages(bot, [3], control=control, source=source)
    assert await request_messages(bot, [3], control=control) == "next"


async def test_history_yields_for_backlog_slow_or_overdue_live_poll(store, writer, control, clock):
    job(store, 1)
    live = FakeClient([state(1), slice_([], 2), empty()])
    with pytest.raises(asyncio.CancelledError):
        await reconcile(live, store, writer, "b", sleep=stop, control=control)
    assert control.protecting_live()
    client = FakeClient([])
    with pytest.raises(asyncio.CancelledError):
        await restore(client, store, "b", writer, sleep=stop, control=control)
    assert not client.requests and status(store, "b")["next_id"] == 1
    with pytest.raises(asyncio.CancelledError):
        await reconcile(live, store, writer, "b", sleep=stop, control=control)
    assert not control.protecting_live()
    control.live_finished("full", 30, True)
    assert control.protecting_live()
    clock.now += 11
    assert not control.protecting_live()
    clock.now += 20
    assert control.protecting_live()
