import asyncio

import pytest
from telethon import errors

import outbox
from outbox import RateLimiter, run_outbox
from tests.tl import msg


class Clock:
    def __init__(self):
        self.now = 0.0
        self.slept = []

    def time(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


async def test_rate_limiter_spaces_out_a_burst():
    clock = Clock()
    limiter = RateLimiter(25, clock=clock.time, sleep=clock.sleep)
    for _ in range(50):
        await limiter.acquire()
    assert clock.now >= 0.95  # 50 sends at 25/s with a 25-token burst


class Telegram:
    def __init__(self, script=()):
        self.script = list(script)
        self.sent = []

    def is_connected(self):
        return True

    async def send_message(self, peer, text, parse_mode=None):
        step = self.script.pop(0) if self.script else None
        if isinstance(step, Exception):
            raise step
        self.sent.append((peer.user_id, text))
        return msg(1000 + len(self.sent), peer.user_id, text, out=True)


def seed(store, *rows):
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    for user in {r[0] for r in rows}:
        store.write("INSERT INTO users (bot_id, user_id, access_hash) VALUES ('b', ?, '42')", user)
    for user, text in rows:
        store.write("INSERT INTO outbox (bot_id, user_id, text) VALUES ('b', ?, ?)", user, text)


async def drain(client, store, writer, clock=None, rounds=1):
    clock = clock or Clock()
    calls = {"n": 0}

    async def sleep(seconds):
        await clock.sleep(seconds)

    async def idle(event, timeout):
        calls["n"] += 1
        if calls["n"] >= rounds:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run_outbox(client, store, writer, "b", asyncio.Event(), sleep=sleep, idle=idle,
                         limiter=RateLimiter(1000, clock=clock.time, sleep=clock.sleep), clock=clock.time)
    return clock


async def test_sends_queue_and_records_admin_message(store, writer):
    seed(store, ("7", "salom"), ("8", "salom"))
    tg = Telegram()
    await drain(tg, store, writer)
    assert sorted(tg.sent) == [(7, "salom"), (8, "salom")]
    assert store.one("SELECT COUNT(*) n FROM outbox WHERE status='sent'")["n"] == 2
    assert {r["sender"] for r in store.all("SELECT sender FROM messages")} == {"admin"}


async def test_flood_wait_is_awaited_then_sent(store, writer):
    seed(store, ("7", "salom"))
    tg = Telegram([errors.FloodWaitError(request=None, capture=17)])
    clock = await drain(tg, store, writer)
    assert 17 in clock.slept
    assert tg.sent == [(7, "salom")]
    assert store.one("SELECT status, attempts FROM outbox")["status"] == "sent"


async def test_blocked_user_fails_and_is_marked(store, writer):
    seed(store, ("7", "salom"))
    await drain(Telegram([errors.UserIsBlockedError(request=None)]), store, writer)
    row = store.one("SELECT status, error FROM outbox")
    assert row["status"] == "failed" and "Blocked" in row["error"]
    assert store.one("SELECT blocked_at FROM users WHERE user_id='7'")["blocked_at"]


async def test_transient_error_retries_later(store, writer):
    seed(store, ("7", "salom"))
    await drain(Telegram([OSError("net")]), store, writer)
    row = store.one("SELECT status, attempts, not_before FROM outbox")
    assert row["status"] == "queued" and row["attempts"] == 1 and row["not_before"] > 0


async def test_raw_telegram_retry_uses_persisted_random_id(store, writer):
    from telethon import functions

    calls = []

    class RawTelegram:
        async def __call__(self, request):
            assert isinstance(request, functions.messages.SendMessageRequest)
            calls.append(request.random_id)
            if len(calls) == 1:
                raise OSError("response lost")
            return object()

        def _get_response_message(self, request, result, peer):
            return msg(55, peer.user_id, request.message, out=True)

    seed(store, ("7", "salom"))
    clock = await drain(RawTelegram(), store, writer)
    persisted = store.one("SELECT random_id FROM outbox")[0]
    await clock.sleep(10)
    await drain(RawTelegram(), store, writer, clock)
    assert persisted and calls == [persisted, persisted]
    assert store.one("SELECT message_id FROM outbox WHERE status='sent'")[0] == 55


async def test_delivered_message_is_never_sent_twice_even_if_recording_fails(store, writer, monkeypatch):
    seed(store, ("7", "salom"))

    def broken(*a, **k):
        raise RuntimeError("disk")

    monkeypatch.setattr(outbox, "upsert_message", broken)
    tg = Telegram()
    await drain(tg, store, writer, rounds=2)
    assert tg.sent == [(7, "salom")]
    assert store.one("SELECT status FROM outbox")["status"] == "sent"


async def test_waiter_gets_the_message_id(store, writer):
    seed(store, ("7", "salom"))
    future = outbox.waiter(1)
    await drain(Telegram(), store, writer)
    assert future.result() == 1001
