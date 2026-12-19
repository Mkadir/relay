"""Per-bot scheduling for live sync, file previews and background imports."""
import asyncio
import time
from contextlib import contextmanager
from dataclasses import dataclass

from telethon import errors

from media_access import MediaReferences


SIZES = (200, 150, 100, 50)
FLOODS = (errors.FloodWaitError, errors.FloodPremiumWaitError)


class Deferred(Exception):
    """The caller must recheck its job before issuing another request."""

    def __init__(self, seconds):
        self.seconds = seconds


@dataclass(frozen=True)
class Minute:
    start: float
    checked: int = 0
    requested: int = 0
    added: int = 0


class HistoryControl:
    def __init__(self, retry_in=0, *, adaptive=True, clock=time.monotonic):
        self.clock = clock
        self.adaptive = adaptive
        self.media = MediaReferences(clock)
        self.downloads = 0
        self.lock = asyncio.Lock()
        self.ready = self.flood_until = clock() + retry_in
        self.preview_until = 0
        self.interval = 1.0
        self.throttled = False
        self.live_busy = False
        self.live_ok = False
        self.live_due = self.recover_at = 0
        self.size = SIZES[0]
        self.scores = {}
        self.samples = []
        self.last_commit = None
        self.selected_pages = 0
        self.minutes = ()
        self.started = None

    def live_finished(self, kind, delay, slow):
        now = self.clock()
        self.live_busy = False
        self.live_ok = kind in ("full", "empty")
        self.live_due = now + delay
        if slow:
            self.recover_at = now + 10

    def protecting_live(self):
        # Never make live sync acquire the history/media lock. Yield before
        # the next scheduled poll, during catch-up and after slow deliveries.
        now = self.clock()
        return (not self.live_ok or self.live_busy or self.downloads > 0 or now < self.recover_at
                or now >= self.live_due - 0.25)

    @contextmanager
    def downloading(self):
        self.downloads += 1
        try:
            yield
        finally:
            self.downloads -= 1

    def prioritize_preview(self):
        # Leave time for the browser's rounded Retry-After and network latency.
        # A closed tab cannot reserve the next slot indefinitely.
        now = self.clock()
        until = self.flood_until + 4 if self.flood_until > now else now + 1
        self.preview_until = max(self.preview_until, until)

    async def request(self, source, operation):
        # Serialize only messages.getMessages for this bot. Release the lock
        # before sleeping, downloading a file or writing to PostgreSQL.
        preview = source == "preview"
        if not preview and self.protecting_live():
            raise Deferred(0.5)
        async with self.lock:
            if not preview and self.protecting_live():
                raise Deferred(0.5)
            # File lookups ignore local background pacing, never a Telegram wait.
            if preview:
                self.prioritize_preview()
            deadline = self.flood_until if preview else max(self.ready, self.preview_until)
            remaining = deadline - self.clock()
            if remaining > 0:
                raise Deferred(remaining)
            try:
                result = await operation()
            except FLOODS as exc:
                self.ready = self.flood_until = self.clock() + max(1, exc.seconds)
                if preview:
                    self.prioritize_preview()
                if source == "history" and self.adaptive:
                    self.throttled = True
                    self.interval = min(6.0, self.interval + min(1.0, exc.seconds / 10))
                raise
            if source == "history" and self.adaptive:
                if not self.throttled:
                    self.interval = max(1.0, self.interval * 0.8)
                self.throttled = False
            self.ready = max(self.ready, self.clock() + (self.interval if source == "history" else 1))
            return result

    def idle(self):
        # Never score time spent paused or stopped against a particular size.
        self.last_commit = self.started = None
        self.minutes = ()

    def start(self):
        if self.started is None:
            self.started = self.clock()

    def committed(self, checked, requested, added):
        now = self.clock()
        # Replace immutable buckets for concurrent reads from FastAPI threads.
        minutes = self.minutes
        if not minutes or now - minutes[-1].start >= 60:
            minutes = minutes[-59:] + (Minute(now),)
        last = minutes[-1]
        self.minutes = minutes[:-1] + (Minute(last.start, last.checked + checked,
                                              last.requested + requested, last.added + added),)
        previous = self.last_commit
        if requested != self.size:
            self.last_commit = None
            return
        self.last_commit = now
        # Use actual committed work, including the interval and FloodWait.
        # No extra Telegram probes. A single short burst mustn't win a trial.
        if previous is None or now <= previous:
            return
        if len(self.scores) == len(SIZES):
            self.selected_pages += 1
            if self.selected_pages >= 100:
                self.selected_pages = 0
                self.scores = {}
                self.size = SIZES[0]
            return
        self.samples.append(now - previous)
        if len(self.samples) >= 3:
            # Measure aggregate throughput so even one long wait counts in full.
            rate = self.size * len(self.samples) * 3600 / sum(self.samples)
            self.scores = {**self.scores, self.size: round(rate)}
            self.samples.clear()
            if len(self.scores) == len(SIZES):
                self.size = max(SIZES, key=self.scores.get)
            else:
                self.size = SIZES[len(self.scores)]

    def metrics(self, row):
        now = self.clock()
        buckets = tuple(b for b in self.minutes if now - b.start < 3600)
        start = self.started
        elapsed = 0 if start is None else min(3600, now - start)
        checked = sum(b.checked for b in buckets)
        requested = sum(b.requested for b in buckets)
        added = sum(b.added for b in buckets)
        measuring = elapsed >= 60 and checked > 0 and row["state"] == "running"
        return {
            "batch_size": self.size, "interval": round(self.interval, 2),
            "sampling": len(self.scores) < len(SIZES), "rates_by_size": self.scores,
            "protecting_live": self.protecting_live(),
            "next_request_in": max(0, max(self.ready, self.preview_until) - now),
            "sample_seconds": int(elapsed),
            "ids_per_hour": round(3600 * checked / elapsed) if measuring else None,
            "messages_per_hour": round(3600 * added / elapsed) if measuring else None,
            "efficiency": round(100 * added / requested, 1) if requested else None,
            # Do not extrapolate local skips into an unrealistically fast ETA.
            "eta_seconds": round(row["next_id"] * elapsed / requested) if measuring and requested else None,
        }
