"""Fill in media details for messages stored before they were recorded.

Rows with a media_type but no media_json are fetched again by id, 100 at a time,
and described. A message Telegram no longer has is marked "unavailable", so it
is not asked for again. When nothing is left the worker only checks now and then.
"""
import asyncio
import json
import logging

from telethon import functions, types

from history_control import Deferred, FLOODS
from history_restore import request_messages
from media import describe

log = logging.getLogger(__name__)


async def backfill_media(client, store, writer, bot_id, sleep=asyncio.sleep, batch=100, *, control=None):
    while True:
        rows = await asyncio.to_thread(store.all, """
            SELECT id, message_id FROM messages
            WHERE bot_id = ? AND media_type IS NOT NULL AND media_json IS NULL
            ORDER BY id DESC LIMIT ?
        """, bot_id, batch)
        if not rows:
            await sleep(300)
            continue
        ids = [int(row["message_id"]) for row in rows]
        try:
            if control is None:
                result = await client(functions.messages.GetMessagesRequest([types.InputMessageID(i) for i in ids]))
            else:
                result = await request_messages(client, ids, control=control, source="backfill")
        except Deferred as exc:
            await sleep(exc.seconds)
            continue
        except FLOODS as exc:
            await sleep(exc.seconds + 1)
            continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Media backfill for %s will retry (%s)", bot_id, type(exc).__name__)
            await sleep(60)
            continue
        found = {m.id: m for m in result.messages if not isinstance(m, types.MessageEmpty)}

        def op(conn, rows=rows, found=found):
            updates = []
            for row in rows:
                details = describe(found.get(int(row["message_id"]))) or {"type": "unavailable"}
                updates.append((json.dumps(details, ensure_ascii=False, default=str), row["id"], bot_id))
            conn.executemany("""
                UPDATE messages SET media_json = ?
                WHERE id = ? AND bot_id = ? AND media_json IS NULL
            """, updates)

        await writer.submit(op)
        await sleep(1)
