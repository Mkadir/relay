"""Every outgoing message goes through this queue, one worker per bot.

Telegram allows a bot about 30 messages a second; the worker stays under that
with a token bucket. A FloodWait is not an error here: the worker awaits the
time Telegram asks for and sends the same message again. A message Telegram
has delivered is marked sent first, so a failure to record it never causes a
second send.
"""
import asyncio
import logging
import secrets
import time

import psycopg
from telethon import errors, functions
from telethon.tl import types as tl
from telethon.tl.types import InputPeerUser

from store import record_event, upsert_message

log = logging.getLogger(__name__)
LIMIT_PER_SECOND = 25
MAX_ATTEMPTS = 3
PERMANENT = (errors.UserIsBlockedError, errors.InputUserDeactivatedError, errors.PeerIdInvalidError,
             errors.UserDeactivatedBanError, errors.ChatWriteForbiddenError)
GONE = (errors.UserIsBlockedError, errors.InputUserDeactivatedError, errors.UserDeactivatedBanError)

_waiters = {}


def waiter(outbox_id):
    """A future that the worker resolves with the Telegram message id, or fails with the error name."""
    future = asyncio.get_running_loop().create_future()
    _waiters[outbox_id] = future
    return future


def discard_waiter(outbox_id):
    _waiters.pop(outbox_id, None)


def _resolve(outbox_id, message_id=None, error=None):
    future = _waiters.pop(outbox_id, None)
    if future is None or future.done():
        return
    if error:
        future.set_exception(RuntimeError(error))
    else:
        future.set_result(message_id)


async def _send_message(client, peer, text, random_id):
    """Use one persisted MTProto random_id so a retry cannot create a second message."""
    if not hasattr(client, "_get_response_message"):
        # Lightweight fake clients used by callers that do not expose Telethon's raw API.
        return await client.send_message(peer, text, parse_mode=None)
    request = functions.messages.SendMessageRequest(
        peer=peer, message=text, no_webpage=False, random_id=random_id,
    )
    result = await client(request)
    if isinstance(result, tl.UpdateShortSentMessage):
        message = tl.Message(
            id=result.id, peer_id=await client._get_peer(peer), message=text, date=result.date,
            out=result.out, media=result.media, entities=result.entities,
            reply_markup=request.reply_markup, ttl_period=result.ttl_period,
        )
        message._finish_init(client, {}, peer)
        return message
    message = client._get_response_message(request, result, peer)
    if message is None:
        raise RuntimeError("Telegram yuborish natijasidagi xabarni qaytarmadi")
    return message


class RateLimiter:
    def __init__(self, rate, clock=time.monotonic, sleep=asyncio.sleep):
        self.rate = rate
        self.tokens = float(rate)
        self.clock = clock
        self.sleep = sleep
        self.last = clock()

    async def acquire(self):
        while True:
            now = self.clock()
            self.tokens = min(self.rate, self.tokens + (now - self.last) * self.rate)
            self.last = now
            if self.tokens >= 1 - 1e-9:  # float drift must not leave it one hair short forever
                self.tokens = max(0.0, self.tokens - 1)
                return
            await self.sleep(max((1 - self.tokens) / self.rate, 0.001))


async def _idle(event, timeout):
    try:
        await asyncio.wait_for(event.wait(), timeout)
    except asyncio.TimeoutError:
        pass
    event.clear()


async def _send(client, store, writer, bot_id, row, limiter, sleep, clock):
    """Returns False after a FloodWait, so the caller reads the queue again."""
    await limiter.acquire()
    current = await asyncio.to_thread(store.one, "SELECT status FROM outbox WHERE id=?", row["id"])
    if not current or current["status"] != "queued":
        return True
    try:
        random_id = row["random_id"]
        if random_id is None:
            candidate = secrets.randbits(63) or 1
            await writer.submit(lambda c: c.execute(
                "UPDATE outbox SET random_id=COALESCE(random_id, ?) WHERE id=?", (candidate, row["id"])))
            persisted = await asyncio.to_thread(store.one, "SELECT status, random_id FROM outbox WHERE id=?", row["id"])
            if not persisted or persisted["status"] != "queued":
                return True
            random_id = persisted["random_id"]
        user_id = int(row["user_id"])
        peer = InputPeerUser(user_id, int(row["access_hash"])) if row["access_hash"] else await client.get_input_entity(user_id)
        message = await _send_message(client, peer, row["text"], random_id)
    except errors.FloodWaitError as exc:
        log.warning("FloodWait %s s for bot %s; waiting", exc.seconds, bot_id)
        await writer.submit(lambda c: record_event(c, bot_id, "flood_wait", f"{exc.seconds} s"))
        await sleep(exc.seconds)
        return False
    except (asyncio.CancelledError, psycopg.OperationalError, psycopg.InterfaceError):
        # Database unavailability is not a failed Telegram delivery attempt.
        raise
    except PERMANENT as exc:
        name = type(exc).__name__

        def failed(c):
            c.execute("UPDATE outbox SET status='failed', error=?, attempts=attempts+1 WHERE id=?", (name, row["id"]))
            if isinstance(exc, GONE):
                c.execute("UPDATE users SET blocked_at = COALESCE(blocked_at, CURRENT_TIMESTAMP) WHERE bot_id=? AND user_id=?",
                          (bot_id, row["user_id"]))

        await writer.submit(failed)
        _resolve(row["id"], error=name)
        return True
    except Exception as exc:
        name, attempts = type(exc).__name__, row["attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            await writer.submit(lambda c: c.execute(
                "UPDATE outbox SET status='failed', error=?, attempts=? WHERE id=?", (name, attempts, row["id"])))
            _resolve(row["id"], error=name)
        else:
            await writer.submit(lambda c: c.execute(
                "UPDATE outbox SET attempts=?, not_before=?, error=? WHERE id=?",
                (attempts, clock() + 5 * attempts, name, row["id"])))
        return True

    def mark_sent(c):
        c.execute("UPDATE outbox SET status='sent', message_id=?, sent_at=CURRENT_TIMESTAMP, error=NULL WHERE id=?",
                  (message.id, row["id"]))

    def record(c):
        mark_sent(c)
        upsert_message(c, bot_id, row["user_id"], message, "out", "admin")

    try:
        await writer.submit(record)
    except Exception as exc:
        log.warning("Sent message %s was not recorded (%s)", message.id, type(exc).__name__)
        await writer.submit(mark_sent)
    _resolve(row["id"], message.id)
    return True


async def run_outbox(client, store, writer, bot_id, wakeup, sleep=asyncio.sleep, idle=_idle,
                     limiter=None, clock=time.time):
    limiter = limiter or RateLimiter(LIMIT_PER_SECOND)
    while True:
        rows = await asyncio.to_thread(store.all, """
            SELECT o.id, o.user_id, o.text, o.attempts, o.random_id, u.access_hash
            FROM outbox AS o LEFT JOIN users AS u ON u.bot_id = o.bot_id AND u.user_id = o.user_id
            WHERE o.bot_id = ? AND o.status = 'queued' AND o.not_before <= ?
            ORDER BY o.id LIMIT 50
        """, bot_id, clock())
        if not rows:
            await idle(wakeup, 2)
            continue
        for row in rows:
            if not await _send(client, store, writer, bot_id, row, limiter, sleep, clock):
                break
