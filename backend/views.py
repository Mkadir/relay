"""Read and small-write views for the admin panel: across bots, not one bot at a time."""
import statistics
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

import message_sync
from media import FILE_TYPES_SQL

router = APIRouter()

LAST_MESSAGE = """
    SELECT r.id FROM messages AS r
    WHERE r.bot_id = u.bot_id AND r.user_id = u.user_id
    ORDER BY CAST(r.message_id AS BIGINT) DESC LIMIT 1
"""
# A conversation needs an answer when the user wrote last, it is not marked resolved since,
# and it is recent: a question left for weeks is history, not work.
UNANSWERED_DAYS = 7
OPEN = f"""
    (CASE WHEN cs.resolved_message_id IS NOT NULL
          THEN CAST(m.message_id AS BIGINT) > CAST(cs.resolved_message_id AS BIGINT)
          ELSE cs.resolved_at IS NULL OR datetime(cs.resolved_at) < datetime(m.received_at)
     END)
    AND datetime(m.received_at) >= datetime('now', '-{UNANSWERED_DAYS} days')
"""


def db(request):
    return request.app.state.store


def time_range(hours):
    # Use the same half-open window for every query, including the current
    # second. Telegram timestamps and SQLite datetime() have second precision.
    end = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=1)
    return end - timedelta(hours=hours), end


def db_bounds(store, start, end):
    if store.is_postgres:
        return start, end
    return start.strftime("%Y-%m-%d %H:%M:%S"), end.strftime("%Y-%m-%d %H:%M:%S")


def latency(store, bounds, bot=None):
    """Seconds from Telegram's send time to the moment Relay stored the message."""
    if store.is_postgres:
        row = store.one("""
            SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds) AS median,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds) AS p95
            FROM (
                SELECT EXTRACT(EPOCH FROM (collected_at - received_at))::double precision AS seconds
                FROM messages
                WHERE collected_at IS NOT NULL AND received_at >= ? AND received_at < ?
                  AND (? IS NULL OR bot_id = ?)
            ) AS samples
            WHERE seconds BETWEEN 0 AND 86400
        """, *bounds, bot, bot)
        if row["median"] is None:
            return None, None
        return round(row["median"], 1), round(row["p95"], 1)
    rows = store.all("""
        SELECT (julianday(collected_at) - julianday(received_at)) * 86400 AS s FROM messages
        WHERE collected_at IS NOT NULL AND datetime(received_at) >= ? AND datetime(received_at) < ?
          AND (? IS NULL OR bot_id = ?)
    """, *bounds, bot, bot)
    values = sorted(r["s"] for r in rows if r["s"] is not None and 0 <= r["s"] <= 86400)
    if not values:
        return None, None
    p95 = values[min(len(values) - 1, int(round(0.95 * (len(values) - 1))))]
    return round(statistics.median(values), 1), round(p95, 1)


def unanswered_count(store, bot=None):
    return store.one(f"""
        SELECT COUNT(*) AS n FROM users AS u
        JOIN messages AS m ON m.id = ({LAST_MESSAGE})
        LEFT JOIN conversation_state AS cs ON cs.bot_id = u.bot_id AND cs.user_id = u.user_id
        WHERE m.direction = 'in' AND {OPEN} AND (? IS NULL OR u.bot_id = ?)
    """, bot, bot)["n"]


@router.get("/overview")
def overview(request: Request, hours: int = Query(24, ge=1, le=168), bot: str | None = None):
    store = db(request)
    start, end = time_range(hours)
    bounds = db_bounds(store, start, end)
    bots = store.all("""
        SELECT b.id, b.name, b.status, b.last_error, b.telegram_id,
               (SELECT COUNT(*) FROM users AS u WHERE u.bot_id = b.id) AS users,
               0 AS messages,
               c.pts, c.updated_at AS cursor_updated_at,
               (SELECT COUNT(*) FROM gaps AS g WHERE g.bot_id = b.id) AS gaps
        FROM bots AS b LEFT JOIN cursors AS c ON c.bot_id = b.id AND c.scope = 'common'
        WHERE (? IS NULL OR b.id = ?)
        ORDER BY b.created_at
    """, bot, bot)
    people = store.one("""
        WITH active AS (
            SELECT DISTINCT user_id FROM messages
            WHERE direction = 'in' AND datetime(received_at) >= ? AND datetime(received_at) < ?
              AND (? IS NULL OR bot_id = ?)
        )
        SELECT COUNT(*) AS active_users, COUNT(*) FILTER (WHERE NOT EXISTS (
            SELECT 1 FROM messages m WHERE m.user_id = active.user_id AND m.direction = 'in'
              AND datetime(m.received_at) < ? AND (? IS NULL OR m.bot_id = ?)
        )) AS new_users FROM active
    """, *bounds, bot, bot, bounds[0], bot, bot)
    gaps = store.one("""
        SELECT COUNT(*) AS n FROM gaps WHERE datetime(started_at) >= ? AND datetime(started_at) < ?
          AND (? IS NULL OR bot_id = ?)
    """, *bounds, bot, bot)["n"]

    slots = {1: 12, 168: 7}.get(hours, hours)
    seconds = hours * 3600 // slots
    activity = [{"hour": (start + timedelta(seconds=i * seconds)).isoformat(), "inn": 0, "out": 0, "unknown": 0}
                for i in range(slots)]
    # Bucket from the window start, not the preceding UTC hour. Derive both
    # the chart and per-bot totals from this query even as new rows arrive.
    bucket = ("floor((EXTRACT(EPOCH FROM received_at) - ?) / ?)::integer" if store.is_postgres
              else "CAST((CAST(strftime('%s', received_at) AS INTEGER) - ?) / ? AS INTEGER)")
    samples = store.all(f"""
        SELECT bot_id, {bucket} AS slot, COUNT(*) AS n,
               COUNT(*) FILTER (WHERE direction = 'in') AS inn,
               COUNT(*) FILTER (WHERE direction = 'out') AS "out"
        FROM messages WHERE datetime(received_at) >= ? AND datetime(received_at) < ?
          AND (? IS NULL OR bot_id = ?)
        GROUP BY bot_id, slot
    """, int(start.timestamp()), seconds, *bounds, bot, bot)
    bot_by_id = {b["id"]: b for b in bots}
    for sample in samples:
        if sample["bot_id"] not in bot_by_id:
            continue
        bot_by_id[sample["bot_id"]]["messages"] += sample["n"]
        slot = activity[sample["slot"]]
        slot["inn"] += sample["inn"]
        slot["out"] += sample["out"]
        # Legacy SQLite archives can lack the direction field.
        slot["unknown"] += sample["n"] - sample["inn"] - sample["out"]
    if store.is_postgres:
        median, p95 = None, None
        by_bot = store.all("""
            WITH samples AS (
                SELECT bot_id, EXTRACT(EPOCH FROM (collected_at - received_at))::double precision AS seconds
                FROM messages
                WHERE collected_at IS NOT NULL AND received_at >= ? AND received_at < ?
                  AND (? IS NULL OR bot_id = ?)
            )
            SELECT bot_id, GROUPING(bot_id) AS total_row,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY seconds) AS median,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY seconds) AS p95
            FROM samples WHERE seconds BETWEEN 0 AND 86400
            GROUP BY GROUPING SETS ((bot_id), ())
        """, *bounds, bot, bot)
        for row in by_bot:
            if row["total_row"]:
                if row["median"] is not None:
                    median, p95 = round(row["median"], 1), round(row["p95"], 1)
                continue
            metric = (round(row["median"], 1), round(row["p95"], 1)) if row["median"] is not None else (None, None)
            if row["bot_id"] in bot_by_id:
                bot_by_id[row["bot_id"]]["latency_median"] = metric[0]
                bot_by_id[row["bot_id"]]["latency_p95"] = metric[1]
        for b in bots:
            b.setdefault("latency_median", None)
            b.setdefault("latency_p95", None)
    else:
        median, p95 = latency(store, bounds, bot)
        for b in bots:
            b["latency_median"], b["latency_p95"] = latency(store, bounds, b["id"])
    return {
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "totals": {
            "messages": sum(b["messages"] for b in bots),
            "active_users": people["active_users"],
            "new_users": people["new_users"],
            "gaps": gaps,
            "bots": len(bots),
            "running": sum(b["status"] == "running" for b in bots),
            "latency_median": median,
            "latency_p95": p95,
            "unanswered": unanswered_count(store, bot),
        },
        "bots": bots,
        "activity": activity,
    }


@router.get("/counts")
def counts(request: Request):
    return {"unanswered": unanswered_count(db(request))}


@router.get("/media")
def media_library(request: Request, bot: str | None = None,
                  kind: Literal["photo", "video", "audio", "document", "sticker", "pending"] | None = None,
                  loaded: bool = False, before: int | None = Query(None, ge=1),
                  limit: int = Query(30, ge=1, le=100)):
    store = db(request)
    conditions = [f"m.media_type IN {FILE_TYPES_SQL}", "(m.chat_id=m.user_id OR m.chat_id IS NULL)"]
    params = []
    if bot is not None:
        conditions.append("m.bot_id=?")
        params.append(bot)
    if loaded:
        conditions.append("m.media_loaded_at IS NOT NULL")
    if before is not None:
        conditions.append("m.id<?")
        params.append(before)
    if kind == "pending":
        conditions.append("m.media_json IS NULL")
    elif kind == "photo":
        conditions.append("m.media_type='MessageMediaPhoto'")
    elif kind:
        # Older archives can have just the Telegram class and no JSON yet.
        typ = ("CASE WHEN m.media_json IS JSON OBJECT THEN m.media_json::json->>'type' END" if store.is_postgres
               else "CASE WHEN json_valid(m.media_json) THEN json_extract(m.media_json, '$.type') END")
        groups = {"audio": "('audio','voice')", "video": "('video','video_note','animation')",
                  "document": "('document')", "sticker": "('sticker')"}
        conditions.append(f"{typ} IN {groups[kind]}")
    rows = store.all(f"""
        SELECT m.id, m.bot_id, b.name AS bot_name, m.user_id, u.first_name, u.last_name, u.username,
               m.message_id, m.direction, m.text, m.media_type, m.media_json, m.received_at, m.media_loaded_at
        FROM messages m JOIN bots b ON b.id=m.bot_id
        LEFT JOIN users u ON u.bot_id=m.bot_id AND u.user_id=m.user_id
        WHERE {' AND '.join(conditions)}
        ORDER BY m.id DESC LIMIT ?
    """, *params, limit+1)
    return {"items": rows[:limit], "next_before": rows[limit-1]["id"] if len(rows) > limit else None}


@router.get("/conversations")
def conversations(request: Request, bot: str | None = None,
                  filter: str = Query("all", pattern="^(all|unanswered|media)$"),
                  q: str | None = Query(None, max_length=100),
                  limit: int = Query(200, ge=1, le=500), offset: int = Query(0, ge=0),
                  paged: bool = False):
    needle = f"%{q.strip().lower()}%" if q and q.strip() else None
    selected = {"all": "TRUE", "unanswered": "is_open = 1", "media": "has_media"}[filter]
    # Count the full matching set in the same snapshot as the page. Only
    # fetch the large preview/media fields for messages on this page.
    rows = db(request).all(f"""
        WITH matches AS (
            SELECT m.id, datetime(m.received_at) AS latest, cs.resolved_at, m.media_type IS NOT NULL AS has_media,
                   CASE WHEN m.direction = 'in' AND {OPEN} THEN 1 ELSE 0 END AS is_open
            FROM users AS u
            JOIN bots AS b ON b.id = u.bot_id
            JOIN messages AS m ON m.id = ({LAST_MESSAGE})
            LEFT JOIN conversation_state AS cs ON cs.bot_id = u.bot_id AND cs.user_id = u.user_id
            WHERE (? IS NULL OR u.bot_id = ?)
              AND (? IS NULL OR lower(COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '') || ' '
                                      || COALESCE(u.username, '') || ' ' || u.user_id) LIKE ?)
        ), totals AS (
            SELECT COUNT(*) FILTER (WHERE {selected}) AS total, COUNT(*) FILTER (WHERE is_open = 1) AS unanswered
            FROM matches
        ), page AS (
            SELECT * FROM matches WHERE {selected} ORDER BY latest DESC, id DESC LIMIT ? OFFSET ?
        )
        SELECT totals.total, totals.unanswered,
               m.bot_id, b.name AS bot_name, m.user_id, u.username, u.first_name, u.last_name,
               COALESCE(NULLIF(substr(m.text, 1, 120), ''), m.media_type) AS preview,
               m.message_id AS last_message_id,
               m.received_at AS last_message_at, m.direction AS last_direction, m.sender AS last_sender,
               m.media_json AS last_media_json, page.resolved_at, page.is_open AS open
        FROM totals LEFT JOIN page ON TRUE
        LEFT JOIN messages m ON m.id = page.id
        LEFT JOIN bots b ON b.id = m.bot_id
        LEFT JOIN users u ON u.bot_id = m.bot_id AND u.user_id = m.user_id
        ORDER BY page.latest DESC, page.id DESC
    """, bot, bot, needle, needle, limit, offset)
    total, unanswered = rows[0]["total"], rows[0]["unanswered"]
    if rows[0]["bot_id"] is None:  # LEFT JOIN keeps totals for an empty page.
        rows = []
    for row in rows:
        del row["total"], row["unanswered"]
        row["open"] = bool(row["open"])
    return {"items": rows, "total": total, "unanswered": unanswered} if paged else rows


class Resolve(BaseModel):
    resolved: bool
    message_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,17}$")


@router.post("/conversations/{bot_id}/{user_id}/resolve")
def resolve(request: Request, bot_id: str, user_id: str, data: Resolve):
    store = db(request)
    if not data.resolved:
        store.write("DELETE FROM conversation_state WHERE bot_id = ? AND user_id = ?", bot_id, user_id)
        return {"ok": True}
    if not data.message_id:
        raise HTTPException(422, "Ko‘rilgan xabar ID’sini kiriting")
    if not store.one("""SELECT 1 FROM messages WHERE bot_id = ? AND user_id = ?
                        AND message_id = ? AND direction = 'in'""", bot_id, user_id, data.message_id):
        raise HTTPException(404, "Ushbu suhbatda kiruvchi xabar topilmadi")
    store.write("""
        INSERT INTO conversation_state (bot_id, user_id, resolved_at, resolved_message_id)
        VALUES (?, ?, CURRENT_TIMESTAMP, ?)
        ON CONFLICT(bot_id, user_id) DO UPDATE SET
            resolved_at = excluded.resolved_at, resolved_message_id = excluded.resolved_message_id
        WHERE conversation_state.resolved_message_id IS NULL OR
              CAST(conversation_state.resolved_message_id AS BIGINT) < CAST(excluded.resolved_message_id AS BIGINT)
    """, bot_id, user_id, data.message_id)
    return {"ok": True}


@router.get("/users")
def users(request: Request, bot: str | None = None, q: str | None = Query(None, max_length=100),
          tag: str | None = Query(None, max_length=32), blocked: bool | None = None,
          limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    store = db(request)
    where, params = ["1 = 1"], []
    if bot:
        where.append("u.bot_id = ?")
        params.append(bot)
    if tag:
        where.append("u.user_id IN (SELECT user_id FROM tags WHERE tag = ?)")
        params.append(tag)
    if q and q.strip():
        where.append("""lower(COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '') || ' '
                        || COALESCE(u.username, '') || ' ' || u.user_id) LIKE ?""")
        params.append(f"%{q.strip().lower()}%")
    people = f"""
        SELECT u.user_id, MAX(u.username) AS username, MAX(u.first_name) AS first_name,
               MAX(u.last_name) AS last_name,
               MIN(CASE WHEN u.blocked_at IS NOT NULL THEN 1 ELSE 0 END) AS blocked
        FROM users AS u WHERE {' AND '.join(where)} GROUP BY u.user_id
        {'HAVING MIN(CASE WHEN u.blocked_at IS NOT NULL THEN 1 ELSE 0 END) = ?' if blocked is not None else ''}
    """
    if blocked is not None:
        params.append(int(blocked))
    total = store.one(f"SELECT COUNT(*) AS n FROM ({people}) AS people", *params)["n"]
    rows = store.all(f"""
        SELECT p.*,
               (SELECT COUNT(*) FROM messages AS m WHERE m.user_id = p.user_id AND (? IS NULL OR m.bot_id = ?)) AS messages,
               (SELECT MIN(datetime(m.received_at)) FROM messages AS m
                WHERE m.user_id = p.user_id AND (? IS NULL OR m.bot_id = ?)) AS first_seen,
               (SELECT MAX(datetime(m.received_at)) FROM messages AS m
                WHERE m.user_id = p.user_id AND (? IS NULL OR m.bot_id = ?)) AS last_seen
        FROM ({people}) AS p ORDER BY last_seen DESC NULLS LAST, p.user_id LIMIT ? OFFSET ?
    """, bot, bot, bot, bot, bot, bot, *params, limit, offset)
    ids = [r["user_id"] for r in rows]
    marks = ",".join("?" * len(ids)) or "NULL"
    bots, tags = {}, {}
    for r in store.all(f"""
        SELECT u.user_id, u.bot_id, b.name AS bot_name, u.blocked_at IS NOT NULL AS blocked
        FROM users AS u JOIN bots AS b ON b.id = u.bot_id WHERE u.user_id IN ({marks}) ORDER BY b.name
    """, *ids):
        bots.setdefault(r["user_id"], []).append({"bot_id": r["bot_id"], "bot_name": r["bot_name"], "blocked": bool(r["blocked"])})
    for r in store.all(f"SELECT user_id, tag FROM tags WHERE user_id IN ({marks}) ORDER BY tag", *ids):
        tags.setdefault(r["user_id"], []).append(r["tag"])
    for r in rows:
        r["blocked"] = bool(r["blocked"])
        r["bots"] = bots.get(r["user_id"], [])
        r["tags"] = tags.get(r["user_id"], [])
    return {"total": total, "users": rows}


@router.get("/users/{user_id}")
def user_profile(request: Request, user_id: str):
    store = db(request)
    person = store.one("""
        SELECT user_id, username, first_name, last_name FROM users
        WHERE user_id = ? ORDER BY updated_at DESC LIMIT 1
    """, user_id)
    if not person:
        raise HTTPException(404, "Foydalanuvchi topilmadi")
    stats = store.one("""
        SELECT COUNT(*) AS messages, MIN(datetime(received_at)) AS first_seen,
               MAX(datetime(received_at)) AS last_seen
        FROM messages WHERE user_id = ?
    """, user_id)
    bots = store.all("""
        SELECT u.bot_id, b.name AS bot_name, u.blocked_at IS NOT NULL AS blocked,
               (SELECT COUNT(*) FROM messages AS m WHERE m.bot_id = u.bot_id AND m.user_id = u.user_id) AS messages
        FROM users AS u JOIN bots AS b ON b.id = u.bot_id WHERE u.user_id = ? ORDER BY messages DESC
    """, user_id)
    for b in bots:
        b["blocked"] = bool(b["blocked"])
    note = store.one("SELECT text FROM notes WHERE user_id = ?", user_id)
    tags = [r["tag"] for r in store.all("SELECT tag FROM tags WHERE user_id = ? ORDER BY tag", user_id)]
    # Median time to the first reply that came within a day; slower answers are not "reply time".
    waits = [r["s"] for r in store.all("""
        SELECT (julianday(o.received_at) - julianday(i.received_at)) * 86400 AS s
        FROM messages AS i JOIN messages AS o ON o.id = (
            SELECT x.id FROM messages AS x WHERE x.bot_id = i.bot_id AND x.user_id = i.user_id AND x.direction = 'out'
              AND datetime(x.received_at) >= datetime(i.received_at)
            ORDER BY datetime(x.received_at), x.id LIMIT 1)
        WHERE i.user_id = ? AND i.direction = 'in'
    """, user_id) if r["s"] is not None and 0 <= r["s"] <= 86400]
    replies = statistics.median(waits) if waits else None
    return {**dict(person), **dict(stats), "bots": bots, "tags": tags, "note": note["text"] if note else "",
            "reply_seconds": round(replies) if replies is not None else None}


class Tags(BaseModel):
    tags: list[str] = Field(max_length=20)


@router.put("/users/{user_id}/tags")
def set_tags(request: Request, user_id: str, data: Tags):
    clean = []
    for tag in data.tags:
        tag = " ".join(tag.split())[:32]
        if tag and tag not in clean:
            clean.append(tag)
    store = db(request)
    with store.session() as conn, conn:
        conn.execute("DELETE FROM tags WHERE user_id = ?", (user_id,))
        conn.executemany("INSERT INTO tags (user_id, tag) VALUES (?, ?)", [(user_id, t) for t in clean])
    return {"tags": sorted(clean)}


@router.get("/tags")
def all_tags(request: Request):
    return db(request).all("SELECT tag, COUNT(*) AS users FROM tags GROUP BY tag ORDER BY tag")


class Note(BaseModel):
    text: str = Field(max_length=2000)


@router.put("/users/{user_id}/note")
def set_note(request: Request, user_id: str, data: Note):
    store = db(request)
    if data.text.strip():
        store.write("""
            INSERT INTO notes (user_id, text) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET text = excluded.text, updated_at = CURRENT_TIMESTAMP
        """, user_id, data.text.strip())
    else:
        store.write("DELETE FROM notes WHERE user_id = ?", user_id)
    return {"ok": True}


EVENT_SOURCES = (
    """
    SELECT 'message' AS source, m.id, m.bot_id, b.name AS bot_name,
           CASE WHEN m.direction = 'in' THEN 'message'
                WHEN m.sender = 'admin' THEN 'admin_reply' ELSE 'bot_reply' END AS kind,
           datetime(m.received_at) AS at, m.user_id,
           TRIM(COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '')) AS user_name,
           u.username, COALESCE(NULLIF(m.text, ''), m.media_type) AS text,
           NULL AS payload_json, m.message_id, m.media_type, m.media_json, m.direction,
           CASE WHEN m.collected_at IS NOT NULL
                THEN round((julianday(m.collected_at) - julianday(m.received_at)) * 86400, 1) END AS latency
    FROM messages AS m JOIN bots AS b ON b.id = m.bot_id
    LEFT JOIN users AS u ON u.bot_id = m.bot_id AND u.user_id = m.user_id
    """,
    """
    SELECT 'update' AS source, x.id, x.bot_id, b.name AS bot_name, x.kind, datetime(x.received_at) AS at,
           NULL AS user_id, NULL AS user_name, NULL AS username, NULL AS text,
           x.payload_json, NULL AS message_id, NULL AS media_type, NULL AS media_json,
           NULL AS direction, CAST(NULL AS NUMERIC) AS latency
    FROM updates AS x JOIN bots AS b ON b.id = x.bot_id
    -- Push-era copies of messages: the messages table already has them.
    WHERE x.kind NOT IN ('UpdateNewMessage', 'UpdateShortMessage')
    """,
    """
    SELECT 'gap' AS source, g.id, g.bot_id, b.name AS bot_name, 'gap' AS kind, datetime(g.started_at) AS at,
           NULL AS user_id, NULL AS user_name, NULL AS username,
           'pts ' || g.from_pts || '–' || g.to_pts || ' · ' || g.reason AS text, NULL AS payload_json,
           NULL AS message_id, NULL AS media_type, NULL AS media_json, NULL AS direction, CAST(NULL AS NUMERIC) AS latency
    FROM gaps AS g JOIN bots AS b ON b.id = g.bot_id
    """,
)


@router.get("/events")
def events(request: Request, bot: str | None = None, kind: str | None = Query(None, max_length=64),
           dir: str | None = Query(None, pattern="^(in|out)$"), q: str | None = Query(None, max_length=100),
           before_source: str | None = Query(None, pattern="^(message|update|gap)$"),
           before_id: int | None = Query(None, ge=1), before: str | None = Query(None, max_length=40),
           limit: int = Query(100, ge=1, le=500)):
    filters, params = [], []
    for column, value in (("bot_id", bot), ("kind", kind), ("direction", dir)):
        if value is not None:
            filters.append(f"{column} = ?")
            params.append(value)
    if before:
        if before_id is not None and before_source:
            filters.append("(at, id, source) < (?, ?, ?)")
            params.extend((before, before_id, before_source))
        else:
            filters.append("at < ?")
            params.append(before)
    if q and q.strip():
        filters.append("""lower(COALESCE(text, '') || ' ' || COALESCE(user_name, '') || ' '
                          || COALESCE(username, '') || ' ' || COALESCE(user_id, '')) LIKE ?""")
        params.append(f"%{q.strip().lower()}%")

    # At most limit events from each source can make the final page. Filter
    # each branch first so a sparse search can still reach older matches.
    where = " AND ".join(filters) or "TRUE"
    sources = EVENT_SOURCES[:1] if dir else EVENT_SOURCES
    branches = " UNION ALL ".join(f"""
        SELECT * FROM (
            SELECT * FROM ({source}) AS events WHERE {where} ORDER BY at DESC, id DESC LIMIT ?
        ) AS recent
    """ for source in sources)
    return db(request).all(f"{branches} ORDER BY at DESC, id DESC, source DESC LIMIT ?",
                           *((params + [limit]) * len(sources)), limit)


@router.get("/bots/{bot_id}/health")
def health(request: Request, bot_id: str):
    store = db(request)
    row = store.one("""
        SELECT b.status, b.last_error, c.pts, c.updated_at AS cursor_updated_at,
               (SELECT COUNT(*) FROM gaps AS g WHERE g.bot_id = b.id) AS gaps,
               (SELECT COUNT(*) FROM users AS u WHERE u.bot_id = b.id) AS users,
               (SELECT COUNT(*) FROM bot_events AS e WHERE e.bot_id = b.id AND e.kind = 'flood_wait'
                  AND datetime(e.at) >= datetime('now', '-24 hours')) AS flood_waits,
               (SELECT MAX(e.at) FROM bot_events AS e WHERE e.bot_id = b.id AND e.kind = 'flood_wait') AS last_flood_wait
        FROM bots AS b LEFT JOIN cursors AS c ON c.bot_id = b.id AND c.scope = 'common'
        WHERE b.id = ?
    """, bot_id)
    if not row:
        raise HTTPException(404, "Bot topilmadi")
    median, p95 = latency(store, db_bounds(store, *time_range(24)), bot_id)
    queued = store.one("SELECT COUNT(*) AS n FROM outbox WHERE bot_id = ? AND status = 'queued'", bot_id)["n"]
    return {**dict(row), "interval": message_sync.CURRENT_DELAY.get(bot_id), "latency_median": median,
            "latency_p95": p95, "outbox_queued": queued}


@router.get("/bots/{bot_id}/log")
def bot_log(request: Request, bot_id: str, limit: int = Query(30, ge=1, le=200)):
    return db(request).all("""
        SELECT id, kind, detail, at FROM bot_events WHERE bot_id = ? ORDER BY id DESC LIMIT ?
    """, bot_id, limit)
