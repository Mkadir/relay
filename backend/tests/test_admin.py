AUTH = {"Authorization": "Bearer k"}


def seed(db):
    db.execute("INSERT INTO bots (id, name, token_enc, status) VALUES ('a','Do''kon','x','running'), ('c','Yordam','x','running')")
    db.execute("""INSERT INTO users (bot_id, user_id, username, first_name, access_hash, blocked_at) VALUES
                  ('a','7','dilnoza','Dilnoza','1',NULL), ('c','7','dilnoza','Dilnoza','1',NULL),
                  ('a','8',NULL,'Jasur','1',NULL), ('a','9',NULL,'Bekzod','1','2026-12-01 10:00:00')""")
    rows = [("a", "7", "1", "salom", "in", "user", None, "-30 minutes"),
            ("a", "8", "2", "", "in", "user", "MessageMediaPhoto", "-10 minutes"),
            ("c", "7", "3", "eski", "in", "user", None, "-40 days"),
            ("a", "9", "4", "hey", "in", "user", None, "-50 minutes")]
    for bot, user, mid, text, direction, sender, media, age in rows:
        db.execute("""INSERT INTO messages (bot_id, user_id, chat_id, message_id, text, direction, sender, media_type,
                      received_at, collected_at)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now', ?),
                              datetime('now', ?, '+2 seconds'))""",
                   (bot, user, user, mid, text, direction, sender, media, age, age))


def test_users_are_listed_across_bots(client, db):
    seed(db)
    rows = client.get("/api/users", headers=AUTH).json()
    by_id = {r["user_id"]: r for r in rows["users"]}
    assert rows["total"] == 3 and sorted(b["bot_id"] for b in by_id["7"]["bots"]) == ["a", "c"]
    assert by_id["9"]["blocked"] is True and by_id["7"]["blocked"] is False
    assert [u["user_id"] for u in client.get("/api/users?q=jasur", headers=AUTH).json()["users"]] == ["8"]
    assert [u["user_id"] for u in client.get("/api/users?bot=c", headers=AUTH).json()["users"]] == ["7"]


def test_tags_and_note(client, db):
    seed(db)
    assert client.put("/api/users/7/tags", json={"tags": ["Mijoz", " VIP ", "Mijoz"]}, headers=AUTH).status_code == 200
    client.put("/api/users/7/note", json={"text": "Kechqurun yetkazish"}, headers=AUTH)
    profile = client.get("/api/users/7", headers=AUTH).json()
    assert profile["tags"] == ["Mijoz", "VIP"] and profile["note"] == "Kechqurun yetkazish"
    assert client.get("/api/tags", headers=AUTH).json() == [{"tag": "Mijoz", "users": 1}, {"tag": "VIP", "users": 1}]
    assert [u["user_id"] for u in client.get("/api/users?tag=VIP", headers=AUTH).json()["users"]] == ["7"]


def test_resolve_removes_from_unanswered(client, db):
    seed(db)
    unanswered = lambda: {(r["bot_id"], r["user_id"]) for r in client.get("/api/conversations?filter=unanswered", headers=AUTH).json()}  # noqa: E731
    assert ("a", "7") in unanswered()
    client.post("/api/conversations/a/7/resolve", json={"resolved": True, "message_id": "1"}, headers=AUTH)
    assert ("a", "7") not in unanswered()
    media = client.get("/api/conversations?filter=media", headers=AUTH).json()
    assert [(r["bot_id"], r["user_id"]) for r in media] == [("a", "8")]


def test_broadcast_preview_create_list_cancel(client, db):
    seed(db)
    db.execute("INSERT INTO tags (user_id, tag) VALUES ('8','VIP')")
    body = {"bot": "a", "audience": {"kind": "all"}}
    assert client.post("/api/broadcasts/preview", json=body, headers=AUTH).json()["count"] == 2  # 9 has blocked the bot
    assert client.post("/api/broadcasts/preview", json={"bot": "a", "audience": {"kind": "tag", "tag": "VIP"}}, headers=AUTH).json()["count"] == 1
    assert client.post("/api/broadcasts/preview", json={"bot": "a", "audience": {"kind": "active", "days": 1}}, headers=AUTH).json()["count"] == 2
    assert client.post("/api/broadcasts/preview", json={"bot": "a", "audience": {"kind": "users", "user_ids": ["8", "9"]}}, headers=AUTH).json()["count"] == 1
    preview = client.post("/api/broadcasts/preview", json=body, headers=AUTH).json()
    data = {**body, "text": "Aksiya!", "request_id": "campaign-request-1", "audience_version": preview["audience_version"]}
    created = client.post("/api/broadcasts", json=data, headers=AUTH).json()
    assert created["total"] == 2
    assert client.post("/api/broadcasts", json=data, headers=AUTH).json() == created
    assert client.post("/api/broadcasts", json={**data, "text": "other"}, headers=AUTH).status_code == 409
    assert db.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM outbox WHERE campaign_id=?", (created["id"],)).fetchone()[0] == 2
    listed = client.get("/api/broadcasts", headers=AUTH).json()[0]
    assert (listed["queued"], listed["sent"], listed["status"], listed["bot_name"]) == (2, 0, "running", "Do'kon")
    client.post(f"/api/broadcasts/{created['id']}/cancel", headers=AUTH)
    listed = client.get("/api/broadcasts", headers=AUTH).json()[0]
    assert (listed["queued"], listed["cancelled_count"], listed["status"]) == (0, 2, "cancelled")


def test_changed_recipients_with_same_count_need_a_new_preview(client, db):
    seed(db)
    body = {"bot": "a", "audience": {"kind": "all"}}
    def preview():
        return client.post("/api/broadcasts/preview", json=body, headers=AUTH).json()
    first = preview()
    db.execute("UPDATE users SET blocked_at=CASE WHEN user_id='7' THEN CURRENT_TIMESTAMP ELSE NULL END WHERE bot_id='a'")
    second = preview()
    assert first["count"] == second["count"] == 2
    assert first["audience_version"] != second["audience_version"]
    data = {**body, "text": "hello", "request_id": "campaign-request-2"}
    assert client.post("/api/broadcasts", json=data, headers=AUTH).status_code == 422
    data["audience_version"] = first["audience_version"]
    assert client.post("/api/broadcasts", json=data, headers=AUTH).status_code == 409
    assert db.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    data["audience_version"] = second["audience_version"]
    assert client.post("/api/broadcasts", json=data, headers=AUTH).status_code == 201
    assert db.execute("SELECT user_id FROM outbox ORDER BY id").fetchall() == [("8",), ("9",)]


def test_empty_broadcast_is_refused(client, db):
    seed(db)
    body = {"bot": "a", "audience": {"kind": "tag", "tag": "yo'q"}}
    preview = client.post("/api/broadcasts/preview", json=body, headers=AUTH).json()
    data = {**body, "text": "x", "request_id": "campaign-request-3", "audience_version": preview["audience_version"]}
    r = client.post("/api/broadcasts", json=data, headers=AUTH)
    assert r.status_code == 400


def test_events_filter_by_direction_and_text(client, db):
    seed(db)
    db.execute("INSERT INTO messages (bot_id, user_id, chat_id, message_id, text, direction, sender, received_at) VALUES ('a','7','7','5','javob','out','bot', strftime('%Y-%m-%dT%H:%M:%S+00:00','now'))")
    assert {r["kind"] for r in client.get("/api/events?dir=out", headers=AUTH).json()} == {"bot_reply"}
    assert [r["text"] for r in client.get("/api/events?q=salo", headers=AUTH).json()] == ["salom"]


def test_overview_scope_latency_and_unanswered(client, db):
    seed(db)
    o = client.get("/api/overview?bot=a", headers=AUTH).json()
    assert [b["id"] for b in o["bots"]] == ["a"] and o["totals"]["messages"] == 3
    assert 1 <= o["totals"]["latency_median"] <= 3
    assert o["totals"]["unanswered"] == 3
    assert 1 <= o["bots"][0]["latency_median"] <= 3


def test_health_reports_interval_flood_waits_and_log(client, db):
    seed(db)
    db.execute("INSERT INTO bot_events (bot_id, kind, detail) VALUES ('a','connected','ok'), ('a','flood_wait','12 s')")
    h = client.get("/api/bots/a/health", headers=AUTH).json()
    assert h["flood_waits"] == 1 and "interval" in h and "latency_p95" in h
    log = client.get("/api/bots/a/log", headers=AUTH).json()
    assert [e["kind"] for e in log] == ["flood_wait", "connected"]


def test_stale_conversations_do_not_count_as_unanswered(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc, status) VALUES ('z', 'Eski', 'x', 'stopped')")
    db.execute("INSERT INTO users (bot_id, user_id, first_name) VALUES ('z', '50', 'Qadimgi')")
    db.execute("""INSERT INTO messages (bot_id, user_id, chat_id, message_id, text, direction, received_at)
                  VALUES ('z', '50', '50', '1', 'salom', 'in', datetime('now', '-30 days'))""")
    db.commit()
    rows = client.get("/api/conversations?bot=z&filter=unanswered", headers=AUTH).json()
    assert rows == []
    assert client.get("/api/overview?bot=z", headers=AUTH).json()["totals"]["unanswered"] == 0


def test_reply_time_is_median_of_same_day_replies(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc, status) VALUES ('r', 'Javob', 'x', 'running')")
    db.execute("INSERT INTO users (bot_id, user_id, first_name) VALUES ('r', '60', 'Sardor')")
    rows = [("1", "in", "-10 days"), ("2", "out", "-10 days", "+40 seconds"),
            ("3", "in", "-5 days"), ("4", "out", "-5 days", "+20 seconds"),
            ("5", "in", "-4 days"), ("6", "out", "-1 days")]
    for row in rows:
        mid, direction, day = row[:3]
        shift = row[3] if len(row) > 3 else "+0 seconds"
        db.execute("""INSERT INTO messages (bot_id, user_id, chat_id, message_id, text, direction, received_at)
                      VALUES ('r', '60', '60', ?, 't', ?, datetime('now', ?, ?))""", (mid, direction, day, shift))
    db.commit()
    assert client.get("/api/users/60", headers=AUTH).json()["reply_seconds"] == 30
