AUTH = {"Authorization": "Bearer k"}


def test_history_exposes_progress_and_server_relative_wait(client, db):
    import time

    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    db.execute("""INSERT INTO history_restore(bot_id, upper_id, next_id, state, skipped_ids, skipped_batches,
                  wait_count, wait_seconds, last_wait_seconds, last_request_ms, retry_at)
                  VALUES ('b',900,500,'running',399,1,2,58,30,135,?)""", (time.time() + 30,))
    row = client.get("/api/bots/b/history", headers=AUTH).json()
    assert (row["skipped_ids"], row["skipped_batches"], row["last_request_ms"]) == (399, 1, 135)
    assert (row["wait_count"], row["wait_seconds"], row["last_wait_seconds"]) == (2, 58, 30)
    assert 25 < row["retry_in"] <= 30


def test_gaps_endpoint(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    db.execute("INSERT INTO gaps(bot_id, scope, from_pts, to_pts, reason) VALUES ('b','common',1,9,'DifferenceTooLong')")
    r = client.get("/api/bots/b/gaps", headers=AUTH)
    assert r.status_code == 200 and r.json()[0]["to_pts"] == 9


def test_updates_includes_payload_json(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    db.execute("INSERT INTO updates(bot_id, kind, payload, payload_json) VALUES ('b','K',x'00','{}')")
    row = client.get("/api/bots/b/updates", headers=AUTH).json()[0]
    assert set(row) == {"id", "kind", "received_at", "payload_json"}


class FakeTelegram:
    def is_connected(self):
        return True

    async def send_message(self, peer, text, parse_mode=None):
        from tests.tl import msg
        return msg(55, 7, text, out=True)


def connect_bot(db):
    import app as backend
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    db.execute("INSERT INTO users (bot_id, user_id, access_hash) VALUES ('b','7','123')")
    backend.app.state.listeners.clients["b"] = FakeTelegram()


def test_send_goes_through_the_outbox(client, db, monkeypatch):
    import app as backend
    connect_bot(db)
    monkeypatch.setattr(backend, "SEND_WAIT", 0.05)
    data = {"userId": "7", "text": "salom", "request_id": "direct-message-001"}
    def send(**changes):
        return client.post("/api/bots/b/send", json={**data, **changes}, headers=AUTH)

    r = send()
    assert r.status_code == 200 and r.json()["queued"] is True
    assert send().json() == r.json()
    assert send(text="other").status_code == 409
    assert send(request_id="").status_code == 422
    assert db.execute("SELECT user_id, text, status FROM outbox").fetchone() == ("7", "salom", "queued")
    assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 1
    assert r.json()["outboxId"] not in backend.outbox._waiters
    db.execute("UPDATE outbox SET status='sent', message_id=42")
    assert send(request_id="direct-message-002").status_code == 200
    backend.app.state.listeners.clients.clear()
    assert send().json() == {"ok": True, "messageId": "42"}
    db.execute("UPDATE outbox SET status='failed', error='Flood'")
    assert send().status_code == 502
    assert db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 2


def test_send_needs_a_connected_bot(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    db.execute("INSERT INTO users (bot_id, user_id, access_hash) VALUES ('b','7','1')")
    data = {"userId": "7", "text": "x", "request_id": "direct-message-003"}
    assert client.post("/api/bots/b/send", json=data, headers=AUTH).status_code == 409


class MediaTelegram:
    def is_connected(self):
        return True

    async def __call__(self, request):
        from telethon.tl import types
        from tests.tl import NOW
        photo = types.Photo(id=1, access_hash=0, file_reference=b"", date=NOW, dc_id=2,
                            sizes=[types.PhotoSize(type="y", w=10, h=10, size=4)])
        m = types.Message(id=31, peer_id=types.PeerUser(7), date=NOW, message="", media=types.MessageMediaPhoto(photo=photo))
        return types.messages.Messages(messages=[m], topics=[], chats=[], users=[])

    async def download_media(self, message, file=None, thumb=None):
        return b"\xff\xd8\xff\xe0jpegdata"


def test_media_file_is_served(client, db):
    import app as backend
    from history_control import HistoryControl
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    backend.app.state.listeners.clients["b"] = MediaTelegram()
    backend.app.state.listeners.controls["b"] = HistoryControl(adaptive=False)
    r = client.get("/api/bots/b/media/31", headers=AUTH)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(b"\xff\xd8")
    assert r.headers["x-media-source"] == "telegram"
    assert client.get("/api/bots/b/media/31", headers=AUTH).headers["x-media-source"] == "cache"
    assert client.get("/api/bots/b/media/32", headers=AUTH).status_code == 404


def test_only_the_selected_bot_shares_media_limits_and_exposes_metrics(client, db):
    import app as backend
    from history_control import HistoryControl

    db.execute("INSERT INTO bots (id,name,token_enc) VALUES ('b','one','x'),('c','two','y')")
    db.execute("""INSERT INTO history_restore(bot_id,upper_id,next_id,state)
                  VALUES ('b',900,500,'running'),('c',800,400,'running')""")
    listeners = backend.app.state.listeners
    listeners.controls["b"] = HistoryControl(retry_in=30, clock=lambda: 10)
    listeners.clients["b"] = MediaTelegram()
    history = client.get("/api/bots/b/history", headers=AUTH).json()
    assert history["adaptive"]["next_request_in"] == 30
    assert "adaptive" not in client.get("/api/bots/c/history", headers=AUTH).json()
    response = client.get("/api/bots/b/media/31", headers=AUTH)
    assert response.status_code == 429 and response.headers["retry-after"] == "30"


def test_media_needs_a_connected_bot(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    assert client.get("/api/bots/b/media/31", headers=AUTH).status_code == 409


def test_bots_in_error_are_started_again_on_startup(db_path, monkeypatch):
    from fastapi.testclient import TestClient

    import app as backend
    from listeners import Listeners
    from store import Store
    s = Store(db_path)
    s.write("""INSERT INTO bots (id, name, token_enc, status, telegram_id) VALUES
               ('e','n','x','error','1'), ('r','n','x','running','2'), ('s','n','x','stopped','3')""")
    s.db.close()
    started = []
    monkeypatch.setattr(Listeners, "start", lambda self, row: started.append(row["id"]))
    with TestClient(backend.app):
        pass
    assert sorted(started) == ["e", "r"]
