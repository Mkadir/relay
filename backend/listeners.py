import asyncio
import logging
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from telethon import TelegramClient
from telethon.sessions import StringSession
from history_restore import restore
from media_backfill import backfill_media
from message_sync import reconcile
from outbox import run_outbox

log = logging.getLogger(__name__)
SESSION_PREFIX = "telethon:"


class Listeners:
    def __init__(self, store, api_id, api_hash, key, client_factory=TelegramClient, writer=None):
        self.store = store
        self.api_id = api_id
        self.api_hash = api_hash
        self.cipher = AESGCM(key)
        self.tasks = {}
        self.clients = {}
        self.client_factory = client_factory
        self.writer = writer
        self.wakeups = {}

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
            return
        if not self.api_id or not self.api_hash:
            self.store.status(bot_id, "error", "Telegram API_ID va API_HASH kiritilmagan. Ularni panelning Sozlamalar sahifasida kiriting.")
            return
        self.store.status(bot_id, "starting")
        self.tasks[bot_id] = asyncio.create_task(self.listen(row))

    async def listen(self, row):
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
                raise ValueError("Bot identity mismatch")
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
        except Exception as exc:
            log.warning("Listener %s failed (%s)", bot_id, type(exc).__name__)
            self.store.status(bot_id, "error", f"Telegram ulanishida xato ({type(exc).__name__})")
            self.event(bot_id, "error", type(exc).__name__)
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            self.clients.pop(bot_id, None)
            try:
                if client is not None:
                    await client.disconnect()
            finally:
                self.tasks.pop(bot_id, None)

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
