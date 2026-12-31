"""Optional Telegram notification for the archive volume."""
import asyncio
import json
import logging
import os
from urllib.request import Request, urlopen

from file_archive import archive_root
from server_metrics import archive_disk

log = logging.getLogger(__name__)


def notify(token, chat, message):
    payload = json.dumps({"chat_id": chat, "text": message}).encode()
    request = Request(f"https://api.telegram.org/bot{token}/sendMessage",
                      data=payload, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=10) as response:
        if not json.load(response).get("ok"):
            raise RuntimeError("Telegram rejected disk alert")


def check(token, chat, warned):
    disk = archive_disk(archive_root())
    if not disk or not disk["total"]:
        return warned
    percent = 100 * disk["used"] / disk["total"]
    if percent < 85:
        return False
    if percent >= 90 and not warned:
        free = disk["available"] / 2**30
        notify(token, chat, f"⚠️ Relay arxiv diski {percent:.1f}% band. Bo‘sh joy: {free:.2f} GiB.")
        return True
    return warned


async def watch():
    token = os.getenv("RELAY_ALERT_BOT_TOKEN", "").strip()
    chat = os.getenv("RELAY_ALERT_CHAT_ID", "").strip()
    if not token or not chat:
        if token or chat:
            log.warning("Disk alerts require both RELAY_ALERT_BOT_TOKEN and RELAY_ALERT_CHAT_ID")
        return
    warned = False
    while True:
        try:
            warned = await asyncio.to_thread(check, token, chat, warned)
        except Exception as exc:
            # Telegram URLs contain the token. Never log the exception text.
            log.warning("Disk alert check failed (%s)", type(exc).__name__)
        await asyncio.sleep(60)
