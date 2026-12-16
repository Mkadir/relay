import hashlib
import json
import sqlite3

from telethon.tl import types

from media import describe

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


def upsert_message(conn, bot_id, user_id, message, direction, sender=None):
    if isinstance(message, types.MessageService):
        media = "service"
    else:
        media = type(message.media).__name__ if getattr(message, "media", None) else None
    details = describe(message)
    details = json.dumps(details, ensure_ascii=False, default=str) if details else None
    sender = sender or ("bot" if direction == "out" else "user")
    conn.execute(MESSAGE_UPSERT, (bot_id, user_id, user_id, str(message.id), getattr(message, "message", None) or "",
                                  message.date.isoformat(), direction, media, sender, details))


def upsert_private(conn, bot_id, user_id, user, access_hash, message, sender=None):
    known = user is not None
    conn.execute(USER_UPSERT, (bot_id, user_id, getattr(user, "username", None),
                               getattr(user, "first_name", None), getattr(user, "last_name", None),
                               str(access_hash) if access_hash is not None else None,
                               known, known, known))
    upsert_message(conn, bot_id, user_id, message, "out" if message.out else "in", sender)


def payload_hash(payload):
    """Identity of a raw update: the bytes start with the constructor id, so the kind is included."""
    return hashlib.sha256(payload).hexdigest()


def record_event(conn, bot_id, kind, detail=None):
    """One line of a bot's connection log (connected, flood_wait, error ...)."""
    conn.execute("INSERT INTO bot_events (bot_id, kind, detail) VALUES (?, ?, ?)", (bot_id, kind, detail))


def connect(path, check_same_thread=True):
    conn = sqlite3.connect(path, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


class Store:
    def __init__(self, path):
        self.path = path
        self.db = connect(path)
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
            self.add_column("users", "blocked_at", "TEXT")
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

    def add_column(self, table, name, definition):
        columns = self.db.execute(f"PRAGMA table_info({table})")
        if all(row["name"] != name for row in columns):
            self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
            return True
        return False

    def open_writer(self):
        return connect(self.path, check_same_thread=False)

    def write(self, sql, *values):
        with self.db:
            self.db.execute(sql, values)

    def one(self, sql, *values):
        return self.db.execute(sql, values).fetchone()

    def all(self, sql, *values):
        return [dict(row) for row in self.db.execute(sql, values)]

    def status(self, bot_id, status, error=None):
        self.write("UPDATE bots SET status=?, last_error=? WHERE id=?", status, error, bot_id)

    def message(self, bot_id, user_id, message, direction, sender=None):
        upsert_message(self.db, bot_id, user_id, message, direction, sender)

    def private_message(self, bot_id, user_id, user, access_hash, message):
        upsert_private(self.db, bot_id, user_id, user, access_hash, message)
