"""A shared, manually refreshed snapshot of the Relay archive."""
import json
from datetime import datetime, timezone
from threading import Lock

from fastapi import APIRouter, HTTPException, Request

from media import FILE_TYPES_SQL

router = APIRouter()
refresh_lock = Lock()


def snapshot_key(store):
    return "archive_statistics_postgres" if store.is_postgres else "archive_statistics_sqlite"


def storage_sizes(conn, postgres, known_counts):
    if postgres:
        rows = [dict(row) for row in conn.execute("""
            SELECT c.relname AS name, pg_table_size(c.oid) AS data_bytes,
                   pg_indexes_size(c.oid) AS index_bytes, pg_total_relation_size(c.oid) AS total_bytes
            FROM pg_class c JOIN pg_namespace s ON s.oid=c.relnamespace
            WHERE s.nspname=current_schema() AND c.relkind IN ('r','p')
            ORDER BY total_bytes DESC, name
        """)]
        database = conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        schema = conn.execute("SELECT current_schema()").fetchone()[0]
    else:
        schema = "main"
        database = conn.execute("PRAGMA page_size").fetchone()[0] * conn.execute("PRAGMA page_count").fetchone()[0]
        if conn.execute("SELECT 1 FROM pragma_module_list WHERE name='dbstat'").fetchone():
            rows = [dict(row) for row in conn.execute("""
                WITH pages AS (SELECT name, SUM(pgsize) AS bytes FROM dbstat GROUP BY name)
                SELECT s.tbl_name AS name,
                       SUM(CASE WHEN s.type='table' THEN p.bytes ELSE 0 END) AS data_bytes,
                       SUM(CASE WHEN s.type='index' THEN p.bytes ELSE 0 END) AS index_bytes,
                       SUM(p.bytes) AS total_bytes
                FROM sqlite_schema s JOIN pages p USING (name)
                WHERE s.type IN ('table','index') AND s.tbl_name NOT GLOB 'sqlite_*'
                GROUP BY s.tbl_name ORDER BY total_bytes DESC, name
            """)]
        else:
            rows = [dict(row) for row in conn.execute("""
                SELECT name, NULL AS data_bytes, NULL AS index_bytes, NULL AS total_bytes
                FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name
            """)]
    for row in rows:
        name = row["name"]
        if name in known_counts:
            row["rows"] = known_counts[name]
        elif postgres:
            row["rows"] = conn.table_row_count(name)
        else:
            identifier = '"' + name.replace('"', '""') + '"'
            row["rows"] = conn.execute(f"SELECT COUNT(*) FROM {identifier}").fetchone()[0]
    total = sum(row["total_bytes"] for row in rows) if all(row["total_bytes"] is not None for row in rows) else None
    return {"schema": schema, "tables": rows, "tables_bytes": total, "database_bytes": database}


def calculate(store):
    # Pin a single reporting connection. A WAL reader or a PostgreSQL snapshot
    # can count the archive while the live workers continue to commit.
    with store.session() as conn, conn:
        if store.is_postgres:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        else:
            conn.execute("BEGIN")
        measured_at = datetime.now(timezone.utc).isoformat()
        messages = {r["bot_id"]: dict(r) for r in conn.execute(f"""
            SELECT bot_id, COUNT(*) AS messages,
                   COUNT(*) FILTER (WHERE direction='in') AS incoming,
                   COUNT(*) FILTER (WHERE direction='out') AS outgoing,
                   COUNT(*) FILTER (WHERE media_type IN {FILE_TYPES_SQL}) AS files,
                   COUNT(*) FILTER (WHERE media_type IN {FILE_TYPES_SQL} AND media_json IS NULL) AS pending_details,
                   COUNT(*) FILTER (WHERE media_type IN {FILE_TYPES_SQL} AND media_loaded_at IS NOT NULL) AS loaded_files
            FROM messages GROUP BY bot_id
        """)}
        users = {r["bot_id"]: r["n"] for r in conn.execute("SELECT bot_id, COUNT(*) AS n FROM users GROUP BY bot_id")}
        metrics = ("messages", "incoming", "outgoing", "files", "pending_details", "loaded_files")
        bots = []
        for row in conn.execute("SELECT id, name, status FROM bots ORDER BY name, id"):
            counts = messages.get(row["id"], {})
            bots.append({**dict(row), "users": users.get(row["id"], 0),
                         **{key: counts.get(key, 0) for key in metrics}})
        totals = {key: sum(r[key] for r in messages.values()) for key in metrics}
        totals.update(bots=len(bots), running=sum(b["status"] == "running" for b in bots),
                      users=conn.execute("SELECT COUNT(DISTINCT user_id) FROM users").fetchone()[0],
                      contacts=sum(users.values()), updates=conn.execute("SELECT COUNT(*) FROM updates").fetchone()[0],
                      gaps=conn.execute("SELECT COUNT(*) FROM gaps WHERE recovered=0").fetchone()[0])
        known_counts = {"users": totals["contacts"], "messages": totals["messages"],
                        "bots": len(bots), "updates": totals["updates"]}
        return {"measured_at": measured_at, "engine": "PostgreSQL" if store.is_postgres else "SQLite",
                "totals": totals, "bots": bots, **storage_sizes(conn, store.is_postgres, known_counts)}


@router.get("/statistics")
def saved_statistics(request: Request):
    store = request.app.state.store
    row = store.one("SELECT value FROM settings WHERE key=?", snapshot_key(store))
    return {"snapshot": json.loads(row["value"]) if row else None}


@router.post("/statistics/refresh")
def refresh_statistics(request: Request):
    store = request.app.state.store
    if not refresh_lock.acquire(blocking=False):
        raise HTTPException(409, "Statistika hozir hisoblanmoqda")
    try:
        snapshot = calculate(store)
        # A failed refresh leaves the previous complete report available.
        # Compare measurement times if two Relay processes share the database.
        with store.session() as conn, conn:
            conn.execute("""
                INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                WHERE settings.updated_at <= excluded.updated_at
            """, (snapshot_key(store), json.dumps(snapshot, ensure_ascii=False), snapshot["measured_at"]))
            value = conn.execute("SELECT value FROM settings WHERE key=?", (snapshot_key(store),)).fetchone()[0]
        return {"snapshot": json.loads(value)}
    finally:
        refresh_lock.release()
