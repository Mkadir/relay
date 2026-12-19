from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest

import views

AUTH = {"Authorization": "Bearer k"}


def seed(db):
    db.execute("INSERT INTO bots (id, name, token_enc, status) VALUES ('a','Do''kon','x','running'), ('c','Yordam','x','error')")
    db.execute("INSERT INTO users (bot_id, user_id, username, first_name) VALUES ('a','7','dilnoza','Dilnoza'), ('c','7','dilnoza','Dilnoza'), ('a','8',NULL,'Jasur')")
    rows = [
        ("a", "7", "1", "salom", "in", "user", "-30 minutes"),
        ("a", "7", "2", "javob", "out", "admin", "-20 minutes"),
        ("a", "8", "3", "yordam kerak", "in", "user", "-10 minutes"),
        ("c", "7", "4", "eski", "in", "user", "-3 days"),
    ]
    for bot, user, mid, text, direction, sender, age in rows:
        db.execute("""INSERT INTO messages (bot_id, user_id, chat_id, message_id, text, direction, sender, received_at)
                      VALUES (?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', ?))""",
                   (bot, user, user, mid, text, direction, sender, age))
    db.execute("INSERT INTO cursors (bot_id, scope, pts, qts, date) VALUES ('a','common',500,0,0)")
    db.execute("INSERT INTO gaps (bot_id, scope, from_pts, to_pts, reason) VALUES ('a','common',1,9,'DifferenceTooLong')")
    db.execute("INSERT INTO updates (bot_id, kind, payload, payload_json) VALUES ('a','UpdateBotCallbackQuery',x'00','{\"data\": \"x\"}')")
    # Push-era copy of a message that is already in `messages`.
    db.execute("INSERT INTO updates (bot_id, kind, payload) VALUES ('a','UpdateNewMessage',x'01')")


def test_overview_counts_last_24h_across_bots(client, db):
    seed(db)
    o = client.get("/api/overview", headers=AUTH).json()
    assert {k: o["totals"][k] for k in ("messages", "active_users", "gaps", "bots", "running")} == \
        {"messages": 3, "active_users": 2, "gaps": 1, "bots": 2, "running": 1}
    a = next(b for b in o["bots"] if b["id"] == "a")
    assert (a["messages"], a["users"], a["pts"], a["gaps"]) == (3, 2, 500, 1)
    assert sum(h["inn"] + h["out"] for h in o["activity"]) == 3


def test_conversations_span_bots_and_filter_unanswered(client, db):
    seed(db)
    rows = client.get("/api/conversations", headers=AUTH).json()
    assert [(r["bot_id"], r["user_id"]) for r in rows] == [("a", "8"), ("a", "7"), ("c", "7")]
    assert rows[0]["bot_name"] == "Do'kon"
    open_rows = client.get("/api/conversations?filter=unanswered", headers=AUTH).json()
    assert [(r["bot_id"], r["user_id"]) for r in open_rows] == [("a", "8"), ("c", "7")]
    only_c = client.get("/api/conversations?bot=c", headers=AUTH).json()
    assert [r["bot_id"] for r in only_c] == ["c"]
    found = client.get("/api/conversations?q=jasur", headers=AUTH).json()
    assert [r["user_id"] for r in found] == ["8"]


def test_user_profile_lists_every_bot(client, db):
    seed(db)
    u = client.get("/api/users/7", headers=AUTH).json()
    assert u["username"] == "dilnoza" and u["messages"] == 3
    assert sorted((b["bot_id"], b["messages"]) for b in u["bots"]) == [("a", 2), ("c", 1)]


def test_events_merge_messages_updates_and_gaps(client, db):
    seed(db)
    rows = client.get("/api/events", headers=AUTH).json()
    kinds = {r["kind"] for r in rows}
    assert {"message", "admin_reply", "UpdateBotCallbackQuery", "gap"} <= kinds
    assert "UpdateNewMessage" not in kinds
    assert all(r["bot_name"] for r in rows)
    only = client.get("/api/events?kind=admin_reply", headers=AUTH).json()
    assert [r["text"] for r in only] == ["javob"]


def test_messages_include_sender(client, db):
    seed(db)
    rows = client.get("/api/bots/a/messages?userId=7", headers=AUTH).json()
    assert {r["sender"] for r in rows} == {"user", "admin"}


def test_bot_health(client, db):
    seed(db)
    h = client.get("/api/bots/a/health", headers=AUTH).json()
    assert h["pts"] == 500 and h["gaps"] == 1 and h["cursor_updated_at"]

def test_resolution_only_covers_seen_incoming_message(client, db):
    seed(db)
    url = "/api/conversations/a/8/resolve"
    assert client.post(url, json={"resolved": True}, headers=AUTH).status_code == 422
    assert client.post(url, json={"resolved": True, "message_id": "1"}, headers=AUTH).status_code == 404
    data = {"resolved": True, "message_id": "3"}
    assert client.post(url, json=data, headers=AUTH).is_success
    messages = "/api/bots/a/messages?userId=8"
    assert client.get(messages, headers=AUTH).json()[0]["resolved"]
    db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text,direction,received_at)
                  VALUES ('a','8','8','5','late','in',datetime('now','-1 minute'))""")
    row = client.get("/api/conversations?filter=unanswered&bot=a", headers=AUTH).json()[0]
    assert row["last_message_id"] == "5" and row["open"]
    assert not client.get(messages, headers=AUTH).json()[0]["resolved"]
    assert client.post(url, json={**data, "message_id": "5"}, headers=AUTH).is_success
    assert client.post(url, json=data, headers=AUTH).is_success
    assert client.get(messages, headers=AUTH).json()[0]["resolved"]
    assert client.post(url, json={"resolved": False}, headers=AUTH).is_success
    assert not client.get(messages, headers=AUTH).json()[0]["resolved"]


def test_full_user_and_conversation_counts_across_pages(client, db):
    db.execute("INSERT INTO bots(id,name,token_enc) VALUES ('a','Shop','x')")
    ids = [(str(i),) for i in range(1, 502)]
    db.executemany("INSERT INTO users(bot_id,user_id,first_name) VALUES ('a',?,'Someone')", ids)
    db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,direction)
                  SELECT bot_id,user_id,user_id,user_id,'in' FROM users""")
    users = client.get("/api/users?limit=100&offset=500", headers=AUTH).json()
    assert users["total"] == 501 and len(users["users"]) == 1
    url = "/api/conversations?paged=true&bot=a&limit=200&filter=unanswered"
    pages = [client.get(f"{url}&offset={offset}", headers=AUTH).json() for offset in (0, 200, 400, 600)]
    assert all(p["total"] == p["unanswered"] == 501 for p in pages)
    assert [len(p["items"]) for p in pages] == [200, 200, 101, 0]
    assert len({row["user_id"] for p in pages for row in p["items"]}) == 501
    filtered = client.get(url + "&q=501", headers=AUTH).json()
    assert filtered["total"] == filtered["unanswered"] == 1


@pytest.mark.parametrize("hours,slots", [(1, 12), (24, 24), (168, 7)])
def test_chart_uses_entire_half_open_window(client, db, monkeypatch, hours, slots):
    end = datetime(2026, 11, 12, 15, 45, 15, tzinfo=timezone.utc)
    start = end - timedelta(hours=hours)
    monkeypatch.setattr(views, "time_range", lambda _: (start, end))
    db.execute("INSERT INTO bots(id,name,token_enc) VALUES ('a','Shop','x')")
    for mid, at in enumerate((start - timedelta(seconds=1), start, end - timedelta(seconds=1), end), 1):
        db.execute("""INSERT INTO messages(bot_id,user_id,message_id,direction,received_at)
                      VALUES ('a','7',?,'in',?)""", (str(mid), at.isoformat()))
    data = client.get(f"/api/overview?hours={hours}", headers=AUTH).json()
    assert data["range_start"] == start.isoformat() and data["range_end"] == end.isoformat()
    assert len(data["activity"]) == slots
    assert data["activity"][0]["inn"] == data["activity"][-1]["inn"] == 1
    assert sum(r["inn"] + r["out"] for r in data["activity"]) == data["totals"]["messages"] == 2


def test_active_people_and_filtered_user_dates(client, db):
    seed(db)
    db.execute("""INSERT INTO messages(bot_id,user_id,message_id,direction,received_at)
                  VALUES ('c','7','5','in',datetime('now','-5 minutes')),
                         ('c','9','6','out',datetime('now','-5 minutes'))""")
    totals = client.get("/api/overview", headers=AUTH).json()["totals"]
    assert (totals["active_users"], totals["new_users"]) == (2, 1)
    totals = client.get("/api/overview?bot=a", headers=AUTH).json()["totals"]
    assert (totals["active_users"], totals["new_users"]) == (2, 2)
    user = client.get("/api/users?bot=a&q=dilnoza", headers=AUTH).json()["users"][0]
    dates = db.execute("SELECT MIN(datetime(received_at)), MAX(datetime(received_at)) FROM messages WHERE bot_id='a' AND user_id='7'").fetchone()
    assert (user["first_seen"], user["last_seen"]) == dates


def test_legacy_messages_with_no_direction_stay_in_chart(client, db):
    seed(db)
    db.execute("UPDATE messages SET direction=NULL WHERE message_id='1'")
    data = client.get("/api/overview", headers=AUTH).json()
    assert sum(r["unknown"] for r in data["activity"]) == 1
    assert sum(r["inn"] + r["out"] + r["unknown"] for r in data["activity"]) == data["totals"]["messages"]


def test_event_cursor_includes_all_sources_at_equal_time_and_id(client, db):
    seed(db)
    for table, col in [("messages", "received_at"), ("gaps", "started_at"), ("updates", "received_at")]:
        db.execute(f"UPDATE {table} SET {col}='2026-09-01 00:00:00'")
    results = []
    params = {"limit": 1}
    for _ in range(7):
        rows = client.get("/api/events", params=params, headers=AUTH).json()
        if not rows:
            break
        row = rows[0]
        results.append((row["source"], row["id"]))
        params.update(before=row["at"], before_id=row["id"], before_source=row["source"])
    assert len(set(results)) == len(results) == 6
    assert {source for source, i in results if i == 1} == {"message", "update", "gap"}


def test_report_does_not_block_the_bot_event_loop(client, monkeypatch):
    import app as backend
    started, release, heartbeat = Event(), Event(), Event()
    original = backend.app.state.store.all

    def slow_query(sql, *params):
        started.set()
        assert release.wait(5)
        return original(sql, *params)

    monkeypatch.setattr(backend.app.state.store, "all", slow_query)
    responses = []
    thread = Thread(target=lambda: responses.append(client.get("/api/events", headers=AUTH)))
    thread.start()
    try:
        assert started.wait(2)
        future = client.portal.start_task_soon(heartbeat.set)
        assert heartbeat.wait(1)
        future.result(1)
    finally:
        release.set()
        thread.join(5)
    assert responses[0].is_success
