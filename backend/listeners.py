import asyncio
import logging
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from telethon import TelegramClient, errors
from telethon.sessions import StringSession
from history_restore import restore
from media_backfill import backfill_media
from message_sync import reconcile
from outbox import run_outbox

log = logging.getLogger(__name__)
SESSION_PREFIX = "telethon:"
# Seconds to wait before connecting again; the last one repeats.
RETRY_DELAYS = (5, 15, 60, 300)
# A retry cannot fix these: the token or the app credentials are wrong.
FATAL = (errors.AccessTokenInvalidError, errors.AccessTokenExpiredError, errors.ApiIdInvalidError,
         errors.ApiIdPublishedFloodError)


class IdentityMismatch(Exception):
    """The token logged in as a different bot than the one it is stored for."""


class Listeners:
    def __init__(self, store, api_id, api_hash, key, client_factory=TelegramClient, writer=None, sleep=asyncio.sleep):
        self.store = store
        self.api_id = api_id
        self.api_hash = api_hash
        self.cipher = AESGCM(key)
        self.tasks = {}
        self.clients = {}
        self.client_factory = client_factory
        self.writer = writer
        self.wakeups = {}
        self.retry_now = {}  # bot_id -> Event that cuts a reconnect wait short
        self.sleep = sleep

    def seal(self, text):
        nonce = os.urandom(12)
        encrypted = self.cipher.encrypt(nonce, text.encode(), None)
        return ":".join(part.hex() for part in (nonce, encrypted[-16:], encrypted[:-16]))

    def unseal(self, text):
        nonce, tag, body = (bytes.fromhex(part) for part in text.split(":"))
        return self.cipher.decrypt(nonce, body + tag, None).decode()

    def start(self, row):
        bot_id = row["id"]
        if bot_id in self.tasks:
            # Already supervised: if it is waiting to reconnect, connect now.
            if bot_id in self.retry_now:
                self.retry_now[bot_id].set()
            return
        if not self.api_id or not self.api_hash:
            self.store.status(bot_id, "error", "backend/.env ichida TELEGRAM_API_ID va TELEGRAM_API_HASH qiymatlarini kiriting va backend’ni qayta ishga tushiring.")
            return
        self.store.status(bot_id, "starting")
        self.tasks[bot_id] = asyncio.create_task(self.supervise(bot_id))

    async def supervise(self, bot_id):
        """Keep one bot connected: after a disconnect or an error, connect again, waiting longer each time."""
        failures = 0
        try:
            while True:
                row = self.store.one("SELECT * FROM bots WHERE id=?", bot_id)
                if row is None:
                    return
                outcome = await self.listen(row)
                if outcome == "fatal":
                    return
                # A connection that worked starts the wait over; repeated failures wait longer.
                failures = 0 if outcome == "disconnected" else failures + 1
                delay = RETRY_DELAYS[min(max(failures - 1, 0), len(RETRY_DELAYS) - 1)]
                self.store.write("UPDATE bots SET last_error = COALESCE(last_error, '') || ? WHERE id=?",
                                 f" · {delay} soniyadan keyin qayta ulaniladi", bot_id)
                self.event(bot_id, "retry", f"{delay} s dan keyin")
                await self.wait_to_retry(bot_id, delay)
                self.store.status(bot_id, "starting")
        finally:
            if self.tasks.get(bot_id) is asyncio.current_task():
                self.tasks.pop(bot_id, None)

    async def wait_to_retry(self, bot_id, delay):
        retry = self.retry_now[bot_id] = asyncio.Event()
        waits = [asyncio.ensure_future(self.sleep(delay)), asyncio.ensure_future(retry.wait())]
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for wait in waits:
                wait.cancel()
            await asyncio.gather(*waits, return_exceptions=True)
            self.retry_now.pop(bot_id, None)

    async def listen(self, row):
        """One connection, until it ends. Returns "disconnected", "failed" or "fatal"."""
        bot_id = row["id"]
        client = None
        workers = []
        try:
            saved = row["session"]
            session_text = self.unseal(saved.removeprefix(SESSION_PREFIX)) if saved.startswith(SESSION_PREFIX) else ""
            session = StringSession(session_text)
            # Pull-only: Telegram pushes nothing to this session, so the bot's own
            # polling keeps every update. All data arrives through getDifference.
            client = self.client_factory(session, self.api_id, self.api_hash,
                                         receive_updates=False,
                                         connection_retries=5, flood_sleep_threshold=60)

            token = self.unseal(row["token_enc"])
            await asyncio.wait_for(client.start(bot_token=token), timeout=45)
            me = await asyncio.wait_for(client.get_me(), timeout=15)
            if not me or not me.bot or str(me.id) != token.split(":", 1)[0]:
                raise IdentityMismatch()
            self.store.write(
                "UPDATE bots SET telegram_id=?, session=? WHERE id=?",
                str(me.id), SESSION_PREFIX + self.seal(session.save()), bot_id,
            )
            self.clients[bot_id] = client
            self.store.status(bot_id, "running")
            workers = [asyncio.create_task(reconcile(client, self.store, self.writer, bot_id)),
                       asyncio.create_task(restore(client, self.store, bot_id, self.writer)),
                       asyncio.create_task(backfill_media(client, self.store, self.writer, bot_id)),
                       asyncio.create_task(run_outbox(client, self.store, self.writer, bot_id,
                                                      self.wakeups.setdefault(bot_id, asyncio.Event())))]
            self.event(bot_id, "connected", "pull-only: receive_updates o‘chiq, faqat getDifference")
            await client.disconnected
            self.store.status(bot_id, "error", "Telegram bilan aloqa uzildi")
            self.event(bot_id, "disconnected", "Telegram bilan aloqa uzildi")
            return "disconnected"
        except Exception as exc:
            log.warning("Listener %s failed (%s)", bot_id, type(exc).__name__)
            fatal = isinstance(exc, FATAL + (IdentityMismatch,))
            hint = " — tokenni yoki Telegram API kalitlarini tekshiring" if fatal else ""
            self.store.status(bot_id, "error", f"Telegram ulanishida xato ({type(exc).__name__}){hint}")
            self.event(bot_id, "error", type(exc).__name__)
            return "fatal" if fatal else "failed"
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            self.clients.pop(bot_id, None)
            try:
                if client is not None:
                    await client.disconnect()
            except Exception as exc:
                log.warning("Disconnect of %s failed (%s)", bot_id, type(exc).__name__)

    def wake(self, bot_id):
        self.wakeups.setdefault(bot_id, asyncio.Event()).set()

    def event(self, bot_id, kind, detail=None):
        try:
            self.store.write("INSERT INTO bot_events (bot_id, kind, detail) VALUES (?, ?, ?)", bot_id, kind, detail)
        except Exception as exc:
            log.warning("Could not log %s for %s (%s)", kind, bot_id, type(exc).__name__)

    async def stop(self, bot_id):
        task = self.tasks.get(bot_id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.tasks.pop(bot_id, None)
        self.store.status(bot_id, "stopped")

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
