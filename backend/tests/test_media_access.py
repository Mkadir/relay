import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from telethon import errors, types

import app
from history_control import Deferred, HistoryControl
from media_access import MediaReferences
from message_sync import pull_once
from tests.tl import NOW, FakeClient, diff, msg, state


def file_message(mid, mime="image/jpeg", *, size=40):
    message = msg(mid, 7, text="")
    if mime == "image/jpeg":
        message.media = types.MessageMediaPhoto(photo=types.Photo(
            id=mid, access_hash=0, file_reference=b"ref", date=NOW, dc_id=2,
            sizes=[types.PhotoSize(type="y", w=10, h=10, size=size)]))
    else:
        message.media = types.MessageMediaDocument(document=types.Document(
            id=mid, access_hash=0, file_reference=b"ref", date=NOW, dc_id=2,
            size=size, mime_type=mime, attributes=[]))
    return message


class Telegram(FakeClient):
    def is_connected(self):
        return True

    async def download_media(self, media, *, file, thumb):
        assert file is bytes
        if isinstance(media, types.MessageMediaPhoto):
            return b"\xff\xd8\xffjpeg"
        assert isinstance(media, types.MessageMediaDocument)
        return b"file"


@pytest.fixture
def panel(store, monkeypatch):
    store.write("INSERT INTO bots (id, name, token_enc) VALUES ('b','n','x')")
    listeners = SimpleNamespace(clients={}, controls={})
    monkeypatch.setattr(app.app.state, "store", store, raising=False)
    monkeypatch.setattr(app.app.state, "listeners", listeners, raising=False)
    return listeners


@pytest.mark.parametrize("adaptive", [True, False])
async def test_new_files_open_during_history_flood_without_message_rpc(panel, store, writer, adaptive):
    formats = ["image/jpeg", "video/mp4", "audio/ogg", "audio/mpeg"]
    files = [file_message(i, mime) for i, mime in enumerate(formats, 1)]
    control = panel.controls["b"] = HistoryControl(retry_in=30, adaptive=adaptive)
    client = panel.clients["b"] = Telegram([state(10), diff(files, pts=14)])
    # Neither live sync nor a cached preview should queue behind a history RPC.
    async with control.lock:
        await asyncio.wait_for(pull_once(client, store, writer, "b", control=control), 2)
        for i, mime in enumerate(formats, 1):
            result = await asyncio.wait_for(app.media_file("b", i), 2)
            assert result.headers["content-type"] == mime
            assert result.headers["x-media-source"] == "live"
    assert len(client.requests) == 2 and control.downloads == 0
    assert store.one("SELECT pts FROM cursors")[0] == 14
    assert store.one("SELECT count(*) FROM messages")[0] == 4
    assert HistoryControl().media.get(1) is None


async def test_failed_live_write_does_not_publish_references(store):
    store.write("INSERT INTO cursors(bot_id,scope,pts,qts,date) VALUES ('b','common',10,0,0)")
    client = Telegram([diff([file_message(11)], pts=11)])
    control = HistoryControl()

    async def submit(operation):
        if operation.__name__ == "checkpoint":
            return operation(store.db)
        raise RuntimeError("transaction failed")

    with pytest.raises(RuntimeError, match="transaction failed"):
        await pull_once(client, store, SimpleNamespace(submit=submit), "b", control=control)
    assert control.media.get(11) is None
    assert store.one("SELECT pts FROM cursors")[0] == 10


def test_cache_bounds_expiry_and_telegram_edits():
    now = 0
    refs = MediaReferences(lambda: now, capacity=1, ttl=60)
    refs.committed([file_message(1), file_message(2)], [])
    refs.remember(file_message(3), live=False)
    refs.remember(file_message(4), live=False)
    assert refs.get(1) is refs.get(3) is None
    assert refs.get(2) and refs.get(4)
    edit = file_message(2, "video/mp4")
    refs.committed([], [types.UpdateEditMessage(edit, 3, 1), types.UpdateDeleteMessages([4], 4, 1)])
    assert refs.get(2) is edit.media and refs.get(4) is None
    now = 60
    assert refs.get(2) is None
    ephemeral = file_message(5)
    ephemeral.media.ttl_seconds = 5
    group = file_message(6)
    group.peer_id = types.PeerChannel(7)
    refs.committed([ephemeral, group], [])
    assert refs.get(5) is refs.get(6) is None


async def test_preview_batch_maps_ids_and_shares_one_request(panel):
    panel.controls["b"] = HistoryControl()
    client = panel.clients["b"] = Telegram([SimpleNamespace(messages=[
        file_message(2, "video/mp4"), file_message(1), types.MessageEmpty(3, peer_id=None)])])
    results = await asyncio.gather(*(app.media_file("b", i) for i in (1, 2, 1, 3)), return_exceptions=True)
    assert [r.headers["content-type"] for r in results[:3]] == ["image/jpeg", "video/mp4", "image/jpeg"]
    assert isinstance(results[3], HTTPException) and results[3].status_code == 404
    assert [[item.id for item in r.id] for r in client.requests] == [[1, 2, 3]]


async def test_expired_reference_refreshes_once_and_keeps_size_limit(panel):
    class Stale(Telegram):
        async def download_media(self, media, *, file, thumb):
            if media is old.media:
                raise errors.FileReferenceExpiredError(request=None)
            return await super().download_media(media, file=file, thumb=thumb)

    control = panel.controls["b"] = HistoryControl()
    old = file_message(1)
    control.media.committed([old, file_message(2, "video/mp4", size=app.MAX_MEDIA_BYTES + 1)], [])
    client = panel.clients["b"] = Stale([SimpleNamespace(messages=[file_message(1)])])
    assert (await app.media_file("b", 1)).headers["x-media-source"] == "telegram"
    assert (await app.media_file("b", 1)).headers["x-media-source"] == "cache"
    with pytest.raises(HTTPException) as exc:
        await app.media_file("b", 2)
    assert exc.value.status_code == 413 and control.downloads == 0
    assert len(client.requests) == 1


async def test_manual_load_precedes_backfill_and_populates_the_selected_message(panel, store):
    clock = SimpleNamespace(now=1.0)
    control = panel.controls["b"] = HistoryControl(clock=lambda: clock.now)
    control.live_finished("empty", 120, False)
    message = file_message(7)
    message.message = "photo caption"
    entered, finish = asyncio.Event(), asyncio.Event()
    class Slow(Telegram):
        async def __call__(self, request):
            entered.set()
            await finish.wait()
            return await super().__call__(request)

    client = panel.clients["b"] = Slow([SimpleNamespace(messages=[message])])
    store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,media_type)
                   VALUES ('b','7','7','7','MessageMediaPhoto')""")
    control.ready = 15  # Local background pacing.
    first = asyncio.create_task(app.load_attachment("b", 7, "7"))
    await asyncio.wait_for(entered.wait(), 2)
    clock.now += 20
    with pytest.raises(Deferred):
        await asyncio.wait_for(control.request("history", lambda: pytest.fail("history overtook the preview")), 2)
    duplicate = asyncio.create_task(app.load_attachment("b", 7, "7"))
    # Wait until the second HTTP handler is also waiting for the same lookup.
    async def both_waiting():
        while control.downloads < 2:
            await asyncio.sleep(.001)
    try:
        await asyncio.wait_for(both_waiting(), 2)
    finally:
        finish.set()
    one, two = await asyncio.gather(first, duplicate)
    assert one == two and one["text"] == "photo caption" and json.loads(one["media_json"])["type"] == "photo"
    assert await app.load_attachment("b", 7, "7") == one
    assert store.one("SELECT media_loaded_at FROM messages")[0] is None
    await app.media_file("b", 7, thumb=True)
    assert store.one("SELECT media_loaded_at FROM messages")[0] is None
    assert (await app.media_file("b", 7)).headers["x-media-source"] == "cache"
    assert store.one("SELECT media_loaded_at FROM messages")[0] is not None
    assert len(client.requests) == 1


async def test_manual_load_honors_real_wait_and_checks_peer_and_missing_replies(panel, store):
    control = panel.controls["b"] = HistoryControl(retry_in=20, clock=lambda: 1)
    wrong = file_message(4)
    wrong.peer_id = types.PeerUser(8)
    client = panel.clients["b"] = Telegram([SimpleNamespace(messages=[]), SimpleNamespace(messages=[wrong]),
                                            SimpleNamespace(messages=[types.MessageEmpty(id=4, peer_id=None)])])
    store.write("""INSERT INTO messages(bot_id,user_id,chat_id,message_id,text,media_type,media_json)
                   VALUES ('b','7','7','4','saved','MessageMediaPhoto','legacy')""")
    with pytest.raises(HTTPException) as wait:
        await app.load_attachment("b", 4, "7")
    assert wait.value.status_code == 429 and wait.value.headers["Retry-After"] == "20"
    assert not client.requests
    with pytest.raises(HTTPException) as missing:
        await app.load_attachment("b", 4, "9")
    assert missing.value.status_code == 404 and not client.requests
    control.flood_until = 1
    for code in (502, 404):
        with pytest.raises(HTTPException) as exc:
            await app.load_attachment("b", 4, "7")
        assert exc.value.status_code == code
        assert store.one("SELECT media_json FROM messages")[0] == "legacy"
    result = await app.load_attachment("b", 4, "7")
    assert result["text"] == "saved" and json.loads(result["media_json"])["type"] == "unavailable"
