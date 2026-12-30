"""Pull every update with updates.getDifference, on this hub's own cursor.

The session is opened with receive_updates=False, so Telegram pushes nothing to
it and the bot's own polling keeps every update. pts is one sequence shared by
all sessions of the bot, so getDifference from our saved cursor returns what
happened since, whichever session the pushes went to. Messages, gaps and the
new cursor are written in ONE writer op: the cursor never moves past data that
was not stored.
"""
import asyncio
import json
import logging
import random
from datetime import datetime, timezone

from telethon import errors, functions, types
from telethon.extensions import BinaryReader

from store import db_timestamp, payload_hash, record_event, upsert_private

log = logging.getLogger(__name__)
SCOPE = "common"
MAX_DELAY = 30.0
FAILURES_BEFORE_ALERT = 3
CURRENT_DELAY = {}  # bot_id -> seconds until the next getDifference, for the panel


def private_contact(user_id, contact, input_chat=None):
    user = contact if isinstance(contact, types.User) and contact.id == user_id else None
    access_hash = None
    if isinstance(input_chat, types.InputPeerUser) and input_chat.user_id == user_id:
        access_hash = input_chat.access_hash
    elif user and not user.min:
        access_hash = user.access_hash
    return user, access_hash


def save_private(conn, bot_id, message, contact=None, input_chat=None, sender=None):
    if not isinstance(message, (types.Message, types.MessageService)) or not isinstance(message.peer_id, types.PeerUser):
        return
    # Outgoing messages have the bot as sender. The dialog peer is the customer.
    user_id = message.peer_id.user_id
    user, access_hash = private_contact(user_id, contact, input_chat)
    upsert_private(conn, bot_id, str(user_id), user, access_hash, message, sender)


def next_delay(prev, kind):
    if kind == "slice":
        return 0.25
    if kind == "full":
        return 1.0
    if kind == "empty":
        return min(max(prev * 2, 1.0), MAX_DELAY)
    return MAX_DELAY


def jitter(delay, rng):
    return delay * rng.uniform(0.9, 1.1)


def archived_cursor(store, bot_id):
    # Installations from before persistent checkpoints: start near the last
    # archived message instead of skipping straight to "now".
    rows = store.all("""
        SELECT payload FROM (
            SELECT id, payload FROM updates
            WHERE bot_id=? AND kind IN ('UpdateNewMessage','UpdateShortMessage')
            ORDER BY id DESC LIMIT 500
        ) ORDER BY id
    """, bot_id)
    for row in rows:
        with BinaryReader(row["payload"]) as reader:
            update = reader.tgread_object()
        date = getattr(update, "date", None) or getattr(update.message, "date", None)
        if date and update.pts > update.pts_count:
            return update.pts - update.pts_count, int(date.timestamp()) - 1
    return None


async def load_cursor(client, store, writer, bot_id):
    def checkpoint(conn):
        return conn.execute("SELECT pts, qts, date FROM cursors WHERE bot_id=? AND scope=?",
                            (bot_id, SCOPE)).fetchone()

    # Read and advance through the live queue. Neither needs a connection
    # from the reporting pool, even while every bot is importing history.
    row = await writer.submit(checkpoint)
    if row is None:
        current = await client(functions.updates.GetStateRequest())
        archived = await asyncio.to_thread(archived_cursor, store, bot_id)
        pts, date = archived or (current.pts, int(current.date.timestamp()))
        # A failed first diff must retry from this checkpoint, not a later GetState.
        # If another puller already saved a cursor, use the one that won the race.
        await writer.submit(lambda conn: conn.execute("""
            INSERT INTO cursors (bot_id, scope, pts, qts, date)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(bot_id, scope) DO NOTHING
        """, (bot_id, SCOPE, pts, current.qts, date)))
        row = await writer.submit(checkpoint)
    return row["pts"], row["qts"], row["date"]


def store_update(conn, bot_id, update):
    kind, payload = type(update).__name__, bytes(update)
    payload_json = json.dumps(update.to_dict(), default=str, ensure_ascii=False)
    conn.execute("""
        INSERT INTO updates (bot_id, kind, payload, payload_json, payload_hash)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(bot_id, payload_hash) DO NOTHING
    """, (bot_id, kind, payload, payload_json, payload_hash(payload)))


async def pull_once(client, store, writer, bot_id, *, control=None):
    pts, qts, date = await load_cursor(client, store, writer, bot_id)
    diff = await client(functions.updates.GetDifferenceRequest(
        pts=pts, date=datetime.fromtimestamp(date, timezone.utc), qts=qts,
    ))
    messages, others, users, gap = [], [], {}, None
    if isinstance(diff, types.updates.DifferenceEmpty):
        kind, new = "empty", (pts, qts, int(diff.date.timestamp()))
    elif isinstance(diff, types.updates.DifferenceTooLong):
        log.warning("Telegram replay window exceeded for bot %s: pts %s..%s lost", bot_id, pts, diff.pts)
        kind, new, gap = "full", (diff.pts, qts, date), (pts, diff.pts)
    else:
        sliced = isinstance(diff, types.updates.DifferenceSlice)
        current = diff.intermediate_state if sliced else diff.state
        kind = "slice" if sliced else "full"
        new = (current.pts, current.qts, int(current.date.timestamp()))
        messages, others = diff.new_messages, diff.other_updates
        users = {user.id: user for user in diff.users}

    def op(conn):
        for message in messages:
            peer = getattr(message, "peer_id", None)
            if isinstance(message, (types.Message, types.MessageService)) and isinstance(peer, types.PeerUser):
                save_private(conn, bot_id, message, users.get(peer.user_id))
            else:
                # Groups and service messages are not modelled yet, but the cursor moves
                # past them now and they can never be fetched again: keep them raw.
                store_update(conn, bot_id, message)
        for update in others:
            store_update(conn, bot_id, update)
            if isinstance(update, types.UpdateBotStopped):
                # The contact may arrive later through historical import. Its
                # profile upsert preserves this independently observed state.
                conn.execute("""
                    INSERT INTO users (bot_id, user_id, blocked_at) VALUES (?, ?, ?)
                    ON CONFLICT(bot_id, user_id) DO UPDATE SET blocked_at = excluded.blocked_at
                """, (bot_id, str(update.user_id), db_timestamp(conn, update.date) if update.stopped else None))
        if gap:
            conn.execute("""
                INSERT INTO gaps (bot_id, scope, from_pts, to_pts, reason)
                VALUES (?, ?, ?, ?, 'DifferenceTooLong')
            """, (bot_id, SCOPE, *gap))
        conn.execute("""
            INSERT INTO cursors (bot_id, scope, pts, qts, date, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(bot_id, scope) DO UPDATE SET
                pts=excluded.pts, qts=excluded.qts, date=excluded.date, updated_at=CURRENT_TIMESTAMP
        """, (bot_id, SCOPE, *new))

    await writer.submit(op)
    if control is not None:
        control.media.committed(messages, others)
        # Check only after the live transaction commits. A late incoming
        # message temporarily yields background capacity to the live poller.
        now = datetime.now(timezone.utc).timestamp()
        if gap or any(not getattr(m, "out", False) and getattr(m, "date", None)
                      and now - m.date.timestamp() > 8 for m in messages):
            control.recover_at = control.clock() + 10
    return kind


async def mark_bot(writer, bot_id, status, error):
    try:
        await writer.submit(lambda conn: conn.execute(
            "UPDATE bots SET status=?, last_error=? WHERE id=?", (status, error, bot_id)))
    except Exception as exc:
        log.warning("Could not record status for %s (%s)", bot_id, type(exc).__name__)


async def reconcile(client, store, writer, bot_id, rng=None, sleep=asyncio.sleep, *, control=None):
    rng = rng or random.Random()
    delay = 1.0
    failures = 0
    while True:
        flood = 0
        if control is not None:
            control.live_busy = True
            started = control.clock()
        try:
            kind = await pull_once(client, store, writer, bot_id, control=control)
        except errors.FloodWaitError as exc:
            kind, flood = "error", exc.seconds
            await writer.submit(lambda c: record_event(c, bot_id, "flood_wait", f"getDifference · {exc.seconds} s"))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Message sync for %s will retry (%s)", bot_id, type(exc).__name__)
            kind = "error"
            failures += 1
            # A bot that is connected but collects nothing must not look healthy.
            if failures == FAILURES_BEFORE_ALERT:
                await mark_bot(writer, bot_id, "error",
                               f"Ma’lumot yig‘ish to‘xtab qoldi ({type(exc).__name__}). "
                               "Har 30 soniyada qayta urinilmoqda.")
        else:
            if failures >= FAILURES_BEFORE_ALERT:
                await mark_bot(writer, bot_id, "running", None)
            failures = 0
        delay = next_delay(delay, kind)
        CURRENT_DELAY[bot_id] = max(flood, delay)
        wait = max(flood, jitter(delay, rng))
        if control is not None:
            control.live_finished(kind, wait, slow=control.clock() - started > 3)
        await sleep(wait)
