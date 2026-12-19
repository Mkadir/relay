"""Ommaviy yuborish: an audience of one bot's users becomes rows in the outbox.

Users who have blocked the bot are always left out. The outbox worker sends at
the rate Telegram allows and awaits FloodWaits, so a campaign never fails just
because it is large.
"""
import asyncio
import hashlib
import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter()


class Audience(BaseModel):
    kind: Literal["all", "tag", "active", "users"]
    tag: str | None = Field(None, max_length=32)
    days: int | None = Field(None, ge=1, le=365)
    user_ids: list[str] | None = Field(None, max_length=10000)


class Preview(BaseModel):
    bot: str
    audience: Audience


class NewBroadcast(Preview):
    text: str = Field(min_length=1, max_length=4096)
    request_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{16,96}$")
    audience_version: str = Field(pattern=r"^[a-f0-9]{64}$")


def audience_where(bot_id, audience):
    where, params = ["u.bot_id = ?", "u.blocked_at IS NULL"], [bot_id]
    if audience.kind == "tag":
        where.append("u.user_id IN (SELECT user_id FROM tags WHERE tag = ?)")
        params.append(audience.tag or "")
    elif audience.kind == "active":
        where.append("""EXISTS (SELECT 1 FROM messages AS m WHERE m.bot_id = u.bot_id AND m.user_id = u.user_id
                        AND m.direction = 'in' AND datetime(m.received_at) >= datetime('now', ?))""")
        params.append(f"-{audience.days or 30} days")
    elif audience.kind == "users":
        ids = [i for i in (audience.user_ids or []) if i.isdigit()]
        where.append(f"u.user_id IN ({','.join('?' * len(ids)) or 'NULL'})")
        params.extend(ids)
    return " AND ".join(where), params


def need_bot(store, bot_id):
    if not store.one("SELECT 1 FROM bots WHERE id=?", bot_id):
        raise HTTPException(404, "Bot topilmadi")


def audience_version(data, ids):
    # Hash identities, not just the size. The same count can cover different people.
    payload = [data.bot, data.audience.model_dump(), sorted(ids)]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@router.post("/broadcasts/preview")
def preview(request: Request, data: Preview):
    store = request.app.state.store
    need_bot(store, data.bot)
    where, params = audience_where(data.bot, data.audience)
    rows = store.all(f"SELECT u.user_id FROM users AS u WHERE {where}", *params)
    return {"count": len(rows), "audience_version": audience_version(data, (r["user_id"] for r in rows))}


def enqueue_campaign(store, data):
    need_bot(store, data.bot)
    if not data.text.strip():
        raise HTTPException(400, "Xabar matnini kiriting")
    where, params = audience_where(data.bot, data.audience)
    audience = data.audience.model_dump_json()
    with store.session() as conn, conn:
        inserted = conn.execute("""
            INSERT INTO campaigns (bot_id, text, audience_json, request_id, audience_version)
            VALUES (?, ?, ?, ?, ?) ON CONFLICT(request_id) DO NOTHING RETURNING id
        """, (data.bot, data.text, audience, data.request_id, data.audience_version)).fetchone()
        if not inserted:
            existing = conn.execute("SELECT * FROM campaigns WHERE request_id=?", (data.request_id,)).fetchone()
            if (existing["bot_id"], existing["text"], existing["audience_json"], existing["audience_version"]) != (
                    data.bot, data.text, audience, data.audience_version):
                raise HTTPException(409, "Ushbu so‘rov identifikatori boshqa xabar uchun ishlatilgan")
            return {"id": existing["id"], "total": existing["total"]}
        campaign = inserted["id"]
        # Validate the exact set inserted in this transaction. A mismatch rolls
        # back both the campaign and its rows before any worker can see them.
        rows = conn.execute(f"""
            INSERT INTO outbox (bot_id, user_id, text, campaign_id)
            SELECT u.bot_id, u.user_id, ?, ? FROM users AS u WHERE {where} ORDER BY u.user_id
            RETURNING user_id
        """, (data.text, campaign, *params)).fetchall()
        if audience_version(data, (r["user_id"] for r in rows)) != data.audience_version:
            raise HTTPException(409, "Auditoriya o‘zgardi. Qabul qiluvchilarni qayta tekshirib, tasdiqlang.")
        if not rows:
            raise HTTPException(400, "Tanlangan auditoriyada qabul qiluvchi yo‘q")
        total = len(rows)
        conn.execute("UPDATE campaigns SET total=? WHERE id=?", (total, campaign))
    return {"id": campaign, "total": total}


@router.post("/broadcasts", status_code=201)
async def create(request: Request, data: NewBroadcast):
    result = await asyncio.to_thread(enqueue_campaign, request.app.state.store, data)
    request.app.state.listeners.wake(data.bot)
    return result


@router.get("/broadcasts")
def listing(request: Request):
    rows = request.app.state.store.all("""
        SELECT c.id, c.bot_id, b.name AS bot_name, c.text, c.total, c.cancelled, c.created_at, c.audience_json,
               COUNT(o.id) FILTER (WHERE o.status = 'sent') AS sent,
               COUNT(o.id) FILTER (WHERE o.status = 'failed') AS failed,
               COUNT(o.id) FILTER (WHERE o.status = 'queued') AS queued,
               COUNT(o.id) FILTER (WHERE o.status = 'cancelled') AS cancelled_count,
               MAX(o.sent_at) AS last_sent_at
        FROM campaigns AS c JOIN bots AS b ON b.id = c.bot_id
        LEFT JOIN outbox AS o ON o.campaign_id = c.id
        GROUP BY c.id, b.name ORDER BY c.id DESC LIMIT 50
    """)
    for row in rows:
        row["status"] = "cancelled" if row["cancelled"] else ("done" if row["queued"] == 0 else "running")
        row["audience"] = json.loads(row.pop("audience_json"))
    return rows


@router.post("/broadcasts/{campaign_id}/cancel")
def cancel(request: Request, campaign_id: int):
    store = request.app.state.store
    with store.session() as conn, conn:
        if not conn.execute("UPDATE campaigns SET cancelled=1 WHERE id=?", (campaign_id,)).rowcount:
            raise HTTPException(404, "Yuborish topilmadi")
        conn.execute("UPDATE outbox SET status='cancelled' WHERE campaign_id=? AND status='queued'", (campaign_id,))
    return {"ok": True}


@router.get("/broadcasts/{campaign_id}/failures")
def failures(request: Request, campaign_id: int):
    return request.app.state.store.all("""
        SELECT o.user_id, o.error, u.username, u.first_name, u.last_name
        FROM outbox AS o LEFT JOIN users AS u ON u.bot_id = o.bot_id AND u.user_id = o.user_id
        WHERE o.campaign_id = ? AND o.status = 'failed' ORDER BY o.id LIMIT 200
    """, campaign_id)
