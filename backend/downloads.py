"""Shared admission control for all Telegram archive producers on the event loop."""
import asyncio
import json
import shutil
import time
from collections import defaultdict
from typing import Literal

import psutil
from pydantic import BaseModel, ConfigDict, Field

from media import FILE_TYPES_SQL


Kind = Literal["photo", "video", "audio", "voice", "video_note", "sticker", "animation", "document"]


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    excluded: list[Kind] = Field(default_factory=list, max_length=8)
    max_mib: int = Field(0, ge=0, le=1000000)
    paused: bool = False
    history: bool = True
    weight: int = Field(1, ge=1, le=10)
    limit: int = Field(0, ge=0, le=128)
    rate: float = Field(0, ge=0, le=100000, multiple_of=0.1, allow_inf_nan=False)
    start: int = Field(0, ge=0, le=23)
    end: int = Field(0, ge=0, le=23)

    def accepts(self, kind, size):
        return kind not in self.excluded and (not self.max_mib or (size or 0) <= self.max_mib * 1048576)

    def enabled(self, recent):
        if self.paused:
            return False
        if recent:
            return True
        hour = time.localtime().tm_hour
        return self.history and (self.start == self.end or
            (hour - self.start) % 24 < (self.end - self.start) % 24)


class Scheduler:
    def __init__(self, store=None):
        self.default = Policy()
        self.policies = {"": Policy()}
        if store:
            for row in store.all("SELECT key,value FROM settings WHERE key LIKE 'downloads:%'"):
                self.policies[row["key"][10:]] = Policy.model_validate_json(row["value"])
        self.pending = {}
        self.running = defaultdict(int)
        self.served = defaultdict(float)
        self.active = {}
        self.capacity = min(2, self.ceiling)
        self.total = self.previous = self.speed = 0
        self.sampled = time.monotonic()
        self.deadlines = defaultdict(float)
        self.wake = asyncio.Event()
        self.pressure = False
        self.recovery_target = self.capacity
        self.stable_samples = 0

    @property
    def ceiling(self):
        return self.policies[""].limit or 16

    def policy(self, bot):
        return self.policies.get(bot, self.default)

    def enabled(self, bot, recent):
        return self.policies[""].enabled(recent) and self.policy(bot).enabled(recent)

    def accepts(self, bot, kind, size):
        return self.policies[""].accepts(kind, size) and self.policy(bot).accepts(kind, size)

    def sample(self):
        now = time.monotonic()
        elapsed = now - self.sampled
        if elapsed < 5:
            return
        rate = (self.total - self.previous) / elapsed
        busy = sum(self.running.values()) >= self.capacity
        cpu = psutil.cpu_percent()
        ram = psutil.virtual_memory().percent
        overloaded = cpu > 90 or ram > 92
        slowing = busy and self.speed and rate < self.speed * .78
        self.recovery_target = min(self.recovery_target, self.ceiling)
        if overloaded or self.pressure or slowing:
            if overloaded:
                self.recovery_target = max(self.capacity, self.recovery_target)
            else:
                self.recovery_target = 1
            self.capacity = max(1, self.capacity // 2)
            self.stable_samples = 0
        elif self.capacity < self.recovery_target:
            # Require sustained headroom before restoring each lost slot.
            healthy = busy and rate and cpu < 80 and ram < 85
            self.stable_samples = self.stable_samples + 1 if healthy else 0
            if self.stable_samples >= 3:
                self.capacity += 1
                self.stable_samples = 0
        elif busy and rate and (not self.speed or rate > self.speed * 1.03):
            self.capacity = min(self.ceiling, self.capacity + 1)
        self.speed, self.previous, self.sampled = rate, self.total, now
        self.pressure = False

    def winner(self):
        if sum(self.running.values()) >= self.capacity:
            return None
        now = time.monotonic()

        def score(key):
            bot, recent = key
            # Charge estimated MiB, bounded so one huge file cannot starve a bot.
            cost, since = self.pending[key]
            return self.served[bot] + cost / self.policy(bot).weight + (0 if recent else 2) - (now - since) / 5
        return min((k for k in self.pending if self.enabled(*k) and
                    self.running[k[0]] < (self.policy(k[0]).limit or self.capacity)),
                   key=score, default=None)

    async def acquire(self, bot, recent, row):
        key = bot, recent
        try:
            size = json.loads(row["media_json"] or "{}").get("size") or 0
            cost = min(32, max(1, float(size) / 1048576))
        except (ValueError, TypeError, AttributeError):
            cost = 1
        if not any(k[0] == bot for k in self.pending) and not self.running[bot]:
            self.served[bot] = max(self.served[bot], min((self.served[k[0]] for k in self.pending), default=0))
        # Manual promotion also applies across the two age groups.
        boost = 180 if dict(row).get("archive_priority") else 0
        self.pending[key] = cost, time.monotonic() - boost
        try:
            while self.enabled(*key):
                self.sample()
                if self.winner() == key:
                    self.running[bot] += 1
                    self.served[bot] += cost / self.policy(bot).weight
                    return True
                self.wake.clear()
                try:
                    await asyncio.wait_for(self.wake.wait(), 1)
                except asyncio.TimeoutError:
                    pass
            return False
        finally:
            self.pending.pop(key, None)

    def release(self, bot):
        self.running[bot] -= 1
        self.wake.set()

    async def throttle(self, bot, count):
        now = time.monotonic()
        until = now
        for key in ("", bot):
            rate = self.policy(key).rate
            if rate:
                self.deadlines[key] = max(now, self.deadlines[key]) + count / (rate * 1048576)
                until = max(until, self.deadlines[key])
        if until > now:
            await asyncio.sleep(until - now)


def snapshot(store, root, bot):
    where = f"""direction='in' AND (chat_id=user_id OR chat_id IS NULL)
        AND media_type IN {FILE_TYPES_SQL} AND archive_mime IS NULL AND archive_retry_at IS NOT NULL"""
    counts = store.all(f"SELECT bot_id, COUNT(*) AS n FROM messages WHERE {where} GROUP BY bot_id")
    clause = " AND bot_id=?" if bot else ""
    args = (bot,) if bot else ()
    filtered = store.one("SELECT COUNT(*) FROM messages WHERE archive_error='Filtered'" + clause, *args)[0]
    rows = store.all(f"""SELECT id,bot_id,message_id,media_json,archive_attempts,archive_error,
        archive_retry_at,archive_priority FROM messages WHERE {where}{clause}
        ORDER BY archive_priority DESC,received_at,id LIMIT 60""", *args)
    done = store.all(f"""SELECT id,bot_id,message_id,media_json,archive_done FROM messages
        WHERE archive_done IS NOT NULL AND archive_mime IS NOT NULL {clause}
        ORDER BY archive_done DESC LIMIT 20""", *args)
    paused = store.all(f"""SELECT id,bot_id,message_id,media_json FROM messages
        WHERE archive_error='Paused' AND archive_mime IS NULL {clause} ORDER BY id""", *args)
    for item in rows + done + paused:
        raw = item.pop("media_json")
        try:
            item["name"] = json.loads(raw or "{}").get("file_name")
        except (AttributeError, ValueError):
            item["name"] = None
    disk = shutil.disk_usage(next(p for p in [root, *root.parents] if p.exists()))
    return dict(counts={r["bot_id"]: r["n"] for r in counts}, queue=rows, done=done, paused=paused,
                free=disk.free, disk=disk.total, filtered=filtered)
