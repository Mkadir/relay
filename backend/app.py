import asyncio
import logging
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import compare_digest
from typing import Annotated
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from telethon.errors import FloodWaitError, RPCError
from telethon import functions
from telethon.tl import types as tl
from telethon.tl.types import InputPeerUser

import broadcasts
import history_restore
import outbox
import views
from listeners import Listeners
from store import Store
from writer import Writer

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

    store = Store(BASE / os.environ.get("DB_FILE", "data.sqlite"))
    writer = Writer(store.open_writer())
    writer_task = asyncio.create_task(writer.run())
    listeners = Listeners(store, telegram_id, telegram_hash, key, writer=writer)
    # Panelda saqlangan Telegram kalitlari .env'dagidan ustun turadi.
    saved = {row["key"]: row["value"] for row in store.all("SELECT key, value FROM settings")}
    if saved.get("telegram_api_id") and saved.get("telegram_api_hash"):
        listeners.api_id = int(saved["telegram_api_id"])
        listeners.api_hash = listeners.unseal(saved["telegram_api_hash"])
    application.state.store = store
    application.state.writer = writer
    application.state.listeners = listeners
    application.state.admin_key = admin_key.encode()
    try:
        for row in store.all("SELECT id, token_enc FROM bots WHERE telegram_id IS NULL"):
            bot_id = listeners.unseal(row["token_enc"]).split(":", 1)[0]
            store.write("UPDATE OR IGNORE bots SET telegram_id=? WHERE id=?", bot_id, row["id"])
        for row in store.all("SELECT * FROM bots WHERE status IN ('running', 'starting')"):
            listeners.start(row)
        yield
    finally:
        await listeners.close()
        await writer.close()
        writer_task.cancel()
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
async def get_settings():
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
async def bots():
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
    except sqlite3.IntegrityError:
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


@api.get("/bots/{bot_id}/history")
async def history_status(bot_id: str):
    get_bot(bot_id)
    row = history_restore.status(app.state.store, bot_id)
    return dict(row) if row else {"state": "idle"}


@api.post("/bots/{bot_id}/history", status_code=202)
async def restore_history(bot_id: str):
    get_bot(bot_id)
    if bot_id not in app.state.listeners.clients:
        raise HTTPException(409, "Avval botni ishga tushiring")
    try:
        return dict(history_restore.begin(app.state.store, bot_id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@api.post("/bots/{bot_id}/history/pause")
async def pause_history(bot_id: str):
    get_bot(bot_id)
    try:
        return dict(history_restore.pause(app.state.store, bot_id))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@api.get("/bots/{bot_id}/users")
async def users(bot_id: str):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT u.user_id, u.username, u.first_name, u.last_name, u.updated_at,
               COALESCE(NULLIF(substr(m.text, 1, 120), ''), m.media_type) AS preview,
               m.received_at AS last_message_at, m.direction AS last_direction
        FROM users AS u
        LEFT JOIN messages AS m ON m.id = (
            SELECT recent.id FROM messages AS recent
            WHERE recent.bot_id=u.bot_id AND recent.user_id=u.user_id
            ORDER BY recent.received_at DESC, CAST(recent.message_id AS INTEGER) DESC LIMIT 1
        )
        WHERE u.bot_id=? ORDER BY COALESCE(m.received_at, u.updated_at) DESC, u.user_id
    """, bot_id)


@api.get("/bots/{bot_id}/messages")
async def messages(bot_id: str, userId: str | None = None, limit: int = Query(100, ge=1, le=500),
                   before: int | None = Query(None, ge=1)):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT id, user_id, message_id, text, received_at, direction, media_type, sender, media_json FROM messages
        WHERE bot_id=? AND (? IS NULL OR user_id=?)
          AND (? IS NULL OR CAST(message_id AS INTEGER) < ?)
        ORDER BY received_at DESC, CAST(message_id AS INTEGER) DESC LIMIT ?
    """, bot_id, userId, userId, before, before, limit)


@api.get("/bots/{bot_id}/updates")
async def updates(bot_id: str, limit: int = Query(50, ge=1, le=200)):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT id, kind, received_at, payload_json FROM updates WHERE bot_id=? ORDER BY id DESC LIMIT ?
    """, bot_id, limit)


@api.get("/bots/{bot_id}/gaps")
async def gaps(bot_id: str):
    get_bot(bot_id)
    return app.state.store.all("""
        SELECT id, scope, from_pts, to_pts, started_at, reason, recovered
        FROM gaps WHERE bot_id=? ORDER BY id DESC
    """, bot_id)


MAX_MEDIA_BYTES = 50 * 1024 * 1024


def sniff(data, fallback):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return fallback or "application/octet-stream"


@api.get("/bots/{bot_id}/media/{message_id}")
async def media_file(bot_id: str, message_id: int, thumb: bool = False):
    """Fetch one message's file from Telegram on demand; nothing is stored."""
    get_bot(bot_id)
    client = app.state.listeners.clients.get(bot_id)
    if not client or not client.is_connected():
        raise HTTPException(409, "Faylni ko‘rish uchun botni ishga tushiring")
    try:
        result = await client(functions.messages.GetMessagesRequest([tl.InputMessageID(message_id)]))
    except FloodWaitError as exc:
        raise HTTPException(429, f"{exc.seconds} soniyadan keyin qayta urinib ko‘ring") from None
    except (RPCError, OSError) as exc:
        raise HTTPException(502, f"Telegram faylni bermadi ({type(exc).__name__})") from None
    message = next((m for m in result.messages if isinstance(m, tl.Message) and m.media), None)
    if message is None:
        raise HTTPException(404, "Fayl topilmadi yoki o‘chirilgan")
    document = getattr(message.media, "document", None)
    if not thumb and document is not None and document.size > MAX_MEDIA_BYTES:
        raise HTTPException(413, f"Fayl juda katta ({document.size // (1024 * 1024)} MB) — uni Telegram’da oching")
    try:
        data = await client.download_media(message, file=bytes, thumb=-1 if thumb else None)
    except (RPCError, OSError) as exc:
        raise HTTPException(502, f"Telegram faylni bermadi ({type(exc).__name__})") from None
    if not data:
        raise HTTPException(404, "Bu xabar uchun fayl yo‘q")
    mime = None if thumb else getattr(document, "mime_type", None)
    return Response(content=data, media_type=sniff(data, mime),
                    headers={"Cache-Control": "private, max-age=86400"})


SEND_WAIT = 12


@api.post("/bots/{bot_id}/send")
async def send(bot_id: str, data: Outgoing):
    """Queue the reply; the outbox worker sends it within Telegram's rate limit and awaits FloodWaits."""
    get_bot(bot_id)
    if not data.text.strip():
        raise HTTPException(400, "Xabarni kiriting")
    store = app.state.store
    if store.one("SELECT 1 FROM users WHERE bot_id=? AND user_id=?", bot_id, data.userId) is None:
        raise HTTPException(404, "Foydalanuvchi ushbu bot bazasida topilmadi")
    client = app.state.listeners.clients.get(bot_id)
    if not client or not client.is_connected():
        raise HTTPException(409, "Bot Telegram’ga ulanmagan")
    with store.db:
        outbox_id = store.db.execute("INSERT INTO outbox (bot_id, user_id, text) VALUES (?, ?, ?)",
                                     (bot_id, data.userId, data.text)).lastrowid
    future = outbox.waiter(outbox_id)
    app.state.listeners.wake(bot_id)
    try:
        message_id = await asyncio.wait_for(asyncio.shield(future), SEND_WAIT)
    except asyncio.TimeoutError:
        return {"ok": True, "queued": True, "outboxId": outbox_id}
    except RuntimeError as exc:
        raise HTTPException(502, f"Telegram xabarni yubormadi ({exc})") from None
    return {"ok": True, "messageId": str(message_id)}


api.include_router(views.router)
api.include_router(broadcasts.router)
app.include_router(api)

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "3001")))
