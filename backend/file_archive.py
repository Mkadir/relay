"""Durable, disk-backed copies of incoming private Telegram attachments."""
import asyncio
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

from telethon import errors, types

from downloads import Scheduler
from history_control import Deferred, FLOODS
from history_restore import history_rpc, request_messages
from media import FILE_TYPES_SQL, file_details

log = logging.getLogger(__name__)
GIB = 1024**3
STALE_REF = (errors.FileReferenceExpiredError, errors.FileReferenceInvalidError,
             errors.FileReferenceEmptyError, errors.FilerefUpgradeNeededError)


class Unavailable(Exception):
    """Telegram confirmed that this attachment cannot be archived."""


class Filtered(Exception):
    pass


class SpaceNeeded(Exception):
    pass


def archive_root():
    return Path(os.getenv("RELAY_MEDIA_DIR") or Path.home() / ".local" / "share" / "relay" / "media")


def archive_path(root, row):
    # Telegram filenames and user-controlled path components never reach the filesystem.
    key = "\0".join(str(row[k]) for k in ("bot_id", "user_id", "message_id", "id"))
    digest = hashlib.sha256(key.encode()).hexdigest()
    return root / digest[:2] / (digest + ".bin")


def safe_mime(mime):
    if isinstance(mime, str) and re.fullmatch(r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+", mime):
        return mime.lower()
    return "application/octet-stream"


def file_info(media):
    if isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document):
        return media.document.size, safe_mime(media.document.mime_type), None
    if isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo):
        choices = []
        for size in media.photo.sizes:
            if isinstance(size, types.PhotoSizeProgressive):
                choices.append((max(size.sizes, default=0), size.type))
            elif isinstance(size, types.PhotoSize):
                choices.append((size.size, size.type))
            elif isinstance(size, types.PhotoCachedSize):
                choices.append((len(size.bytes), size.type))
        if choices:
            length, thumb = max(choices)
            return length, "image/jpeg", thumb
        if any(isinstance(s, types.PhotoStrippedSize) for s in media.photo.sizes):
            return None, "image/jpeg", next(s.type for s in media.photo.sizes if isinstance(s, types.PhotoStrippedSize))
    raise Unavailable()


def ensure_space(folder, floor, needed=0):
    if shutil.disk_usage(folder).free < floor + needed:
        raise SpaceNeeded()


class FileArchive:
    def __init__(self, store=None):
        self.scheduler = Scheduler(store)
        self.reserved = {}
        self.dedup_lock = asyncio.Lock()
        self.control_lock = asyncio.Lock()
        self.transfers = {}
        self.root = archive_root()
        self.reserve = int(float(os.getenv("RELAY_MEDIA_MIN_FREE_GIB", "3")) * GIB)
        if self.reserve < 0:
            raise ValueError("RELAY_MEDIA_MIN_FREE_GIB must be nonnegative")

        self.blocked_until = {}
        if store:
            for row in store.all("""SELECT bot_id, MAX(archive_retry_at) AS until_at FROM messages
                    WHERE archive_error='FloodWait' AND archive_retry_at>? GROUP BY bot_id""", time.time()):
                self.blocked_until[row["bot_id"]] = time.monotonic() + row["until_at"] - time.time()
        self.next_cleanup = 0

    def clean_interrupted_transfers(self):
        # A hard kill cannot run the downloader's finally block. Only clean
        # our private temporary files that have had no writes for a full day.
        cutoff = time.time() - 86400
        for part in self.root.glob("[0-9a-f][0-9a-f]/*.part"):
            if re.fullmatch(r"[a-f0-9]{64}\.[a-z0-9_]+\.part", part.name):
                try:
                    if part.stat().st_mtime < cutoff:
                        part.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass

    def next_file(self, store, bot_id, recent):
        cutoff = "datetime('now','-1 day')"
        age = f"received_at >= {cutoff}" if recent else f"(received_at < {cutoff} OR received_at IS NULL)"
        return store.one(f"""SELECT id, bot_id, user_id, message_id, media_type, media_json, archive_attempts,
                                    archive_priority FROM messages
            WHERE bot_id=? AND direction='in' AND (chat_id=user_id OR chat_id IS NULL)
              AND media_type IN {FILE_TYPES_SQL} AND archive_mime IS NULL AND archive_retry_at IS NOT NULL
              AND archive_retry_at<=? AND {age}
            ORDER BY archive_priority DESC, received_at ASC, id ASC LIMIT 1""", bot_id, time.time())

    async def transfer(self, client, control, row, floor):
        destination = archive_path(self.root, row)
        destination.parent.mkdir(mode=0o700, exist_ok=True)
        if destination.is_file():
            # A crash can land between the atomic rename and the database commit.
            if row["media_type"] == "MessageMediaPhoto":
                return "image/jpeg", None
            try:
                details = json.loads(row["media_json"] or "{}")
                return safe_mime(details.get("mime") if isinstance(details, dict) else None), None
            except ValueError:
                return "application/octet-stream", None
        mid, owner = int(row["message_id"]), row["user_id"]
        media = control.media.get(mid, owner)
        if media is None:
            result = await request_messages(client, [mid], control=control, source="archive")
            message = next((m for m in result.messages if m.id == mid), None)
            if message is None:
                raise OSError("Telegram returned an incomplete lookup")
            if (not isinstance(message, types.Message) or not isinstance(message.peer_id, types.PeerUser)
                    or str(message.peer_id.user_id) != owner or message.out or message.ttl_period
                    or getattr(message.media, "ttl_seconds", None)):
                raise Unavailable()
            media = message.media
        expected, mime, thumb = file_info(media)
        details = file_details(media)
        if not self.scheduler.accepts(row["bot_id"], details["type"], expected):
            raise Filtered()
        job = self.scheduler.active[row["id"]]
        job["size"] = expected
        resume = thumb is None and expected and hasattr(client, "iter_download")
        block = 512 * 1024
        if resume:
            # Bind the partial to the Telegram document, even after an edit.
            temp_path = destination.with_suffix(f".d{media.document.id}_{expected}.part")
            out = open(temp_path, "a+b", opener=lambda path, flags: os.open(path, flags, 0o600))
        else:
            out = tempfile.NamedTemporaryFile(dir=destination.parent, prefix=destination.stem+".",
                                               suffix=".part", delete=False)
            temp_path = Path(out.name)
        try:
            with out:
                offset = (out.tell() // block * block) if resume else 0
                if offset >= (expected or 0):
                    offset = 0
                out.truncate(offset)
                out.seek(offset)
                job["bytes"] = offset
                job["offset"] = offset
                ensure_space(self.root, floor, sum(self.reserved.values()) + (expected or 0) - offset)
                self.reserved[row["id"]] = (expected or 0) - offset
                def progress(written, total):
                    ensure_space(self.root, floor)
                    self.scheduler.total += max(0, written - job["bytes"])
                    job["bytes"] = written
                    self.reserved[row["id"]] = max(0, (expected or 0) - written)
                token = history_rpc.set(client)
                try:
                    if resume:
                        async with client.iter_download(media.document, offset=offset, request_size=block,
                                                        file_size=expected) as stream:
                            async for chunk in stream:
                                if not self.scheduler.enabled(row["bot_id"], job["recent"]):
                                    raise Deferred(1)
                                await asyncio.to_thread(out.write, chunk)
                                progress(out.tell(), expected)
                                await self.scheduler.throttle(row["bot_id"], len(chunk))
                                if out.tell() >= expected:
                                    break
                        result = out
                    else:
                        result = await client.download_media(media, file=out, thumb=thumb, progress_callback=progress)
                        await self.scheduler.throttle(row["bot_id"], out.tell())
                finally:
                    history_rpc.reset(token)
                length = out.tell()
                if result is None or (expected is not None and length != expected) or (not length and expected != 0):
                    raise OSError("Incomplete Telegram download")
                out.flush()
                await asyncio.to_thread(os.fsync, out.fileno())
            os.replace(temp_path, destination)
            if os.name == "posix":
                fd = os.open(destination.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            metadata = None if row["media_json"] else json.dumps(details, ensure_ascii=False)
            return mime, metadata
        except STALE_REF:
            control.media.discard(mid)
            raise
        finally:
            self.reserved.pop(row["id"], None)
            if not resume or (temp_path.exists() and temp_path.stat().st_size < block):
                temp_path.unlink(missing_ok=True)

    async def step(self, client, store, bot_id, control, recent, row=None, claimed=None):
        floor = self.reserve + (0 if recent else 2 * GIB)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if time.monotonic() >= self.next_cleanup:
            self.next_cleanup = time.monotonic() + 3600
            await asyncio.to_thread(self.clean_interrupted_transfers)
        ensure_space(self.root, floor)
        blocked = self.blocked_until.get(bot_id, 0) - time.monotonic()
        if blocked > 0:
            return blocked
        row = row or await asyncio.to_thread(self.next_file, store, bot_id, recent)
        if not row:
            return 5 if recent else 30
        if not self.scheduler.enabled(bot_id, recent) or row["id"] in self.scheduler.active:
            return 1
        if control.media.get(int(row["message_id"]), row["user_id"]) is None:
            # Check before reserving a DB row during a live poll or a long wait.
            if control.protecting_live():
                return 1
            wait = max(control.ready, control.preview_until) - control.clock()
            if wait > 0:
                return min(wait, 5) if recent else wait
        # Claim against replay, reconnect and the transition between age groups.
        now = time.time()

        def claim():
            with store.session() as conn, conn:
                return conn.execute("""UPDATE messages SET archive_retry_at=?
                    WHERE id=? AND archive_mime IS NULL AND archive_retry_at<=? RETURNING id""",
                                    (now + 600, row["id"], now)).fetchone()
        async with self.control_lock:
            if row["id"] in self.scheduler.active or not await asyncio.to_thread(claim):
                return 0
            self.scheduler.active[row["id"]] = dict(id=row["id"], bot=bot_id, message=row["message_id"],
                recent=recent, size=None, bytes=0, started=time.time())
        if claimed:
            claimed.set()
        try:
            return await self.finish(client, control, row, floor, store)
        except asyncio.CancelledError:
            await asyncio.to_thread(store.write, """UPDATE messages SET archive_retry_at=0
                WHERE id=? AND archive_mime IS NULL AND archive_retry_at=?""", row["id"], now + 600)
            raise
        finally:
            self.scheduler.active.pop(row["id"], None)

    async def control_file(self, store, row_id, action):
        """Serialize admin actions with claims. Never interrupt a committed rename."""
        def change():
            if action == "resume":
                change_sql = "archive_error=NULL, archive_retry_at=0"
                condition = "archive_error='Paused'"
            elif action == "pause":
                change_sql = "archive_error='Paused', archive_retry_at=NULL"
                condition = "archive_retry_at IS NOT NULL"
            elif action == "cancel":
                change_sql = "archive_error='Cancelled', archive_retry_at=NULL"
                condition = "(archive_retry_at IS NOT NULL OR archive_error='Paused')"
            else:
                return None
            with store.session() as conn, conn:
                return conn.execute(f"""UPDATE messages SET {change_sql}
                    WHERE id=? AND direction='in' AND (chat_id=user_id OR chat_id IS NULL)
                    AND media_type IN {FILE_TYPES_SQL} AND archive_mime IS NULL AND {condition}
                    RETURNING id,bot_id,user_id,message_id""", (row_id,)).fetchone()

        async with self.control_lock:
            if row_id in self.scheduler.active:
                task = self.transfers.get(row_id)
                if action not in ("pause", "cancel") or task is None or task.done():
                    return False
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if not task.cancelled():
                    return False
            row = await asyncio.to_thread(change)
            if not row:
                return False
            if action == "cancel":
                path = archive_path(self.root, row)
                for part in path.parent.glob(path.stem + ".*.part"):
                    try:
                        part.unlink(missing_ok=True)
                    except OSError:
                        log.warning("Could not remove partial download %s", row_id)
            self.scheduler.wake.set()
            return True

    def deduplicate(self, store, row):
        path = archive_path(self.root, row)
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024**2), b""):
                digest.update(chunk)
        key = digest.hexdigest()
        other = store.one("""SELECT id,bot_id,user_id,message_id FROM messages
            WHERE archive_hash=? AND archive_mime IS NOT NULL AND id<>? LIMIT 1""", key, row["id"])
        if other:
            link = path.with_suffix(".link")
            try:
                os.link(archive_path(self.root, other), link)
                os.replace(link, path)
            except OSError:
                pass  # Filesystems without hard links retain independent copies.
            finally:
                link.unlink(missing_ok=True)
        return key

    async def finish(self, client, control, row, floor, store):
        bot_id = row["bot_id"]
        delay, error, failed = 0, None, 0
        try:
            task = asyncio.create_task(self.transfer(client, control, row, floor))
            self.transfers[row["id"]] = task
            try:
                mime, metadata = await task
            finally:
                self.transfers.pop(row["id"], None)
            async with self.dedup_lock:
                digest = await asyncio.to_thread(self.deduplicate, store, row)
                await asyncio.to_thread(store.write, """UPDATE messages SET archive_mime=?, archive_retry_at=NULL,
                    media_json=COALESCE(media_json,?), media_loaded_at=COALESCE(media_loaded_at,CURRENT_TIMESTAMP),
                    archive_hash=?,archive_done=?,archive_error=NULL WHERE id=?""",
                    mime, metadata, digest, time.time(), row["id"])
            return 0
        except Filtered:
            retry, error = None, "Filtered"
        except Unavailable:
            retry, error = None, "Unavailable"
        except Deferred as exc:
            retry = time.time() + max(.5, exc.seconds)
            delay = min(5, max(.5, exc.seconds))
        except FLOODS as exc:
            delay = max(1, exc.seconds)
            self.blocked_until[bot_id] = max(self.blocked_until.get(bot_id, 0), time.monotonic() + delay)
            retry, error = time.time() + delay, "FloodWait"
            self.scheduler.pressure = True
        except SpaceNeeded:
            retry, error = time.time() + 300, "SpaceNeeded"
            self.scheduler.pressure = True
        except STALE_REF:
            retry, error = time.time() + 2, "StaleReference"
        except (OSError, errors.RPCError, asyncio.TimeoutError) as exc:
            failed, error = 1, type(exc).__name__
            retry = time.time() + min(3600, 30 * 2**min(7, row["archive_attempts"] or 0))
            if getattr(exc, "errno", None) == errno.ENOSPC:
                delay = 60
            log.warning("Archive download deferred (%s)", error)
        await asyncio.to_thread(store.write, """UPDATE messages SET archive_retry_at=?,archive_error=?,
            archive_attempts=archive_attempts+? WHERE id=? AND archive_mime IS NULL""",
            retry, error, failed, row["id"])
        return delay

    async def run(self, client, store, bot_id, control, recent):
        # One waiting candidate per lane. Once claimed, the next candidate may
        # compete for capacity while the previous document is still streaming.
        children = set()

        async def execute(row, ready):
            delay = 0
            try:
                delay = await self.step(client, store, bot_id, control, recent, row, ready)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Archive worker will retry (%s)", type(exc).__name__)
                delay = 5
            finally:
                self.scheduler.release(bot_id)
            if not ready.is_set():
                await asyncio.sleep(min(delay, 5))
                ready.set()

        try:
            while True:
                try:
                    self.scheduler.sample()
                    if not self.scheduler.enabled(bot_id, recent) or self.blocked_until.get(bot_id, 0) > time.monotonic():
                        await asyncio.sleep(1)
                        continue
                    row = await asyncio.to_thread(self.next_file, store, bot_id, recent)
                    if not row:
                        await asyncio.sleep(2 if recent else 10)
                        continue
                    if control.media.get(int(row["message_id"]), row["user_id"]) is None:
                        if control.protecting_live() or max(control.ready, control.preview_until) > control.clock():
                            await asyncio.sleep(.5)
                            continue
                    if control.recover_at > control.clock() or control.downloads:
                        self.scheduler.pressure = True
                        await asyncio.sleep(.5)
                        continue
                    if row["id"] in self.scheduler.active:
                        await asyncio.sleep(1)
                        continue
                    if await self.scheduler.acquire(bot_id, recent, row):
                        ready = asyncio.Event()
                        task = asyncio.create_task(execute(row, ready))
                        children.add(task)
                        task.add_done_callback(children.discard)
                        await ready.wait()
                except Exception as exc:
                    log.warning("Archive scheduling deferred (%s)", type(exc).__name__)
                    await asyncio.sleep(5)
        finally:
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
