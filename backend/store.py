import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Mapping
from contextlib import ExitStack, closing, contextmanager, nullcontext

from psycopg_pool import ConnectionPool
from psycopg.sql import Identifier, SQL

from telethon.tl import types

from media import FILE_TYPES_SQL, describe

USER_UPSERT = """
    INSERT INTO users (bot_id, user_id, username, first_name, last_name, access_hash)
    VALUES (?, ?, ?, ?, ?, ?)
    ON CONFLICT(bot_id, user_id) DO UPDATE SET
        username = CASE WHEN ? THEN excluded.username ELSE users.username END,
        first_name = CASE WHEN ? THEN excluded.first_name ELSE users.first_name END,
        last_name = CASE WHEN ? THEN excluded.last_name ELSE users.last_name END,
        access_hash = COALESCE(excluded.access_hash, users.access_hash),
        updated_at = CURRENT_TIMESTAMP
"""

# One row per (bot, chat, message), whichever path saw it first. A later sighting
# only fills gaps; an admin send always wins, because getDifference may return the
# admin's message before the send endpoint records it.
MESSAGE_UPSERT = """
    INSERT INTO messages (bot_id, user_id, chat_id, message_id, text, received_at,
                          direction, media_type, sender, media_json, collected_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(bot_id, chat_id, message_id) DO UPDATE SET
        text = COALESCE(messages.text, excluded.text),
        direction = COALESCE(messages.direction, excluded.direction),
        media_type = COALESCE(messages.media_type, excluded.media_type),
        media_json = COALESCE(messages.media_json, excluded.media_json),
        sender = CASE WHEN excluded.sender = 'admin' THEN 'admin'
                      ELSE COALESCE(messages.sender, excluded.sender) END
"""


def db_timestamp(conn, value):
    # Keep PostgreSQL's native datetime type and SQLite's existing ISO format.
    return value.isoformat(" ") if value is not None and isinstance(conn, sqlite3.Connection) else value


def message_values(conn, bot_id, user_id, message, direction, sender=None):
    if isinstance(message, types.MessageService):
        media = "service"
    else:
        media = type(message.media).__name__ if getattr(message, "media", None) else None
    details = describe(message)
    details = json.dumps(details, ensure_ascii=False, default=str) if details else None
    sender = sender or ("bot" if direction == "out" else "user")
    return (bot_id, user_id, user_id, str(message.id), getattr(message, "message", None) or "",
            db_timestamp(conn, message.date), direction, media, sender, details)


def upsert_message(conn, bot_id, user_id, message, direction, sender=None):
    conn.execute(MESSAGE_UPSERT, message_values(conn, bot_id, user_id, message, direction, sender))


def user_values(bot_id, user_id, user, access_hash):
    return (bot_id, user_id, getattr(user, "username", None), getattr(user, "first_name", None),
            getattr(user, "last_name", None), str(access_hash) if access_hash is not None else None)


def upsert_private(conn, bot_id, user_id, user, access_hash, message, sender=None):
    known = user is not None
    conn.execute(USER_UPSERT, (*user_values(bot_id, user_id, user, access_hash), known, known, known))
    upsert_message(conn, bot_id, user_id, message, "out" if message.out else "in", sender)


def payload_hash(payload):
    """Identity of a raw update: the bytes start with the constructor id, so the kind is included."""
    return hashlib.sha256(payload).hexdigest()


def record_event(conn, bot_id, kind, detail=None):
    """One line of a bot's connection log (connected, flood_wait, error ...)."""
    conn.execute("INSERT INTO bot_events (bot_id, kind, detail) VALUES (?, ?, ?)", (bot_id, kind, detail))


class HybridRow(Mapping):
    """A PostgreSQL row with sqlite3.Row-style name and numeric access."""

    def __init__(self, names, values):
        self._names = tuple(names)
        self._values = tuple(values)
        self._by_name = dict(zip(self._names, self._values))

    def __getitem__(self, key):
        return self._by_name[key] if isinstance(key, str) else self._values[key]

    def __iter__(self):
        return iter(self._names)

    def __len__(self):
        return len(self._names)


def postgres_row_factory(cursor):
    # psycopg also calls the row factory for DDL and writes without RETURNING.
    if cursor.description is None:
        return tuple
    names = [column.name for column in cursor.description]
    return lambda values: HybridRow(names, values)


def postgres_pool(dsn, *, min_size=1, max_size=8):
    return ConnectionPool(
        dsn, min_size=min_size, max_size=max_size, timeout=4, open=True,
        kwargs={"autocommit": True, "row_factory": postgres_row_factory, "connect_timeout": 3},
        check=ConnectionPool.check_connection,
    )


class PostgresConnection:
    """Borrow a healthy session per operation, pin it for a synchronous transaction."""

    def __init__(self, dsn, pool=None):
        self._owns_pool = pool is None
        self.pool = pool if pool is not None else postgres_pool(dsn)
        self._local = threading.local()

    def _borrow(self):
        active = getattr(self._local, "active", None)
        return nullcontext(active) if active is not None else self.pool.connection()

    @staticmethod
    def _sql(sql):
        # The codebase uses SQLite's qmark parameters. Escape literal percent signs
        # first (notably in strftime masks), then translate the placeholders.
        sql = sql.replace("%", "%%")
        sql = re.sub(r"\?\s+IS\s+NULL", "%s::text IS NULL", sql, flags=re.IGNORECASE)
        return sql.replace("?", "%s")

    def execute(self, sql, parameters=()):
        # Regular psycopg cursors buffer the complete result before checkout ends.
        with self._borrow() as conn:
            return conn.execute(self._sql(sql), parameters)

    def executemany(self, sql, parameters):
        with self._borrow() as conn:
            return conn.cursor().executemany(self._sql(sql), parameters)

    def table_row_count(self, name):
        with self._borrow() as conn:
            return conn.execute(SQL("SELECT COUNT(*) FROM ONLY {}").format(Identifier(name))).fetchone()[0]

    def __enter__(self):
        if getattr(self._local, "active", None) is not None:
            raise RuntimeError("Nested store transaction")
        with ExitStack() as stack:
            conn = stack.enter_context(self.pool.connection())
            stack.enter_context(conn.transaction())
            self._local.active = conn
            self._local.stack = stack.pop_all()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        stack = self._local.stack
        del self._local.active, self._local.stack
        return stack.__exit__(exc_type, exc_value, traceback)

    def close(self):
        if self._owns_pool:
            self.pool.close()


def is_postgres_dsn(path):
    return isinstance(path, str) and path.startswith(("postgresql://", "postgres://"))


def connect(path, check_same_thread=True):
    if is_postgres_dsn(path):
        return PostgresConnection(path)
    conn = sqlite3.connect(path, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class Store:
    def __init__(self, path):
        self.path = path
        self._owner = threading.get_ident()
        self.is_postgres = is_postgres_dsn(path)
        self.db = connect(path)
        if self.is_postgres:
            try:
                with self.db:
                    self._initialize_postgres()
            except BaseException:
                self.db.close()
                raise
            return
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS history_restore (
                bot_id TEXT PRIMARY KEY, upper_id INTEGER NOT NULL, next_id INTEGER NOT NULL,
                state TEXT NOT NULL, added_users INTEGER NOT NULL DEFAULT 0,
                added_messages INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS message_cursor (
                bot_id TEXT PRIMARY KEY, pts INTEGER NOT NULL, date INTEGER NOT NULL, qts INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cursors (
                bot_id TEXT NOT NULL, scope TEXT NOT NULL, pts INTEGER NOT NULL, qts INTEGER NOT NULL,
                date INTEGER NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (bot_id, scope)
            );
            CREATE TABLE IF NOT EXISTS gaps (
                id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, scope TEXT NOT NULL,
                from_pts INTEGER, to_pts INTEGER, started_at TEXT DEFAULT CURRENT_TIMESTAMP,
                reason TEXT NOT NULL, recovered INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS bots (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, token_enc TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'stopped', session TEXT NOT NULL DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS users (
                bot_id TEXT NOT NULL, user_id TEXT NOT NULL, username TEXT,
                first_name TEXT, last_name TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (bot_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, user_id TEXT NOT NULL,
                message_id TEXT NOT NULL, text TEXT, received_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS messages_lookup ON messages(bot_id, user_id, received_at);
            CREATE INDEX IF NOT EXISTS messages_thread_order ON messages(bot_id, user_id, CAST(message_id AS BIGINT) DESC);
            CREATE INDEX IF NOT EXISTS messages_by_received_at ON messages(received_at);
            CREATE INDEX IF NOT EXISTS messages_by_bot_received_at ON messages(bot_id, received_at);
            CREATE INDEX IF NOT EXISTS messages_by_user_received_at ON messages(user_id, received_at);
            CREATE TABLE IF NOT EXISTS updates (
                id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, kind TEXT NOT NULL,
                payload BLOB NOT NULL, received_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS updates_by_bot ON updates(bot_id, id);
            CREATE TABLE IF NOT EXISTS campaigns (
                id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, text TEXT NOT NULL, audience_json TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0, cancelled INTEGER NOT NULL DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, user_id TEXT NOT NULL, text TEXT NOT NULL,
                random_id INTEGER,
                campaign_id INTEGER, status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
                not_before REAL NOT NULL DEFAULT 0, error TEXT, message_id INTEGER,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP, sent_at TEXT
            );
            CREATE INDEX IF NOT EXISTS outbox_queue ON outbox(bot_id, status, id);
            CREATE INDEX IF NOT EXISTS outbox_campaign ON outbox(campaign_id, status);
            CREATE TABLE IF NOT EXISTS tags (user_id TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (user_id, tag));
            CREATE TABLE IF NOT EXISTS notes (user_id TEXT PRIMARY KEY, text TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS conversation_state (
                bot_id TEXT NOT NULL, user_id TEXT NOT NULL, resolved_at TEXT, PRIMARY KEY (bot_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS bot_events (
                id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT,
                at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS bot_events_by_bot ON bot_events(bot_id, id);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
        """)
        with self.db:
            self.add_column("bots", "telegram_id", "TEXT")
            self.add_column("bots", "last_error", "TEXT")
            self.add_column("users", "access_hash", "TEXT")
            self.add_column("messages", "direction", "TEXT")
            self.add_column("messages", "media_type", "TEXT")
            self.add_column("messages", "chat_id", "TEXT")
            self.add_column("messages", "sender", "TEXT")
            self.add_column("messages", "collected_at", "TEXT")
            self.add_column("messages", "media_json", "TEXT")
            self.add_column("messages", "media_loaded_at", "TEXT")
            self.add_column("messages", "archive_mime", "TEXT")
            self.add_column("messages", "archive_retry_at", "DOUBLE PRECISION DEFAULT 0")
            self.add_column("users", "blocked_at", "TEXT")
            self.add_column("outbox", "random_id", "INTEGER")
            self.add_column("conversation_state", "resolved_message_id", "TEXT")
            self.add_column("outbox", "request_id", "TEXT")
            self.add_column("campaigns", "request_id", "TEXT")
            self.add_column("campaigns", "audience_version", "TEXT")
            self._history_schema()
            self._additional_indexes()
            self.add_column("updates", "payload_json", "TEXT")
            # Update dedupe used to compare every stored payload of the bot, so each insert got
            # slower as the table grew. A hash with a unique index makes it one index lookup.
            if self.add_column("updates", "payload_hash", "TEXT"):
                self.db.create_function("sha256_hex", 1, payload_hash, deterministic=True)
                self.db.execute("UPDATE updates SET payload_hash = sha256_hex(payload)")
                self.db.execute("""
                    DELETE FROM updates WHERE id NOT IN (
                        SELECT MIN(id) FROM updates GROUP BY bot_id, payload_hash
                    )
                """)
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS updates_identity ON updates(bot_id, payload_hash)")
            self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS bots_telegram_id ON bots(telegram_id)")
            self.db.execute("""
                CREATE INDEX IF NOT EXISTS message_identity
                ON messages(bot_id, user_id, message_id)
            """)
            # Private chats only so far: the dialog is the user.
            self.db.execute("UPDATE messages SET chat_id = user_id WHERE chat_id IS NULL")
            self.db.execute("""
                DELETE FROM messages WHERE id NOT IN (
                    SELECT MIN(id) FROM messages GROUP BY bot_id, chat_id, message_id
                )
            """)
            self.db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS messages_identity
                ON messages(bot_id, chat_id, message_id)
            """)
            self.db.execute("""
                INSERT OR IGNORE INTO cursors (bot_id, scope, pts, qts, date)
                SELECT bot_id, 'common', pts, qts, date FROM message_cursor
            """)

    def _initialize_postgres(self):
        schema = """
            CREATE TABLE IF NOT EXISTS history_restore (
                bot_id TEXT PRIMARY KEY, upper_id BIGINT NOT NULL, next_id BIGINT NOT NULL,
                state TEXT NOT NULL, added_users BIGINT NOT NULL DEFAULT 0,
                added_messages BIGINT NOT NULL DEFAULT 0, retry_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                error TEXT
            );
            CREATE TABLE IF NOT EXISTS message_cursor (
                bot_id TEXT PRIMARY KEY, pts BIGINT NOT NULL, date BIGINT NOT NULL, qts BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cursors (
                bot_id TEXT NOT NULL, scope TEXT NOT NULL, pts BIGINT NOT NULL, qts BIGINT NOT NULL,
                date BIGINT NOT NULL, updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (bot_id, scope)
            );
            CREATE TABLE IF NOT EXISTS gaps (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, bot_id TEXT NOT NULL, scope TEXT NOT NULL,
                from_pts BIGINT, to_pts BIGINT, started_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                reason TEXT NOT NULL, recovered INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS bots (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, token_enc TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'stopped', session TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP, telegram_id TEXT, last_error TEXT
            );
            CREATE TABLE IF NOT EXISTS users (
                bot_id TEXT NOT NULL, user_id TEXT NOT NULL, username TEXT,
                first_name TEXT, last_name TEXT, updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                access_hash TEXT, blocked_at TIMESTAMPTZ,
                PRIMARY KEY (bot_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, bot_id TEXT NOT NULL, user_id TEXT NOT NULL,
                message_id TEXT NOT NULL, text TEXT, received_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                direction TEXT, media_type TEXT, chat_id TEXT, sender TEXT, collected_at TIMESTAMPTZ, media_json TEXT
            );
            CREATE INDEX IF NOT EXISTS messages_lookup ON messages(bot_id, user_id, received_at);
            CREATE INDEX IF NOT EXISTS messages_event_order ON messages(received_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS messages_by_bot_received_at ON messages(bot_id, received_at);
            CREATE INDEX IF NOT EXISTS messages_by_user_received_at ON messages(user_id, received_at);
            CREATE INDEX IF NOT EXISTS gaps_event_order ON gaps(started_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS updates (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, bot_id TEXT NOT NULL, kind TEXT NOT NULL,
                payload BYTEA NOT NULL, received_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                payload_json TEXT, payload_hash TEXT
            );
            CREATE INDEX IF NOT EXISTS updates_by_bot ON updates(bot_id, id);
            CREATE INDEX IF NOT EXISTS updates_event_order ON updates(received_at DESC, id DESC);
            CREATE TABLE IF NOT EXISTS campaigns (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, bot_id TEXT NOT NULL,
                text TEXT NOT NULL, audience_json TEXT NOT NULL, total BIGINT NOT NULL DEFAULT 0,
                cancelled INTEGER NOT NULL DEFAULT 0, created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS outbox (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, bot_id TEXT NOT NULL,
                user_id TEXT NOT NULL, text TEXT NOT NULL, random_id BIGINT, campaign_id BIGINT,
                status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
                not_before DOUBLE PRECISION NOT NULL DEFAULT 0, error TEXT, message_id BIGINT,
                created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP, sent_at TIMESTAMPTZ
            );
            CREATE INDEX IF NOT EXISTS outbox_queue ON outbox(bot_id, status, id);
            CREATE INDEX IF NOT EXISTS outbox_campaign ON outbox(campaign_id, status);
            CREATE TABLE IF NOT EXISTS tags (user_id TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY (user_id, tag));
            CREATE TABLE IF NOT EXISTS notes (
                user_id TEXT PRIMARY KEY, text TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS conversation_state (
                bot_id TEXT NOT NULL, user_id TEXT NOT NULL, resolved_at TIMESTAMPTZ,
                PRIMARY KEY (bot_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS bot_events (
                id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY, bot_id TEXT NOT NULL,
                kind TEXT NOT NULL, detail TEXT, at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS bot_events_by_bot ON bot_events(bot_id, id);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
            );
        """
        for statement in schema.split(";"):
            if statement.strip():
                self.db.execute(statement)

        # SQLite-compatible date helpers used by the reporting queries.
        for statement in (
            """CREATE OR REPLACE FUNCTION datetime(v text) RETURNS TIMESTAMPTZ
               LANGUAGE SQL STABLE AS $$ SELECT CASE WHEN v = 'now' THEN CURRENT_TIMESTAMP
                                                      ELSE v::timestamptz END $$""",
            """CREATE OR REPLACE FUNCTION datetime(v timestamptz) RETURNS TIMESTAMPTZ
               LANGUAGE SQL IMMUTABLE AS $$ SELECT v $$""",
            """CREATE OR REPLACE FUNCTION datetime(v text, modifier text) RETURNS TIMESTAMPTZ
               LANGUAGE SQL STABLE AS $$ SELECT datetime(v) + modifier::interval $$""",
            """CREATE OR REPLACE FUNCTION datetime(v timestamptz, modifier text) RETURNS TIMESTAMPTZ
               LANGUAGE SQL IMMUTABLE AS $$ SELECT v + modifier::interval $$""",
            """CREATE OR REPLACE FUNCTION julianday(v timestamptz) RETURNS NUMERIC
               LANGUAGE SQL IMMUTABLE AS $$
                   SELECT EXTRACT(EPOCH FROM v)::numeric / 86400 + 2440587.5::numeric
               $$""",
            """CREATE OR REPLACE FUNCTION strftime(fmt text, v timestamptz) RETURNS TEXT
               LANGUAGE SQL IMMUTABLE AS $$
                   SELECT to_char(v AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:00:00"Z"')
               $$""",
        ):
            self.db.execute(statement)

        for statement in (
            "ALTER TABLE bots ADD COLUMN IF NOT EXISTS telegram_id TEXT",
            "ALTER TABLE bots ADD COLUMN IF NOT EXISTS last_error TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS access_hash TEXT",
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS blocked_at TIMESTAMPTZ",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS random_id BIGINT",
            "ALTER TABLE conversation_state ADD COLUMN IF NOT EXISTS resolved_message_id TEXT",
            "ALTER TABLE outbox ADD COLUMN IF NOT EXISTS request_id TEXT",
            "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS request_id TEXT",
            "ALTER TABLE campaigns ADD COLUMN IF NOT EXISTS audience_version TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS direction TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_type TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS chat_id TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS sender TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS collected_at TIMESTAMPTZ",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_json TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_loaded_at TIMESTAMPTZ",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS archive_mime TEXT",
            "ALTER TABLE messages ADD COLUMN IF NOT EXISTS archive_retry_at DOUBLE PRECISION DEFAULT 0",
            "ALTER TABLE updates ADD COLUMN IF NOT EXISTS payload_json TEXT",
            "ALTER TABLE updates ADD COLUMN IF NOT EXISTS payload_hash TEXT",
        ):
            self.db.execute(statement)

        self._history_schema()
        self._additional_indexes()
        self.db.execute("""CREATE INDEX IF NOT EXISTS messages_thread_order
                           ON messages(bot_id, user_id, (message_id::bigint) DESC)""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS messages_first_incoming
                           ON messages(user_id, received_at) WHERE direction='in'""")
        # Complete in-place migrations for PostgreSQL installations created by an
        # earlier Relay build.
        rows = self.db.execute("SELECT id, payload FROM updates WHERE payload_hash IS NULL").fetchall()
        for row in rows:
            self.db.execute("UPDATE updates SET payload_hash=? WHERE id=?", (payload_hash(row["payload"]), row["id"]))
        self._ensure_postgres_identity("updates", "bot_id, payload_hash")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS bots_telegram_id ON bots(telegram_id)")
        self.db.execute("""CREATE INDEX IF NOT EXISTS message_identity
                           ON messages(bot_id, user_id, message_id)""")
        self.db.execute("UPDATE messages SET chat_id = user_id WHERE chat_id IS NULL")
        self._ensure_postgres_identity("messages", "bot_id, chat_id, message_id")
        self.db.execute("""INSERT INTO cursors (bot_id, scope, pts, qts, date)
                           SELECT bot_id, 'common', pts, qts, date FROM message_cursor
                           ON CONFLICT DO NOTHING""")

    def _history_schema(self):
        # Existing restores keep their checkpoint and counters on upgrade.
        for name, definition in (
            ("skipped_ids", "BIGINT NOT NULL DEFAULT 0"),
            ("skipped_batches", "BIGINT NOT NULL DEFAULT 0"),
            ("wait_count", "BIGINT NOT NULL DEFAULT 0"),
            ("wait_seconds", "BIGINT NOT NULL DEFAULT 0"),
            ("last_wait_seconds", "BIGINT NOT NULL DEFAULT 0"),
            ("last_request_ms", "BIGINT"),
        ):
            if self.is_postgres:
                self.db.execute(f"ALTER TABLE history_restore ADD COLUMN IF NOT EXISTS {name} {definition}")
            else:
                self.add_column("history_restore", name, definition)
        # GetMessages addresses private messages without a chat ID. Keep the
        # separate composite unique index for inserts racing live collection.
        self.db.execute("""CREATE INDEX IF NOT EXISTS messages_restore_lookup
                           ON messages(bot_id, message_id)""")

    def _additional_indexes(self):
        for name, kind in (("archive_error", "TEXT"), ("archive_attempts", "INTEGER DEFAULT 0"),
                           ("archive_hash", "TEXT"), ("archive_priority", "INTEGER DEFAULT 0"),
                           ("archive_done", "DOUBLE PRECISION")):
            if self.is_postgres:
                self.db.execute(f"ALTER TABLE messages ADD COLUMN IF NOT EXISTS {name} {kind}")
            else:
                self.add_column("messages", name, kind)
        self.db.execute("CREATE INDEX IF NOT EXISTS archive_paused ON messages(id) WHERE archive_error='Paused'")
        self.db.execute("CREATE INDEX IF NOT EXISTS archive_waits ON messages(archive_retry_at) WHERE archive_error='FloodWait'")
        self.db.execute("CREATE INDEX IF NOT EXISTS archive_filtered ON messages(bot_id) WHERE archive_error='Filtered'")
        self.db.execute("CREATE INDEX IF NOT EXISTS archive_digest ON messages(archive_hash) WHERE archive_hash IS NOT NULL")
        self.db.execute("CREATE INDEX IF NOT EXISTS archive_recent ON messages(archive_done) WHERE archive_done IS NOT NULL")
        self.db.execute(f"""CREATE INDEX IF NOT EXISTS archive_fifo ON messages(bot_id,archive_priority DESC,received_at,id)
                           WHERE direction='in' AND media_type IN {FILE_TYPES_SQL}
                           AND archive_mime IS NULL AND archive_retry_at IS NOT NULL""")
        self.db.execute(f"""CREATE INDEX IF NOT EXISTS incoming_file_queue
                            ON messages(bot_id, received_at DESC, id DESC)
                            WHERE direction='in' AND media_type IN {FILE_TYPES_SQL}
                              AND archive_mime IS NULL AND archive_retry_at IS NOT NULL""")
        self.db.execute(f"""CREATE INDEX IF NOT EXISTS messages_media_library ON messages(id DESC)
                            WHERE media_type IN {FILE_TYPES_SQL}""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS pending_media ON messages(bot_id, id DESC)
                           WHERE media_type IS NOT NULL AND media_json IS NULL""")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS outbox_request ON outbox(request_id)")
        self.db.execute("CREATE UNIQUE INDEX IF NOT EXISTS campaigns_request ON campaigns(request_id)")

    def _ensure_postgres_identity(self, table, keys):
        # Only legacy tables need deduplication. A large NOT IN subquery can
        # rescan the entire result per message while startup holds table locks.
        index = f"{table}_identity"
        if self.db.execute("SELECT to_regclass(?) IS NOT NULL", (index,)).fetchone()[0]:
            return
        self.db.execute(f"""
            DELETE FROM {table} AS target USING (
                SELECT id, row_number() OVER (PARTITION BY {keys} ORDER BY id) AS position
                FROM {table}
            ) AS ranked
            WHERE target.id = ranked.id AND ranked.position > 1
        """)
        self.db.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {index} ON {table}({keys})")

    def add_column(self, table, name, definition):
        columns = self.db.execute(f"PRAGMA table_info({table})")
        if all(row["name"] != name for row in columns):
            self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            return True
        return False

    def open_writer(self, *, pool=None):
        if self.is_postgres:
            return PostgresConnection(self.path, pool=self.db.pool if pool is None else pool)
        return connect(self.path, check_same_thread=False)

    @contextmanager
    def session(self):
        # FastAPI dispatches synchronous routes to worker threads. SQLite sessions
        # must stay on their creating thread. The PostgreSQL adapter handles pooling.
        if self.is_postgres or threading.get_ident() == self._owner:
            yield self.db
        else:
            with closing(connect(self.path)) as conn:
                yield conn

    def write(self, sql, *values):
        with self.session() as conn, conn:
            conn.execute(sql, values)

    def one(self, sql, *values):
        with self.session() as conn:
            return conn.execute(sql, values).fetchone()

    def all(self, sql, *values):
        with self.session() as conn:
            return [dict(row) for row in conn.execute(sql, values)]

    def status(self, bot_id, status, error=None):
        self.write("UPDATE bots SET status=?, last_error=? WHERE id=?", status, error, bot_id)

    def message(self, bot_id, user_id, message, direction, sender=None):
        upsert_message(self.db, bot_id, user_id, message, direction, sender)

    def private_message(self, bot_id, user_id, user, access_hash, message):
        upsert_private(self.db, bot_id, user_id, user, access_hash, message)
