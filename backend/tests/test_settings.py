from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer k"}
HASH = "0123456789abcdef0123456789ABCDEF"


def test_nothing_configured_by_default(client):
    r = client.get("/api/settings", headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"telegram": {"api_id": None, "api_hash_hint": None, "source": None}}


def test_settings_need_the_admin_key(client):
    assert client.get("/api/settings").status_code == 401
    assert client.post("/api/settings/telegram", json={"api_id": 1, "api_hash": HASH}).status_code == 401


def test_save_and_read_back(client, db):
    import app as backend
    r = client.post("/api/settings/telegram", json={"api_id": 123456, "api_hash": HASH}, headers=AUTH)
    assert r.status_code == 200
    assert r.json()["telegram"] == {"api_id": 123456, "api_hash_hint": "cdef", "source": "panel"}
    listeners = backend.app.state.listeners
    assert (listeners.api_id, listeners.api_hash) == (123456, HASH.lower())
    stored = dict(db.execute("SELECT key, value FROM settings").fetchall())
    assert stored["telegram_api_id"] == "123456"
    assert HASH.lower() not in stored["telegram_api_hash"]  # shifrlangan
    assert listeners.unseal(stored["telegram_api_hash"]) == HASH.lower()
    # Javob va GET hashni to'liq bermaydi.
    assert HASH.lower() not in client.get("/api/settings", headers=AUTH).text


def test_blank_hash_keeps_the_saved_one(client):
    client.post("/api/settings/telegram", json={"api_id": 1, "api_hash": HASH}, headers=AUTH)
    r = client.post("/api/settings/telegram", json={"api_id": 2, "api_hash": None}, headers=AUTH)
    assert r.status_code == 200 and r.json()["telegram"]["api_id"] == 2
    import app as backend
    assert backend.app.state.listeners.api_hash == HASH.lower()


def test_hash_is_required_the_first_time(client):
    r = client.post("/api/settings/telegram", json={"api_id": 1}, headers=AUTH)
    assert r.status_code == 400


def test_invalid_values_are_rejected(client):
    for body in ({"api_id": 0, "api_hash": HASH}, {"api_id": "abc", "api_hash": HASH},
                 {"api_id": 1, "api_hash": "short"}, {"api_id": 1, "api_hash": "z" * 32}):
        assert client.post("/api/settings/telegram", json=body, headers=AUTH).status_code == 422


def test_failed_bots_are_restarted(client, db, monkeypatch):
    import app as backend
    db.execute("""INSERT INTO bots (id, name, token_enc, status) VALUES
                  ('e','n','x','error'), ('r','n','x','running'), ('s','n','x','stopped')""")
    started = []
    monkeypatch.setattr(backend.app.state.listeners, "start", lambda row: started.append(row["id"]))
    r = client.post("/api/settings/telegram", json={"api_id": 1, "api_hash": HASH}, headers=AUTH)
    assert r.json()["restarted"] == 1 and started == ["e"]


def test_saved_settings_survive_a_restart(db_path):
    import app as backend
    with TestClient(backend.app) as first:
        first.post("/api/settings/telegram", json={"api_id": 77, "api_hash": HASH}, headers=AUTH)
    with TestClient(backend.app) as again:
        assert again.get("/api/settings", headers=AUTH).json()["telegram"]["source"] == "panel"
        assert backend.app.state.listeners.api_id == 77


def test_env_values_are_reported(db_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_API_ID", "42")
    monkeypatch.setenv("TELEGRAM_API_HASH", HASH)
    import app as backend
    with TestClient(backend.app) as c:
        assert c.get("/api/settings", headers=AUTH).json()["telegram"] == {
            "api_id": 42, "api_hash_hint": "CDEF", "source": "env"}
