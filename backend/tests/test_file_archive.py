import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from telethon import types

import file_archive
from file_archive import FileArchive, archive_path
from history_control import HistoryControl
from tests.test_media_access import file_message


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_MEDIA_DIR", str(tmp_path / "files"))
    monkeypatch.setenv("RELAY_MEDIA_MIN_FREE_GIB", "0")
    return FileArchive()


class Telegram:
    def __init__(self, message, data=b"abcd"):
        self.message, self.data = message, data
        self.downloads = self.lookups = 0

    async def __call__(self, request):
        self.lookups += 1
        return SimpleNamespace(messages=[self.message])

    async def download_media(self, media, *, file, thumb, progress_callback):
        self.downloads += 1
        file.write(self.data)
        progress_callback(len(self.data), len(self.data))
        return file


def seed(store, *, old=False, out=False, mime="application/zip", size=4):
    m = file_message(81, mime, size=size)
    m.date = datetime.now(timezone.utc) - timedelta(days=5 if old else 0)
    m.out = out
    with store.db:
        store.private_message("b", "7", None, None, m)
    return m


def available():
    c = HistoryControl()
    c.live_finished("empty", 30, False)
    return c


@pytest.mark.parametrize("mime", ["application/zip", "image/jpeg", "video/mp4", "audio/ogg", "unknown/binary"])
async def test_live_archive_and_idempotent_restart(store, archive, mime):
    m = seed(store, mime=mime)
    c = available()
    c.media.remember(m, live=True)
    t = Telegram(m)
    await archive.step(t, store, "b", c, True)
    row = store.one("SELECT * FROM messages")
    assert row["archive_mime"] == mime and row["media_loaded_at"]
    assert archive_path(archive.root, row).read_bytes() == b"abcd"
    assert archive.next_file(store, "b", True) is None
    # Simulate the process stopping after atomic rename but before the UPDATE.
    store.write("UPDATE messages SET archive_mime=NULL,archive_retry_at=0")
    await FileArchive().step(t, store, "b", c, True)
    assert (t.downloads, t.lookups) == (1, 0)
    assert store.one("SELECT archive_mime FROM messages")[0] == mime


async def test_backlog_checks_owner_and_skips_temporary_media(store, archive):
    m = seed(store, old=True)
    assert not archive.next_file(store, "b", True)
    for mode in ("foreign", "temporary", "deleted", "normal"):
        t = Telegram(m)
        m.peer_id = types.PeerUser(8 if mode == "foreign" else 7)
        m.ttl_period = 60 if mode == "temporary" else None
        if mode == "deleted":
            t.message = types.MessageEmpty(m.id, peer_id=None)
        store.write("UPDATE messages SET archive_retry_at=0,media_json=NULL")
        await archive.step(t, store, "b", available(), False)
        row = store.one("SELECT * FROM messages")
        assert t.lookups == 1 and t.downloads == int(mode == "normal")
        assert row["archive_retry_at"] is None
        assert bool(row["archive_mime"]) == (mode == "normal")
        assert bool(row["media_json"]) == (mode == "normal")


async def test_low_disk_and_partial_download_preserve_retry(store, archive, monkeypatch):
    m = seed(store)
    c = available()
    c.media.remember(m, live=True)
    t = Telegram(m, b"x")
    monkeypatch.setattr(file_archive.shutil, "disk_usage", lambda _: SimpleNamespace(free=2))
    await archive.step(t, store, "b", c, True)
    assert t.downloads == 0
    monkeypatch.setattr(file_archive.shutil, "disk_usage", lambda _: SimpleNamespace(free=100))
    store.write("UPDATE messages SET archive_retry_at=0")
    await archive.step(t, store, "b", c, True)
    row = store.one("SELECT * FROM messages")
    assert row["archive_retry_at"] > 0 and not row["archive_mime"]
    assert not archive_path(archive.root, row).exists()
    assert not list(archive.root.rglob("*.part"))


async def test_outgoing_attachments_and_other_bots_stay_out_of_queue(store, archive):
    seed(store, out=True)
    assert not archive.next_file(store, "b", True)
    store.write("UPDATE messages SET direction='in'")
    assert not archive.next_file(store, "other", True)
    store.write("UPDATE messages SET received_at=NULL")
    assert archive.next_file(store, "b", False) and not archive.next_file(store, "b", True)


async def test_large_incoming_document_can_download_while_history_slot_is_busy(store, archive):
    length = 51 * 1024**2
    m = seed(store, size=length)
    c = available()
    c.media.remember(m, live=True)
    class Large(Telegram):
        async def download_media(self, media, *, file, **kwargs):
            file.seek(length - 1)
            file.write(b"x")
            return file
    scheduler = archive.scheduler
    assert await scheduler.acquire("b", False, {"media_json": None})
    live = asyncio.create_task(archive.run(Large(m), store, "b", c, True))
    try:
        async with asyncio.timeout(5):
            while not store.one("SELECT archive_mime FROM messages")[0]:
                await asyncio.sleep(.01)
    finally:
        live.cancel()
        await asyncio.gather(live, return_exceptions=True)
        scheduler.release("b")
    row = store.one("SELECT * FROM messages")
    assert row["archive_mime"] and archive_path(archive.root, row).stat().st_size == length


async def test_cancelled_download_leaves_no_partial_or_success_marker(store, archive):
    m = seed(store)
    c = available()
    c.media.remember(m, live=True)
    started = asyncio.Event()
    class Interrupted(Telegram):
        async def download_media(self, media, *, file, **kwargs):
            file.write(b"x")
            started.set()
            await asyncio.Event().wait()
    t = asyncio.create_task(archive.step(Interrupted(m), store, "b", c, True))
    await asyncio.wait_for(started.wait(), 2)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert store.one("SELECT archive_mime FROM messages")[0] is None
    assert not any(p.is_file() for p in archive.root.rglob("*"))


def test_archived_file_served_with_bot_offline(client, db, archive):
    auth = {"Authorization": "Bearer k"}
    db.execute("INSERT INTO bots(id,name,token_enc) VALUES ('b','Bot','x')")
    db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,direction,media_type,archive_mime)
                  VALUES ('b','7','7','13','in','MessageMediaDocument','application/zip')""")
    row_id = db.execute("SELECT id FROM messages").fetchone()[0]
    path = archive_path(archive.root, dict(bot_id="b",user_id="7",message_id="13",id=row_id))
    path.parent.mkdir(parents=True)
    path.write_bytes(b"PK12")
    url = "/api/bots/b/media/13"
    assert client.get(url+"?userId=7").status_code == 401
    r = client.get(url+"?userId=7", headers=auth)
    assert r.content == b"PK12" and r.headers["x-media-source"] == "archive"
    assert client.get(url+"?userId=8", headers=auth).status_code == 409
    path.unlink()
    assert client.get(url+"?userId=7", headers=auth).status_code == 409
    assert db.execute("SELECT archive_mime,archive_retry_at FROM messages").fetchone() == (None,0)


async def test_resume_only_complete_document_blocks(store, archive):
    from contextlib import asynccontextmanager
    block = b"a" * (512 * 1024)
    m = seed(store, size=len(block)+4)
    c = available()
    c.media.remember(m, live=True)
    offsets = []

    class Interrupted(Telegram):
        @asynccontextmanager
        async def iter_download(self, document, *, offset, **kwargs):
            offsets.append(offset)
            async def chunks():
                if not offset:
                    yield block
                    raise OSError("disconnect")
                yield b"last"
            yield chunks()

    await archive.step(Interrupted(m), store, "b", c, True)
    assert store.one("SELECT archive_attempts FROM messages")[0] == 1
    store.write("UPDATE messages SET archive_retry_at=0")
    await FileArchive(store).step(Interrupted(m), store, "b", c, True)
    assert offsets == [0, len(block)]
    row = store.one("SELECT * FROM messages")
    assert archive_path(archive.root, row).read_bytes() == block + b"last"
    assert not list(archive.root.rglob("*.part"))


async def test_fifo_parallelism_and_deduplication(store, archive):
    c = available()
    messages = [file_message(i, "application/zip", size=4) for i in range(81, 85)]
    for m in messages:
        m.date = datetime.now(timezone.utc)
        store.private_message("b", "7", None, None, m)
        c.media.remember(m, live=True)
    store.db.commit()
    order = []
    release = asyncio.Event()
    class Parallel(Telegram):
        async def download_media(self, media, **kwargs):
            order.append(media.document.id)
            await release.wait()
            return await super().download_media(media, **kwargs)
    task = asyncio.create_task(archive.run(Parallel(messages[0]), store, "b", c, True))
    try:
        async with asyncio.timeout(5):
            while len(order) < 2:
                await asyncio.sleep(.01)
            assert order == [81, 82]
            release.set()
            while store.one("SELECT COUNT(*) FROM messages WHERE archive_mime IS NULL")[0]:
                await asyncio.sleep(.01)
        paths = [archive_path(archive.root, r) for r in store.all("SELECT * FROM messages")]
        assert len(order) == 4 and all(p.samefile(paths[0]) for p in paths)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert not archive.scheduler.active


def test_download_admin(client, db):
    auth = {"Authorization": "Bearer k"}
    db.execute("INSERT INTO bots(id,name,token_enc) VALUES ('b','Bot','x')")
    db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,direction,media_type)
                  VALUES ('b','7','7','13','in','MessageMediaDocument')""")
    url = "/api/downloads"
    assert client.get(url).status_code == 401
    assert client.post(url+"/settings", headers=auth, json={"limit": -1}).status_code == 422
    assert client.post(url+"/settings?bot=b", headers=auth, json={"paused": True}).is_success
    data = client.get(url+"?bot=b", headers=auth).json()
    assert data["policy"]["paused"] and data["counts"] == {"b": 1}
    assert not data["globalPaused"]
    item = data["queue"][0]
    assert client.post(f"{url}/{item['id']}/promote", headers=auth).is_success
    assert db.execute("SELECT archive_priority FROM messages").fetchone()[0] == 1


def test_adaptive_capacity_and_weighted_selection(monkeypatch):
    import downloads
    scheduler = downloads.Scheduler()
    monkeypatch.setattr(downloads.psutil, "cpu_percent", lambda: 5)
    monkeypatch.setattr(downloads.psutil, "virtual_memory", lambda: SimpleNamespace(percent=35))
    scheduler.running["b"] = 2
    scheduler.total = 5000000
    scheduler.sampled -= 6
    scheduler.sample()
    assert scheduler.capacity == 3
    scheduler.pressure = True
    scheduler.sampled -= 6
    scheduler.sample()
    assert scheduler.capacity == 1
    scheduler.running.clear()
    scheduler.policies["b"] = downloads.Policy(weight=4)
    now = downloads.time.monotonic()
    scheduler.pending = {("a", True): (1, now), ("b", True): (1, now)}
    assert scheduler.winner() == ("b", True)
    scheduler.pending["a", True] = (1, now - 60)
    assert scheduler.winner() == ("a", True)


async def test_policy_survives_restart_and_filters_before_transfer(store, archive):
    from downloads import Policy
    m = seed(store)
    store.write("INSERT INTO settings(key,value) VALUES(?,?)", "downloads:b",
                Policy(excluded=["document"], weight=3).model_dump_json())
    restarted = FileArchive(store)
    assert restarted.scheduler.policy("b").weight == 3
    client = Telegram(m)
    await restarted.step(client, store, "b", available(), True)
    assert client.downloads == 0
    assert store.one("SELECT archive_error FROM messages")[0] == "Filtered"
    assert restarted.next_file(store, "b", True) is None


def test_relaxing_download_policy_requeues_only_filtered_items(client, db):
    auth = {"Authorization": "Bearer k"}
    db.execute("INSERT INTO bots(id,name,token_enc) VALUES ('b','Bot','x')")
    url = "/api/downloads/settings?bot=b"
    assert client.post(url, headers=auth, json={"max_mib": 1}).is_success
    for mid, error in enumerate(("Filtered", "Unavailable"), start=1):
        db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,direction,media_type,
            archive_error,archive_retry_at) VALUES ('b','7','7',?,'in','MessageMediaDocument',?,NULL)""", (mid,error))
    assert client.post(url, headers=auth, json={"max_mib": 0}).is_success
    assert db.execute("SELECT archive_retry_at FROM messages ORDER BY id").fetchall() == [(0,), (None,)]


@pytest.mark.parametrize("action", ["pause", "cancel"])
async def test_control_active_document(store, archive, action):
    from contextlib import asynccontextmanager
    block = b"x" * (512 * 1024)
    m = seed(store, size=len(block)+4)
    c = available()
    c.media.remember(m, live=True)
    started = asyncio.Event()
    offsets = []

    class Stream(Telegram):
        @asynccontextmanager
        async def iter_download(self, document, *, offset, **kwargs):
            offsets.append(offset)
            async def chunks():
                if not offset:
                    yield block
                    started.set()
                    await asyncio.Event().wait()
                yield b"last"
            yield chunks()

    row = archive.next_file(store, "b", True)
    job = asyncio.create_task(archive.step(Stream(m), store, "b", c, True))
    await asyncio.wait_for(started.wait(), 2)
    assert await archive.control_file(store, row["id"], action)
    await asyncio.gather(job, return_exceptions=True)
    assert not archive.scheduler.active
    assert not archive.reserved
    restarted = FileArchive(store)
    assert restarted.next_file(store, "b", True) is None
    assert not archive_path(archive.root, row).exists()
    if action == "cancel":
        assert not list(archive.root.rglob("*.part"))
        assert not await restarted.control_file(store, row["id"], "resume")
    else:
        assert await restarted.control_file(store, row["id"], "resume")
        await restarted.step(Stream(m), store, "b", c, True)
        assert offsets == [0, len(block)]
        assert archive_path(archive.root, row).read_bytes() == block + b"last"
        assert not await restarted.control_file(store, row["id"], "cancel")


def test_control_queued_download(client, db):
    auth = {"Authorization": "Bearer k"}
    db.execute("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,direction,media_type)
                  VALUES ('b','7','7','13','in','MessageMediaDocument'),
                         ('b','7','7','14','in','MessageMediaDocument'),
                         ('b','7','7','15','out','MessageMediaDocument')""")
    url = "/api/downloads"
    assert client.post(url+"/1/pause").status_code == 401
    assert client.post(url+"/3/cancel", headers=auth).status_code == 409
    assert client.post(url+"/1/pause", headers=auth).is_success
    data = client.get(url, headers=auth).json()
    assert [item["id"] for item in data["paused"]] == [1]
    assert [item["id"] for item in data["queue"]] == [2]
    assert client.post(url+"/1/resume", headers=auth).is_success
    assert client.post(url+"/1/pause", headers=auth).is_success
    assert client.post(url+"/1/cancel", headers=auth).is_success
    assert client.post(url+"/1/resume", headers=auth).status_code == 409
    assert client.post(url+"/1/promote", headers=auth).status_code == 409
    assert not client.get(url, headers=auth).json()["paused"]
    assert db.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3
