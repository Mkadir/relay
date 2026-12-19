"""Manually started historical import, independent of the live update cursor."""
import asyncio
import logging
import time
from contextvars import ContextVar

import psycopg
from telethon import functions, types

from history_control import Deferred, FLOODS
from message_sync import private_contact
from store import PostgresConnection, message_values, record_event, user_values

log = logging.getLogger(__name__)
history_rpc = ContextVar("history_rpc", default=None)
PAGE_SIZE = 200


def status(store, bot_id):
    row = store.one("SELECT * FROM history_restore WHERE bot_id=?", bot_id)
    if row is None:
        return None
    # The panel's clock may differ from the server's clock.
    return {**dict(row), "retry_in": max(0, row["retry_at"] - time.time())}


def begin(store, bot_id):
    row = status(store, bot_id)
    if row is None:
        upper = store.one("""
            SELECT MAX(CAST(message_id AS BIGINT)) AS upper FROM messages WHERE bot_id=?
        """, bot_id)["upper"]
        if not upper:
            raise ValueError("Avval botga bitta shaxsiy xabar yuboring. Tiklash uchun xabar ID’si kerak.")
        store.write("""
            INSERT INTO history_restore(bot_id, upper_id, next_id, state) VALUES (?, ?, ?, 'running')
            ON CONFLICT(bot_id) DO NOTHING
        """, bot_id, upper, upper)
    elif row["state"] in ("paused", "error"):
        store.write("""UPDATE history_restore SET state='running', error=NULL
                       WHERE bot_id=? AND state IN ('paused', 'error')""", bot_id)
    return status(store, bot_id)


def pause(store, bot_id):
    row = status(store, bot_id)
    if row is None or row["state"] not in ("running", "paused"):
        raise ValueError("Faqat davom etayotgan tiklashni pauzaga qo‘yish mumkin.")
    store.write("UPDATE history_restore SET state='paused' WHERE bot_id=? AND state='running'", bot_id)
    return status(store, bot_id)


def missing_ids(conn, bot_id, high, low):
    # MTProto addresses private messages by ID within this bot's account.
    # Match the text column directly so the (bot_id, message_id) index works.
    ids = range(low, high + 1)
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(f"""
        SELECT message_id FROM messages
        WHERE bot_id=? AND message_id IN ({placeholders})
          AND (chat_id=user_id OR chat_id IS NULL)
    """, (bot_id, *map(str, ids)))
    present = {row["message_id"] for row in rows}
    return [i for i in ids if str(i) not in present]


def plan_page(conn, bot_id, high, target, pack):
    # Always cover one contiguous descending range. Stop at the last requested
    # hole, never at the end of a lookahead containing unrequested holes.
    low = max(1, high - target + 1)
    missing = missing_ids(conn, bot_id, high, low)
    if pack and low > 1 and len(missing) < target:
        end = low - 1
        low = max(1, high - 4 * PAGE_SIZE + 1)
        missing = missing_ids(conn, bot_id, end, low) + missing
        if len(missing) > target:
            missing = missing[-target:]
            low = missing[0]
    return low, missing


async def request_messages(client, ids, *, control=None, source="history"):
    if control is not None:
        return await control.request(source, lambda: request_messages(client, ids))
    request = functions.messages.GetMessagesRequest([types.InputMessageID(i) for i in ids])
    token = history_rpc.set(client)
    try:
        return await client(request)
    finally:
        history_rpc.reset(token)


def record_wait(conn, bot_id, high, seconds):
    # A pause during the RPC must still honor Telegram's deadline on resume.
    now = time.time()
    changed = conn.execute("""
        UPDATE history_restore SET retry_at=?, wait_count=wait_count+1,
            wait_seconds=wait_seconds+?, last_wait_seconds=?
        WHERE bot_id=? AND next_id=? AND state IN ('running','paused') AND retry_at<=?
    """, (now + seconds, seconds, seconds, bot_id, high, now))
    if changed.rowcount:
        record_event(conn, bot_id, "flood_wait", f"Tarixni tiklash · {seconds} s")


def insert_contacts(conn, bot_id, user_ids, contacts):
    # Live delivery writes the contact before the message. Keep that order and
    # avoid taking update locks on every active user touched by an old page.
    rows = [user_values(bot_id, uid, *private_contact(int(uid), contacts.get(int(uid))))
            for uid in sorted(user_ids)]
    values = ",".join(["(?,?,?,?,?,?)"] * len(rows))
    inserted = conn.execute(f"""
        INSERT INTO users(bot_id, user_id, username, first_name, last_name, access_hash)
        VALUES {values} ON CONFLICT(bot_id, user_id) DO NOTHING RETURNING user_id
    """, tuple(value for row in rows for value in row))
    added = {row[0] for row in inserted}

    # An earlier block event may have created an empty contact. Fill gaps only:
    # a concurrent live profile, its access hash and blocked flag must survive.
    partial = [row for row in rows if row[1] not in added and any(row[2:])]
    if partial:
        values = ",".join(["(?,?,?,?,?,?)"] * len(partial))
        conn.execute(f"""
            WITH incoming(bot_id, user_id, username, first_name, last_name, access_hash) AS (VALUES {values})
            UPDATE users AS u SET
                username = COALESCE(u.username, i.username), first_name = COALESCE(u.first_name, i.first_name),
                last_name = COALESCE(u.last_name, i.last_name), access_hash = COALESCE(u.access_hash, i.access_hash)
            FROM incoming AS i
            WHERE u.bot_id=i.bot_id AND u.user_id=i.user_id AND (
                (u.username IS NULL AND i.username IS NOT NULL) OR
                (u.first_name IS NULL AND i.first_name IS NOT NULL) OR
                (u.last_name IS NULL AND i.last_name IS NOT NULL) OR
                (u.access_hash IS NULL AND i.access_hash IS NOT NULL))
        """, tuple(value for row in partial for value in row))
    return len(added)


def save_batch(conn, bot_id, high, low, result, *, skipped=0, request_ms=None):
    if result is None and skipped != high - low + 1:
        raise ValueError("Missing history response")
    if isinstance(conn, PostgresConnection):
        # Yield to a concurrent live update instead of waiting on the same
        # user or message while holding locks on the rest of the page.
        conn.execute("SET LOCAL lock_timeout = '75ms'")
    # Claim the checkpoint before saving any rows. This update locks the job
    # until the writer commits the messages and counters in the same transaction.
    claimed = conn.execute("""
        UPDATE history_restore SET next_id=?, state=?, retry_at=0,
            skipped_ids=skipped_ids+?, skipped_batches=skipped_batches+?,
            last_request_ms=COALESCE(?, last_request_ms)
        WHERE bot_id=? AND state='running' AND next_id=?
    """, (low - 1, "complete" if low == 1 else "running", skipped, int(result is None),
          request_ms, bot_id, high))
    if not claimed.rowcount:
        return
    if result is None:
        return 0

    messages = {
        (str(m.peer_id.user_id), str(m.id)): m for m in result.messages
        if isinstance(m, (types.Message, types.MessageService)) and isinstance(m.peer_id, types.PeerUser)
    }
    if not messages:
        return 0

    # At most 200 keys, fetched together instead of two SELECTs per message.
    pairs = ",".join("(?, ?)" for _ in messages)
    existing = conn.execute(f"""
        WITH batch(chat_id, message_id) AS (VALUES {pairs})
        SELECT m.chat_id, m.message_id FROM batch AS b
        JOIN messages AS m ON m.bot_id=? AND m.chat_id=b.chat_id AND m.message_id=b.message_id
    """, (*[part for key in messages for part in key], bot_id))
    for row in existing:
        messages.pop((row["chat_id"], row["message_id"]))
    if not messages:
        return 0

    contacts = {user.id: user for user in result.users}
    rows = [message_values(conn, bot_id, uid, message, "out" if message.out else "in")
            for (uid, _), message in messages.items()]
    added_users = insert_contacts(conn, bot_id, {uid for uid, _ in messages}, contacts)
    values = ",".join(["(?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)"] * len(rows))
    # A live transaction may have inserted a message since the lookup above.
    # Only rows actually inserted by this job belong in its progress counters.
    inserted = conn.execute(f"""
        INSERT INTO messages(bot_id, user_id, chat_id, message_id, text, received_at,
                             direction, media_type, sender, media_json, collected_at)
        VALUES {values} ON CONFLICT(bot_id, chat_id, message_id) DO NOTHING RETURNING id
    """, tuple(value for row in rows for value in row))
    added_messages = len(inserted.fetchall())
    conn.execute("""
        UPDATE history_restore SET added_users=added_users+?, added_messages=added_messages+?
        WHERE bot_id=?
    """, (added_users, added_messages, bot_id))
    return added_messages


async def restore(client, store, bot_id, writer, sleep=asyncio.sleep, *, control=None):
    """Advance only after a complete batch and its contacts are committed."""
    adaptive = control is not None and control.adaptive
    while True:
        row = await asyncio.to_thread(status, store, bot_id)
        if not row or row["state"] != "running":
            if control is not None:
                control.idle()
            await sleep(2)
            continue
        if control is not None:
            control.start()
            if control.protecting_live():
                await sleep(0.5)
                continue
        if row["retry_in"] > 0:
            await sleep(row["retry_in"])
            continue
        high = row["next_id"]
        target = control.size if adaptive else PAGE_SIZE
        try:
            low, missing = await writer.submit(lambda conn: plan_page(
                conn, bot_id, high, target, adaptive))
            skipped = high - low + 1 - len(missing)
            result = request_ms = None
            if missing:
                started = time.monotonic()
                result = await request_messages(client, missing, control=control)
                request_ms = round((time.monotonic() - started) * 1000)
                if adaptive and {m.id for m in result.messages} != set(missing):
                    # MessageEmpty explicitly accounts for deleted messages.
                    # Never commit past an ID omitted from an incomplete reply.
                    raise ValueError("Incomplete history response")
            delay = 0.25
            while True:
                try:
                    added = await writer.submit(lambda conn: save_batch(
                        conn, bot_id, high, low, result, skipped=skipped, request_ms=request_ms))
                    if adaptive and added is not None:
                        control.committed(high - low + 1, len(missing), added)
                    break
                except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
                    # PostgreSQL rolled the whole transaction back. Reuse the
                    # fetched page and recheck the pause flag and cursor on retry.
                    await sleep(delay)
                    delay = min(delay * 2, 5)
        except Deferred as exc:
            await sleep(exc.seconds)
            continue
        except FLOODS as exc:
            seconds = max(1, exc.seconds)
            await writer.submit(lambda conn: record_wait(conn, bot_id, high, seconds))
            continue
        except (psycopg.OperationalError, psycopg.InterfaceError):
            # The supervisor will reopen the job at its committed checkpoint.
            raise
        except Exception as exc:
            log.warning("History restore paused for %s (%s)", bot_id, type(exc).__name__)
            await asyncio.to_thread(store.write, """
                UPDATE history_restore SET state='error', error=?
                WHERE bot_id=? AND state='running' AND next_id=?
            """, type(exc).__name__, bot_id, high)
            continue
        # Keep the usual spacing between RPCs. Local pages only need to yield
        # briefly so a long contiguous archive doesn't monopolize the pool.
        interval = control.interval if control is not None else 1
        await sleep(interval if missing else 0.02)
