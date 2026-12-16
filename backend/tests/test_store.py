import sqlite3

from store import Store, upsert_private
from tests.tl import msg


def test_migration_dedupes_and_backfills(tmp_path):
    p = tmp_path / "old.sqlite"
    db = sqlite3.connect(p)
    db.executescript("""
        CREATE TABLE messages (id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL,
            user_id TEXT NOT NULL, message_id TEXT NOT NULL, text TEXT, received_at TEXT);
        CREATE TABLE message_cursor (bot_id TEXT PRIMARY KEY, pts INTEGER, date INTEGER, qts INTEGER);
        INSERT INTO messages (bot_id, user_id, message_id, text) VALUES ('b','7','10','a'), ('b','7','10','a');
        INSERT INTO message_cursor VALUES ('b', 500, 1700000000, 0);
    """)
    db.commit()
    db.close()
    s = Store(p)
    assert s.all("SELECT chat_id FROM messages") == [{"chat_id": "7"}]
    assert s.one("SELECT pts FROM cursors WHERE bot_id='b' AND scope='common'")["pts"] == 500
    s.db.close()


def test_upsert_is_idempotent(store):
    m = msg(5, 7, "hi")
    upsert_private(store.db, "b", "7", None, None, m)
    upsert_private(store.db, "b", "7", None, None, m)
    assert store.one("SELECT COUNT(*) c FROM messages")["c"] == 1


def test_admin_sender_wins_even_if_fetched_first(store):
    m = msg(9, 7, "javob", out=True)
    upsert_private(store.db, "b", "7", None, None, m)
    upsert_private(store.db, "b", "7", None, None, m, sender="admin")
    assert store.one("SELECT sender FROM messages")["sender"] == "admin"


def test_media_details_are_stored(store):
    from telethon.tl import types
    from tests.tl import NOW
    m = types.Message(id=12, peer_id=types.PeerUser(7), date=NOW, message="",
                      media=types.MessageMediaContact(phone_number="1", first_name="A", last_name="", vcard="", user_id=0))
    upsert_private(store.db, "b", "7", None, None, m)
    row = store.one("SELECT media_type, media_json FROM messages")
    assert row["media_type"] == "MessageMediaContact" and '"type": "contact"' in row["media_json"]


def test_service_messages_are_stored(store):
    from telethon.tl import types
    from tests.tl import NOW
    m = types.MessageService(id=13, peer_id=types.PeerUser(7), date=NOW, out=False, action=types.MessageActionScreenshotTaken())
    upsert_private(store.db, "b", "7", None, None, m)
    row = store.one("SELECT media_type, media_json FROM messages")
    assert row["media_type"] == "service" and "MessageActionScreenshotTaken" in row["media_json"]


def test_update_hashes_are_backfilled_and_duplicates_dropped(tmp_path):
    p = tmp_path / "old.sqlite"
    db = sqlite3.connect(p)
    db.executescript("""
        CREATE TABLE updates (id INTEGER PRIMARY KEY, bot_id TEXT NOT NULL, kind TEXT NOT NULL,
            payload BLOB NOT NULL, received_at TEXT DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO updates (bot_id, kind, payload) VALUES
            ('b','K',x'0102'), ('b','K',x'0102'), ('b','K',x'0304'), ('c','K',x'0102');
    """)
    db.commit()
    db.close()
    s = Store(p)
    rows = s.all("SELECT id, bot_id, payload_hash FROM updates ORDER BY id")
    assert [(r["id"], r["bot_id"]) for r in rows] == [(1, "b"), (3, "b"), (4, "c")]
    from store import payload_hash
    assert rows[0]["payload_hash"] == payload_hash(b"\x01\x02")
    s.db.close()
    # A second start does not touch the rows again.
    assert Store(p).one("SELECT COUNT(*) AS n FROM updates")["n"] == 3


def test_store_update_skips_a_repeat_by_hash(store):
    from telethon.tl import types
    from message_sync import store_update
    from tests.tl import NOW
    update = types.UpdateBotStopped(user_id=7, date=NOW, stopped=True, qts=1)
    with store.db:
        store_update(store.db, "b", update)
        store_update(store.db, "b", update)
        store_update(store.db, "other", update)
    plan = " ".join(r[3] for r in store.db.execute(
        "EXPLAIN QUERY PLAN SELECT 1 FROM updates WHERE bot_id='b' AND payload_hash='x'"))
    assert store.one("SELECT COUNT(*) AS n FROM updates WHERE bot_id='b'")["n"] == 1
    assert store.one("SELECT COUNT(*) AS n FROM updates")["n"] == 2
    assert "updates_identity" in plan
