import json

import pytest

import archive_stats

AUTH = {"Authorization": "Bearer k"}


def seed(db):
    db.execute("""INSERT INTO bots(id,name,token_enc) VALUES ('a','One','x'),('b','Two','x'),('c','Empty','x')""")
    db.execute("INSERT INTO users(bot_id,user_id) VALUES ('a','7'),('a','8'),('b','7')")
    rows = [('a', '7', '2', 'in', 'MessageMediaDocument', '{"type":"voice"}'),
            ('b', '7', '2', 'out', 'MessageMediaPhoto', None),
            ('a', '8', '2', 'out', 'MessageMediaDocument', '{"type":"document"}'),
            ('a', '7', '10', 'in', 'MessageMediaDocument', '{"type":"video_note"}'),
            ('a', '7', '15', None, None, None),
            ('a', '7', '17', 'in', 'service', '{"type":"service"}')]
    db.executemany("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,direction,media_type,media_json)
                      VALUES (?,?,?, ?,?,?,?)""", [(b, u, u, mid, direction, typ, info) for b, u, mid, direction, typ, info in rows])
    db.execute("UPDATE messages SET media_loaded_at=CURRENT_TIMESTAMP WHERE message_id='10'")


def test_statistics_are_manual_shared_and_keep_last_complete_result(client, db, monkeypatch):
    seed(db)
    def saved():
        return client.get("/api/statistics", headers=AUTH).json()["snapshot"]
    assert saved() is None
    assert client.post("/api/statistics/refresh").status_code == 401
    size_before = db.execute("PRAGMA page_size").fetchone()[0] * db.execute("PRAGMA page_count").fetchone()[0]
    report = client.post("/api/statistics/refresh", headers=AUTH).json()["snapshot"]
    assert report["totals"] == dict(bots=3, running=0, users=2, contacts=3, messages=6, incoming=3, outgoing=2,
                                    files=4, loaded_files=1, pending_details=1, updates=0, gaps=0)
    assert report["bots"][0]["id"] == "c" and report["bots"][0]["messages"] == 0
    assert report["database_bytes"] == size_before
    assert {t["name"] for t in report["tables"]} == {r[0] for r in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
    db.execute("INSERT INTO users(bot_id,user_id) VALUES ('b','9')")
    assert saved() == report
    with monkeypatch.context() as patch:
        def fail(store):
            raise RuntimeError("interrupted read")
        patch.setattr(archive_stats, "calculate", fail)
        assert saved() == report
        with pytest.raises(RuntimeError, match="interrupted read"):
            client.post("/api/statistics/refresh", headers=AUTH)
        assert saved() == report
    refreshed = client.post("/api/statistics/refresh", headers=AUTH).json()["snapshot"]
    assert refreshed["totals"]["users"] == 3 and saved() == refreshed


def test_media_library_filters_paging_and_exact_chat_target(client, db):
    seed(db)
    def get(query):
        return client.get("/api/media?" + query, headers=AUTH).json()
    assert client.get("/api/media").status_code == 401
    page = get("limit=2")
    assert len(page["items"]) == 2 and page["next_before"] == page["items"][-1]["id"]
    db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,media_type) VALUES ('a','8','8','25','MessageMediaPhoto')""")
    rest = get("limit=2&before=" + str(page["next_before"]))
    assert len(rest["items"]) == 2 and rest["next_before"] is None
    assert len({r["id"] for r in page["items"] + rest["items"]}) == 4
    assert [r["user_id"] for r in get("kind=document")["items"]] == ["8"]
    assert [r["message_id"] for r in get("bot=a&kind=audio")["items"]] == ["2"]
    assert [r["message_id"] for r in get("kind=video&loaded=true")["items"]] == ["10"]
    assert [r["bot_id"] for r in get("bot=b&kind=pending")["items"]] == ["b"]
    assert get("bot=c")["items"] == []
    assert client.get("/api/media?kind=nope", headers=AUTH).status_code == 422
    for i in range(20, 200):
        db.execute("INSERT INTO messages(bot_id,user_id,chat_id,message_id) VALUES ('a','7','7',?)", (str(i),))
    path = "/api/bots/a/messages?userId=7&limit=5&around=10"
    window = client.get(path, headers=AUTH).json()
    assert [r["message_id"] for r in window] == ["17","15","10","2"]
    assert all(r["user_id"] == "7" for r in window)
    assert json.loads(window[2]["media_json"])["type"] == "video_note"
    assert client.get(path + "&before=10", headers=AUTH).json()[0]["message_id"] == "2"
    assert client.get(path.replace("userId=7","userId=8"), headers=AUTH).status_code == 404
    assert client.get("/api/bots/a/messages?around=10", headers=AUTH).status_code == 422
