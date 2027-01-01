import asyncio
import json
import logging
import math
import os
import re
import sqlite3
import time
from downloads import Policy, snapshot
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import uuid4

from dotenv import load_dotenv
import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from telethon import errors, types
from telethon.errors import RPCError
from telethon.tl.types import InputPeerUser

import broadcasts
import archive_stats
import history_restore
import server_metrics
import disk_alerts
from history_control import Deferred, FLOODS
import outbox
import views
from listeners import Listeners
from file_archive import archive_path, archive_root, safe_mime
from media import FILE_TYPES_SQL, describe
from store import Store

BASE = Path(__file__).resolve().parent
log = logging.getLogger(__name__)
load_dotenv(BASE / ".env")
lifecycle_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(application):
    admin_key = os.environ["ADMIN_API_KEY"].strip()
    telegram_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    telegram_id = int(os.getenv("TELEGRAM_API_ID") or 0)
    key = bytes.fromhex(os.environ["ENCRYPTION_KEY"])
    if len(key) != 32 or not admin_key:
        raise RuntimeError("Backend konfiguratsiyasini backend/.env faylida tekshiring")

    database_url = os.getenv("DATABASE_URL")
    if database_url:
        store = Store(database_url)
    elif "DB_FILE" in os.environ:  # Backwards-compatible SQLite override for existing installs/tests.
        store = Store(BASE / os.environ["DB_FILE"])
    else:
        store = Store("postgresql://relay:relay@localhost:5432/relay")
    listeners = Listeners(store, telegram_id, telegram_hash, key)
    # Panelda saqlangan Telegram kalitlari .env'dagidan ustun turadi.
    saved = {row["key"]: row["value"] for row in store.all(
        "SELECT key, value FROM settings WHERE key IN ('telegram_api_id','telegram_api_hash')")}
    if saved.get("telegram_api_id") and saved.get("telegram_api_hash"):
        listeners.api_id = int(saved["telegram_api_id"])
        listeners.api_hash = listeners.unseal(saved["telegram_api_hash"])
    application.state.store = store
    application.state.listeners = listeners
    application.state.server_monitor = server_metrics.ServerMonitor()
    application.state.admin_key = admin_key.encode()
    try:
        for row in store.all("SELECT id, token_enc FROM bots WHERE telegram_id IS NULL"):
            bot_id = listeners.unseal(row["token_enc"]).split(":", 1)[0]
            store.write("UPDATE OR IGNORE bots SET telegram_id=? WHERE id=?", bot_id, row["id"])
        # A bot that was in error when the service stopped is retried too; only a stop by the admin sticks.
        for row in store.all("SELECT * FROM bots WHERE status IN ('running', 'starting', 'error')"):
            listeners.start(row)
        alerts = asyncio.create_task(disk_alerts.watch())
        try:
            yield
        finally:
            alerts.cancel()
            await asyncio.gather(alerts, return_exceptions=True)
    finally:
        await listeners.close()
        store.db.close()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[os.getenv("CORS_ORIGIN", "http://localhost:5173")],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, _error):
    return JSONResponse(status_code=422, content={"detail": "Kiritilgan ma’lumotlarni tekshiring"})


async def authorize(authorization: Annotated[str | None, Header()] = None):
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not compare_digest(token.encode(), app.state.admin_key):
        raise HTTPException(401, "Admin kaliti noto‘g‘ri", headers={"WWW-Authenticate": "Bearer"})


api = APIRouter(prefix="/api", dependencies=[Depends(authorize)])
BOT_COLUMNS = "id, name, status, telegram_id, last_error, created_at"


class BotToken(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, hide_input_in_errors=True)
    token: str = Field(min_length=20, max_length=200)


class NewBot(BotToken):
    name: str = Field(min_length=1, max_length=100)


class Outgoing(BaseModel):
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,96}$")
    userId: str = Field(pattern=r"^[1-9][0-9]{0,19}$")
    text: str = Field(min_length=1, max_length=4096)


class TelegramSettings(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, hide_input_in_errors=True)
    api_id: int = Field(ge=1, le=2**31 - 1)
    # Bo'sh qoldirilsa, saqlangan hash o'zgarmaydi.
    api_hash: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{32}$")


def get_bot(bot_id):
    row = app.state.store.one("SELECT * FROM bots WHERE id=?", bot_id)
    if not row:
        raise HTTPException(404, "Bot topilmadi")
    return row


def telegram_id_from_token(token):
    if not re.fullmatch(r"[1-9][0-9]{0,19}:[A-Za-z0-9_-]+", token):
        raise HTTPException(400, "Bot tokeni formati noto‘g‘ri")
    return token.split(":", 1)[0]


def telegram_settings():
    listeners = app.state.listeners
    saved = app.state.store.one("SELECT 1 FROM settings WHERE key='telegram_api_hash'")
    configured = bool(listeners.api_id and listeners.api_hash)
    return {
        "api_id": listeners.api_id or None,
        # Hash to'liq qaytarilmaydi: faqat qaysi biri saqlanganini tanish uchun oxirgi 4 belgi.
        "api_hash_hint": listeners.api_hash[-4:] if listeners.api_hash else None,
        "source": "panel" if saved else "env" if configured else None,
    }


@api.get("/settings")
def get_settings():
    return {"telegram": telegram_settings()}


@api.post("/settings/telegram")
async def save_telegram_settings(data: TelegramSettings):
    store, listeners = app.state.store, app.state.listeners
    api_hash = data.api_hash.lower() if data.api_hash else listeners.api_hash
    if not api_hash:
        raise HTTPException(400, "API_HASH ni kiriting")
    with store.db:
        store.db.executemany(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP""",
            [("telegram_api_id", str(data.api_id)), ("telegram_api_hash", listeners.seal(api_hash))],
        )
    async with lifecycle_lock:
        listeners.api_id, listeners.api_hash = data.api_id, api_hash
        # Ishlab turgan botlarga tegilmaydi; xato bilan to'xtaganlari yangi kalitlar bilan qayta ulanadi.
        failed = [row for row in store.all("SELECT * FROM bots WHERE status='error'")
                  if row["id"] not in listeners.tasks]
        for row in failed:
            listeners.start(row)
    return {"telegram": telegram_settings(), "restarted": len(failed)}


@api.get("/bots")
def bots():
    return app.state.store.all(f"SELECT {BOT_COLUMNS} FROM bots ORDER BY created_at DESC")


@api.post("/bots", status_code=201)
async def add_bot(data: NewBot):
    telegram_id = telegram_id_from_token(data.token)
    store, listeners = app.state.store, app.state.listeners
    bot_id = str(uuid4())
    try:
        store.write(
            "INSERT INTO bots (id, name, token_enc, telegram_id) VALUES (?, ?, ?, ?)",
            bot_id, data.name, listeners.seal(data.token), telegram_id,
        )
    except (sqlite3.IntegrityError, psycopg.IntegrityError):
        raise HTTPException(409, "Bu bot allaqachon qo‘shilgan") from None
    listeners.start(get_bot(bot_id))
    return dict(store.one(f"SELECT {BOT_COLUMNS} FROM bots WHERE id=?", bot_id))


@api.post("/bots/{bot_id}/token", status_code=202)
async def replace_token(bot_id: str, data: BotToken):
    telegram_id = telegram_id_from_token(data.token)
    async with lifecycle_lock:
        row = get_bot(bot_id)
        listeners = app.state.listeners
        old_id = listeners.unseal(row["token_enc"]).split(":", 1)[0]
        if telegram_id != old_id:
            raise HTTPException(400, "Token boshqa botga tegishli")
        await listeners.stop(bot_id)
        app.state.store.write(
            "UPDATE bots SET token_enc=?, session='' WHERE id=?", listeners.seal(data.token), bot_id,
        )
        listeners.start(get_bot(bot_id))
    return {"ok": True}


@api.post("/bots/{bot_id}/start", status_code=202)
async def start_bot(bot_id: str):
    async with lifecycle_lock:
        app.state.listeners.start(get_bot(bot_id))
    return {"ok": True}


@api.post("/bots/{bot_id}/stop")
async def stop_bot(bot_id: str):
    async with lifecycle_lock:
        get_bot(bot_id)
        await app.state.listeners.stop(bot_id)
    return {"ok": True}


def history_response(bot_id, row):
    if not row:
        return {"state": "idle"}
    control = app.state.listeners.controls.get(bot_id)
    if control is not None and control.adaptive:
        return {**row, "adaptive": control.metrics(row)}
    return row


@api.get("/bots/{bot_id}/history")
def history_status(bot_id: str):
    get_bot(bot_id)
    row = history_restore.status(app.state.store, bot_id)
    return history_response(bot_id, row)


@api.post("/bots/{bot_id}/history", status_code=202)
def restore_history(bot_id: str):
    get_bot(bot_id)
    if bot_id not in app.state.listeners.clients:
        raise HTTPException(409, "Avval botni ishga tushiring")
    try:
        return history_response(bot_id, history_restore.begin(app.state.store, bot_id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@api.post("/bots/{bot_id}/history/pause")
def pause_history(bot_id: str):
    get_bot(bot_id)
    try:
        return history_response(bot_id, history_restore.pause(app.state.store, bot_id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@api.get("/bots/{bot_id}/users")
def users(bot_id: str):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT u.user_id, u.username, u.first_name, u.last_name, u.updated_at,
               COALESCE(NULLIF(substr(m.text, 1, 120), ''), m.media_type) AS preview,
               m.received_at AS last_message_at, m.direction AS last_direction
        FROM users AS u
        LEFT JOIN messages AS m ON m.id = (
            SELECT recent.id FROM messages AS recent
            WHERE recent.bot_id=u.bot_id AND recent.user_id=u.user_id
            ORDER BY CAST(recent.message_id AS BIGINT) DESC LIMIT 1
        )
        WHERE u.bot_id=? ORDER BY COALESCE(m.received_at, u.updated_at) DESC, u.user_id
    """, bot_id)


@api.get("/bots/{bot_id}/messages")
def messages(bot_id: str, userId: str | None = None, limit: int = Query(100, ge=1, le=500),
             before: int | None = Query(None, ge=1), around: int | None = Query(None, ge=1, le=2**31-1)):
    get_bot(bot_id)
    store = app.state.store
    fields = """
        SELECT m.id, m.user_id, m.message_id, m.text, m.received_at, m.direction, m.media_type,
               m.sender, m.media_json, m.media_loaded_at,
               CASE WHEN cs.resolved_message_id IS NOT NULL
                    THEN CAST(m.message_id AS BIGINT) <= CAST(cs.resolved_message_id AS BIGINT)
                    ELSE datetime(cs.resolved_at) >= datetime(m.received_at) END AS resolved
        FROM messages m LEFT JOIN conversation_state cs ON cs.bot_id=m.bot_id AND cs.user_id=m.user_id
        WHERE m.bot_id=?
    """
    params = [bot_id]
    if userId is not None:
        fields += " AND m.user_id=?"
        params.append(userId)
    mid = "CAST(m.message_id AS BIGINT)"
    if around is not None and before is None:
        if not userId:
            raise HTTPException(422, "Xabarni ochish uchun suhbatni tanlang")
        # Two bounded index scans also reach messages far outside the live page.
        newer = store.all(fields + f" AND {mid}>? ORDER BY {mid} LIMIT ?", *params, around, limit // 2)
        older = store.all(fields + f" AND {mid}<=? ORDER BY {mid} DESC LIMIT ?", *params, around, limit-len(newer))
        if not older or older[0]["message_id"] != str(around):
            raise HTTPException(404, "Bu xabar suhbatda topilmadi")
        rows = [*reversed(newer), *older]
    else:
        if before is not None:
            fields += f" AND {mid}<?"
            params.append(before)
        order = f"{mid} DESC" if userId else f"m.received_at DESC, {mid} DESC"
        rows = store.all(fields + f" ORDER BY {order} LIMIT ?", *params, limit)
    for row in rows:
        row["resolved"] = bool(row["resolved"])
    return rows


@api.get("/bots/{bot_id}/updates")
def updates(bot_id: str, limit: int = Query(50, ge=1, le=200)):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT id, kind, received_at, payload_json FROM updates WHERE bot_id=? ORDER BY id DESC LIMIT ?
    """, bot_id, limit)


@api.get("/bots/{bot_id}/gaps")
def gaps(bot_id: str):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT id, scope, from_pts, to_pts, started_at, reason, recovered
        FROM gaps WHERE bot_id=? ORDER BY id DESC
    """, bot_id)


MAX_MEDIA_BYTES = 50 * 1024 * 1024
STALE_REFERENCE = (errors.FileReferenceExpiredError, errors.FileReferenceInvalidError,
                   errors.FileReferenceEmptyError, errors.FilerefUpgradeNeededError)


def sniff(data, fallback):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return fallback or "application/octet-stream"


async def download_file(client, media, thumb, source):
    if media is None:
        raise HTTPException(404, "Fayl topilmadi yoki o‘chirilgan")
    document = getattr(media, "document", None)
    size = getattr(document, "size", 0)
    if not thumb and size > MAX_MEDIA_BYTES:
        raise HTTPException(413, f"Fayl juda katta ({size // (1024 * 1024)} MB) — uni Telegram’da oching")
    # Passing the media alone keeps any reference refresh on our scheduled path.
    data = await client.download_media(media, file=bytes, thumb=-1 if thumb else None)
    if not data:
        raise HTTPException(404, "Bu xabar uchun fayl yo‘q")
    mime = None if thumb else getattr(document, "mime_type", None)
    return Response(content=data, media_type=sniff(data, mime),
                    headers={"Cache-Control": "private, max-age=86400", "Vary": "Authorization", "X-Media-Source": source})


def media_connection(bot_id):
    client = app.state.listeners.clients.get(bot_id)
    control = app.state.listeners.controls.get(bot_id)
    if not client or not client.is_connected() or control is None:
        get_bot(bot_id)
        raise HTTPException(409, "Faylni ko‘rish uchun botni ishga tushiring")
    return client, control


async def preview_message(client, control, message_id):
    async def fetch(ids):
        return await history_restore.request_messages(client, ids, control=control, source="preview")

    control.prioritize_preview()
    # Reserve the next background slot even if an in-flight batch runs long.
    with control.downloading():
        return await control.media.lookup_message(message_id, fetch)


@contextmanager
def media_errors():
    try:
        yield
    except (Deferred, *FLOODS) as exc:
        seconds = max(1, math.ceil(exc.seconds))
        raise HTTPException(429, f"{seconds} soniyadan keyin qayta urinib ko‘ring",
                            headers={"Retry-After": str(seconds)}) from None
    except (RPCError, OSError) as exc:
        raise HTTPException(502, f"Telegram faylni bermadi ({type(exc).__name__})") from None


@api.get("/bots/{bot_id}/media/{message_id}")
async def media_file(bot_id: str, message_id: int, thumb: bool = False, userId: str | None = None):
    def archived():
        row = app.state.store.one("""SELECT id, bot_id, user_id, message_id, media_type, archive_mime
            FROM messages WHERE bot_id=? AND message_id=? AND (? IS NULL OR user_id=?)
              AND (chat_id=user_id OR chat_id IS NULL) AND direction='in' AND archive_mime IS NOT NULL
            LIMIT 1""", bot_id, str(message_id), userId, userId)
        if row and (not thumb or row["media_type"] == "MessageMediaPhoto"):
            path = archive_path(archive_root(), row)
            if path.is_file():
                return FileResponse(path, media_type=safe_mime(row["archive_mime"]), headers={
                    "Cache-Control": "private, max-age=86400", "Vary": "Authorization", "X-Media-Source": "archive",
                    "Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox"})
            app.state.store.write("UPDATE messages SET archive_mime=NULL, archive_hash=NULL, archive_done=NULL, archive_retry_at=0 WHERE id=?", row["id"])
        return None

    local = await asyncio.to_thread(archived)
    if local is not None:
        return local
    client, control = media_connection(bot_id)
    refs = control.media
    with media_errors():
        media = refs.get(message_id, userId)
        response = None
        if media is not None:
            source = "live" if message_id in refs.live else "cache"
            try:
                with control.downloading():
                    response = await download_file(client, media, thumb, source)
            except STALE_REFERENCE:
                refs.discard(message_id)
        if response is None:
            message = await preview_message(client, control, message_id)
            if userId is not None and (not isinstance(getattr(message, "peer_id", None), types.PeerUser)
                                       or str(message.peer_id.user_id) != userId):
                raise HTTPException(404, "Bu xabar suhbatda topilmadi")
            if message is not None:
                refs.remember(message, live=False)
            try:
                with control.downloading():
                    response = await download_file(client, getattr(message, "media", None), thumb, "telegram")
            except STALE_REFERENCE:
                refs.discard(message_id)
                raise
    if not thumb:
        try:
            await asyncio.to_thread(app.state.store.write, f"""
                UPDATE messages SET media_loaded_at=CURRENT_TIMESTAMP
                WHERE bot_id=? AND message_id=? AND (? IS NULL OR user_id=?)
                  AND (chat_id=user_id OR chat_id IS NULL) AND media_type IN {FILE_TYPES_SQL} AND media_loaded_at IS NULL
            """, bot_id, str(message_id), userId, userId)
        except (sqlite3.Error, psycopg.Error) as exc:
            log.warning("Could not record completed media download (%s)", type(exc).__name__)
    return response


@api.post("/bots/{bot_id}/messages/{message_id}/load")
async def load_attachment(bot_id: str, message_id: int, userId: str = Query(min_length=1, max_length=32)):
    store = app.state.store
    row = await asyncio.to_thread(store.one, """
        SELECT id, text, media_json FROM messages WHERE bot_id=? AND user_id=? AND message_id=?
          AND (chat_id=user_id OR chat_id IS NULL) AND media_type IS NOT NULL
    """, bot_id, userId, str(message_id))
    if not row:
        raise HTTPException(404, "Bu biriktirma suhbatda topilmadi")
    original = row["media_json"]
    try:
        known = json.loads(original) if original else None
    except ValueError:
        known = None
    if isinstance(known, dict) and isinstance(known.get("type"), str) and known["type"]:
        return {"text": row["text"], "media_json": row["media_json"]}
    client, control = media_connection(bot_id)
    with media_errors():
        message = await preview_message(client, control, message_id)
    if isinstance(message, types.MessageEmpty):
        details, caption = {"type": "unavailable"}, None
    elif message is None:
        raise HTTPException(502, "Telegram xabarni qaytarmadi. Qayta urinib ko‘ring")
    elif not isinstance(message.peer_id, types.PeerUser) or str(message.peer_id.user_id) != userId:
        raise HTTPException(404, "Bu xabar suhbatda topilmadi")
    else:
        control.media.remember(message, live=False)
        details, caption = describe(message) or {"type": "unavailable"}, getattr(message, "message", None)

    def save():
        with store.session() as conn, conn:
            saved = conn.execute("""UPDATE messages SET media_json=CASE WHEN media_json IS NULL OR media_json=?
                       THEN ? ELSE media_json END,
                       text=COALESCE(NULLIF(text,''), ?, text)
                       WHERE id=? AND bot_id=? AND user_id=? RETURNING text, media_json""",
                                 (original, json.dumps(details, ensure_ascii=False, default=str), caption,
                                  row["id"], bot_id, userId)).fetchone()
            return dict(saved) if saved else None
    result = await asyncio.to_thread(save)
    if result is None:
        raise HTTPException(404, "Bu xabar suhbatda topilmadi")
    return result


SEND_WAIT = 12


def previous_send(store, bot_id, data):
    row = store.one("SELECT * FROM outbox WHERE request_id=?", data.request_id)
    if not row:
        return None
    if (row["bot_id"], row["user_id"], row["text"]) != (bot_id, data.userId, data.text):
        raise HTTPException(409, "Ushbu so‘rov identifikatori boshqa xabar uchun ishlatilgan")
    if row["status"] == "sent":
        return {"ok": True, "messageId": str(row["message_id"])}
    if row["status"] == "queued":
        return {"ok": True, "queued": True, "outboxId": row["id"]}
    raise HTTPException(502, f"Telegram xabarni yubormadi ({row['error'] or row['status']})",
                        headers={"X-Relay-Delivery": "failed"})


@api.post("/bots/{bot_id}/send")
async def send(bot_id: str, data: Outgoing):
    """Queue the reply; the outbox worker sends it within Telegram's rate limit and awaits FloodWaits."""
    get_bot(bot_id)
    if not data.text.strip():
        raise HTTPException(400, "Xabarni kiriting")
    store = app.state.store
    previous = previous_send(store, bot_id, data)
    if previous:
        return previous
    if store.one("SELECT 1 FROM users WHERE bot_id=? AND user_id=?", bot_id, data.userId) is None:
        raise HTTPException(404, "Foydalanuvchi ushbu bot bazasida topilmadi")
    client = app.state.listeners.clients.get(bot_id)
    if not client or not client.is_connected():
        raise HTTPException(409, "Bot Telegram’ga ulanmagan")
    with store.db:
        inserted = store.db.execute("""
            INSERT INTO outbox (bot_id, user_id, text, request_id) VALUES (?, ?, ?, ?)
            ON CONFLICT(request_id) DO NOTHING RETURNING id
        """, (bot_id, data.userId, data.text, data.request_id)).fetchone()
        if not inserted:
            return previous_send(store, bot_id, data)
        outbox_id = inserted[0]
    future = outbox.waiter(outbox_id)
    app.state.listeners.wake(bot_id)
    try:
        message_id = await asyncio.wait_for(future, SEND_WAIT)
    except asyncio.TimeoutError:
        return {"ok": True, "queued": True, "outboxId": outbox_id}
    except RuntimeError as exc:
        raise HTTPException(502, f"Telegram xabarni yubormadi ({exc})",
                            headers={"X-Relay-Delivery": "failed"}) from None
    finally:
        outbox.discard_waiter(outbox_id)
    return {"ok": True, "messageId": str(message_id)}


api.include_router(views.router)
api.include_router(server_metrics.router)
api.include_router(archive_stats.router)
api.include_router(broadcasts.router)
@api.get("/downloads")
async def downloads(bot: str = ""):
    archive = app.state.listeners.file_archive
    scheduler = archive.scheduler
    result = await asyncio.to_thread(snapshot, app.state.store, archive.root, bot)
    scheduler.sample()
    active = list(scheduler.active.values())
    result["queue"] = [r for r in result["queue"] if r["id"] not in scheduler.active]
    return dict(**result, active=active, speed=scheduler.speed, capacity=scheduler.capacity,
                policy=scheduler.policy(bot), globalPaused=scheduler.policy("").paused,
                waits={k: round(v-time.monotonic()) for k, v in archive.blocked_until.items()
                       if v > time.monotonic()})


@api.post("/downloads/settings")
async def download_settings(policy: Policy, bot: str = ""):
    store = app.state.store
    if bot and not await asyncio.to_thread(store.one, "SELECT id FROM bots WHERE id=?", bot):
        raise HTTPException(404, "Bot topilmadi")
    scheduler = app.state.listeners.file_archive.scheduler
    previous = scheduler.policy(bot)

    def persist():
        with store.session() as conn, conn:
            conn.execute("""INSERT INTO settings(key,value) VALUES(?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=CURRENT_TIMESTAMP""",
                ("downloads:" + bot, policy.model_dump_json()))
            if previous.excluded != policy.excluded or previous.max_mib != policy.max_mib:
                conn.execute("""UPDATE messages SET archive_error=NULL,archive_retry_at=0
                    WHERE archive_error='Filtered' AND archive_mime IS NULL""" +
                    (" AND bot_id=?" if bot else ""), (bot,) if bot else ())

    await asyncio.to_thread(persist)
    scheduler.policies[bot] = policy
    scheduler.deadlines.pop(bot, None)
    scheduler.capacity = min(scheduler.capacity, scheduler.ceiling)
    scheduler.wake.set()
    return policy


@api.post("/downloads/{row_id}/promote")
async def promote_download(row_id: int):
    archive = app.state.listeners.file_archive
    if row_id in archive.scheduler.active:
        raise HTTPException(409, "Fayl yuklanmoqda")
    def promote():
        store = app.state.store
        with store.session() as conn, conn:
            return conn.execute(f"""UPDATE messages SET archive_priority=1,
                archive_retry_at=CASE WHEN archive_error IS NOT NULL AND archive_error<>'FloodWait'
                                      THEN 0 ELSE archive_retry_at END
                WHERE id=? AND direction='in' AND (chat_id=user_id OR chat_id IS NULL)
                AND media_type IN {FILE_TYPES_SQL} AND archive_mime IS NULL
                AND archive_retry_at IS NOT NULL RETURNING id""", (row_id,)).fetchone()
    if not await asyncio.to_thread(promote):
        raise HTTPException(409, "Fayl navbatda yo‘q")
    return {"ok": True}


@api.post("/downloads/{row_id}/{action}")
async def control_file(row_id: int, action: Literal["pause", "resume", "cancel"]):
    archive = app.state.listeners.file_archive
    if not await archive.control_file(app.state.store, row_id, action):
        raise HTTPException(409, "Yuklama holati o‘zgardi. Ro‘yxatni yangilang.")
    return {"ok": True}


app.include_router(api)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "3001")))
