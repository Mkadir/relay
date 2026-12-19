"""Copy an existing Relay SQLite database into an empty PostgreSQL database."""
import argparse
import os
import sqlite3
import warnings
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql

from store import Store, is_postgres_dsn, payload_hash

# Older installations predate some features. Never infer that an unreadable
# table, missing core table or unknown source column can safely be ignored.
REQUIRED = {
    "bots": "id name token_enc",
    "users": "bot_id user_id",
    "messages": "id bot_id user_id message_id text received_at",
    "updates": "id bot_id kind payload received_at",
    "campaigns": "id bot_id text audience_json total cancelled",
    "outbox": "id bot_id user_id text status attempts",
    "tags": "user_id tag",
    "notes": "user_id text",
    "conversation_state": "bot_id user_id resolved_at",
    "bot_events": "id bot_id kind at",
    "settings": "key value",
    "history_restore": "bot_id upper_id next_id state added_users added_messages",
    "message_cursor": "bot_id pts qts date",
    "cursors": "bot_id scope pts qts date",
    "gaps": "id bot_id scope reason",
}
TABLES = tuple(REQUIRED)
CORE = {"bots", "users", "messages", "updates"}
BATCH_SIZE = 500
IDENTITY_TABLES = ("gaps", "messages", "updates", "campaigns", "outbox", "bot_events")
TIMESTAMP_COLUMNS = {
    "created_at", "updated_at", "received_at", "started_at", "collected_at", "blocked_at",
    "sent_at", "resolved_at", "at", "media_loaded_at",
}


def normalize_value(column, value):
    if column not in TIMESTAMP_COLUMNS or not isinstance(value, str) or not value:
        return value
    try:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def assert_target_empty(database_url):
    """Refuse populated target tables before Store initialization can migrate them."""
    with psycopg.connect(database_url) as connection:
        existing = connection.execute("""
            SELECT table_schema, table_name
            FROM information_schema.tables
            WHERE table_schema = ANY(current_schemas(false))
              AND table_name = ANY(%s)
        """, (list(TABLES),)).fetchall()
        for schema, table in existing:
            count = connection.execute(
                sql.SQL("SELECT COUNT(*) FROM {}.{}").format(sql.Identifier(schema), sql.Identifier(table))
            ).fetchone()[0]
            if count:
                raise RuntimeError(f"PostgreSQL'dagi {table} jadvali bo'sh emas; migratsiya bekor qilindi.")


def inspect_source(source):
    if source.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise RuntimeError("SQLite bazasining yaxlitlik tekshiruvi muvaffaqiyatsiz")
    present = {row[0] for row in source.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
    if CORE - present:
        raise RuntimeError(f"SQLite majburiy jadvallari topilmadi: {sorted(CORE - present)}")
    if present - set(TABLES):
        raise RuntimeError(f"SQLite noma’lum jadvallari: {sorted(present - set(TABLES))}")
    missing = set(TABLES) - present
    if missing:
        warnings.warn(f"Eski SQLite sxemasida mavjud bo‘lmagan qo‘shimcha jadvallar: {sorted(missing)}")
    columns = {}
    for table in TABLES:
        if table not in present:
            continue
        names = [row["name"] for row in source.execute(f"PRAGMA table_info({table})")]
        absent = set(REQUIRED[table].split()) - set(names)
        if absent:
            raise RuntimeError(f"SQLite {table} jadvalida ustunlar yetishmayapti: {sorted(absent)}")
        columns[table] = names
    return columns


def check_duplicates(source, columns):
    # Use SQLite's grouping (spillable to disk) instead of retaining a set of
    # every identity in Python. Group by exactly the normalized target keys.
    source.create_function("relay_hash", 1, payload_hash)
    chat = "COALESCE(NULLIF(chat_id, ''), user_id)" if "chat_id" in columns["messages"] else "user_id"
    digest = ("COALESCE(NULLIF(payload_hash, ''), relay_hash(payload))"
              if "payload_hash" in columns["updates"] else "relay_hash(payload)")
    for table, keys, description in (
        ("messages", f"bot_id, {chat}, message_id", "bot_id, chat_id, message_id"),
        ("updates", f"bot_id, {digest}", "bot_id, payload_hash"),
    ):
        count = source.execute(f"""
            SELECT COALESCE(SUM(n - 1), 0) FROM (
                SELECT COUNT(*) AS n FROM {table} GROUP BY {keys} HAVING COUNT(*) > 1
            )
        """).fetchone()[0]
        if count:
            raise RuntimeError(f"{table}: {count} ta takroriy qator ({description}). Migratsiya bekor qilindi.")


def copy_table(source, conn, table, names):
    columns = list(names)
    extra = {"messages": "chat_id", "updates": "payload_hash"}.get(table)
    if extra and extra not in columns:
        columns.append(extra)
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns)))
    rows = source.execute(f"SELECT * FROM {table}")
    with conn.cursor().copy(statement) as stream:
        while batch := rows.fetchmany(BATCH_SIZE):
            for row in batch:
                record = dict(row)
                if table == "messages":
                    record["chat_id"] = record.get("chat_id") or record["user_id"]
                elif table == "updates":
                    record["payload_hash"] = record.get("payload_hash") or payload_hash(record["payload"])
                stream.write_row(tuple(normalize_value(col, record[col]) for col in columns))


def migrate(source_path, database_url):
    source_path = Path(source_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"SQLite bazasi topilmadi: {source_path}")
    if not is_postgres_dsn(database_url):
        raise ValueError("PostgreSQL manzili talab qilinadi")

    uri = source_path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")  # One snapshot for validation, copying and verification.
        columns = inspect_source(source)
        check_duplicates(source, columns)
        assert_target_empty(database_url)
        Store(database_url).db.close()  # Initialize the empty target schema.
        with psycopg.connect(database_url) as conn:
            conn.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(
                sql.SQL(", ").join(map(sql.Identifier, TABLES))))
            for table in TABLES:
                if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise RuntimeError(f"PostgreSQL {table} jadvali bo‘sh emas")
                target = conn.execute(f"SELECT * FROM {table} LIMIT 0").description
                unknown = set(columns.get(table, [])) - {col.name for col in target}
                if unknown:
                    raise RuntimeError(f"{table} jadvalida noma’lum ustunlar: {sorted(unknown)}")

            counts = {t: source.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] if t in columns else 0
                      for t in TABLES}
            for table, names in columns.items():
                try:
                    copy_table(source, conn, table, names)
                except psycopg.errors.UniqueViolation as exc:
                    raise RuntimeError(f"{table}: takroriy kalit ({exc.diag.constraint_name})") from None

            # Explicit cursors take precedence over legacy message_cursor rows.
            added = conn.execute("""
                INSERT INTO cursors (bot_id, scope, pts, qts, date)
                SELECT bot_id, 'common', pts, qts, date FROM message_cursor AS old
                WHERE NOT EXISTS (SELECT 1 FROM cursors c WHERE c.bot_id=old.bot_id AND c.scope='common')
            """).rowcount
            counts["cursors"] += added
            for table, expected in counts.items():
                actual = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if actual != expected:
                    raise RuntimeError(f"{table}: {expected} ta qator kutilgan, {actual} ta yozilgan")
            for table in IDENTITY_TABLES:
                conn.execute(f"""SELECT setval(pg_get_serial_sequence('{table}', 'id'),
                                  GREATEST(COALESCE(MAX(id), 1), 1), COUNT(*) > 0) FROM {table}""")
        return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sqlite_file", help="SQLite fayl, masalan backend/data.sqlite")
    parser.add_argument("--database-url", default=os.getenv("DATABASE_URL"),
                        help="PostgreSQL URL (default: DATABASE_URL muhit o'zgaruvchisi)")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("DATABASE_URL yoki --database-url berilishi kerak")
    result = migrate(args.sqlite_file, args.database_url)
    print("Migratsiya tugadi:")
    for table, count in result.items():
        print(f"  {table}: {count} qator")
