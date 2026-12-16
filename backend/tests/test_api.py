AUTH = {"Authorization": "Bearer k"}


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
    r = client.post("/api/bots/b/send", json={"userId": "7", "text": "salom"}, headers=AUTH)
    assert r.status_code == 200 and r.json()["queued"] is True
    assert db.execute("SELECT user_id, text, status FROM outbox").fetchone() == ("7", "salom", "queued")


def test_send_needs_a_connected_bot(client, db):
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    db.execute("INSERT INTO users (bot_id, user_id, access_hash) VALUES ('b','7','1')")
    assert client.post("/api/bots/b/send", json={"userId": "7", "text": "x"}, headers=AUTH).status_code == 409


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
    db.execute("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    backend.app.state.listeners.clients["b"] = MediaTelegram()
    r = client.get("/api/bots/b/media/31", headers=AUTH)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content.startswith(b"\xff\xd8")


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
