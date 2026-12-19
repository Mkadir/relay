"""Short-lived Telegram media references owned by a single bot connection."""
import asyncio
from collections import OrderedDict

from telethon import types


class MediaReferences:
    def __init__(self, clock, *, capacity=512, ttl=3600):
        self.clock, self.capacity, self.ttl = clock, capacity, ttl
        # Browsing old conversations must not evict recent live references.
        self.live, self.previews = OrderedDict(), OrderedDict()
        self.pending = {}
        self.batch = None
        self.in_flight = {}

    def discard(self, message_id):
        self.live.pop(message_id, None)
        self.previews.pop(message_id, None)

    def remember(self, message, *, live):
        if not isinstance(message, types.Message) or not isinstance(message.peer_id, types.PeerUser):
            return
        media = message.media
        if not live and message.id in self.live:
            return
        self.discard(message.id)
        photo = isinstance(media, types.MessageMediaPhoto) and isinstance(media.photo, types.Photo)
        document = isinstance(media, types.MessageMediaDocument) and isinstance(media.document, types.Document)
        if not (photo or document) or media.ttl_seconds or message.ttl_period:
            return
        cache = self.live if live else self.previews
        cache[message.id] = (self.clock() + self.ttl, media, str(message.peer_id.user_id))
        if len(cache) > self.capacity:
            cache.popitem(last=False)

    def committed(self, messages, updates):
        # Empty live polls also clear expired references for quiet bots.
        now = self.clock()
        for cache in (self.live, self.previews):
            while cache and next(iter(cache.values()))[0] <= now:
                cache.popitem(last=False)
        for message in messages:
            self.remember(message, live=True)
        for update in updates:
            if isinstance(update, types.UpdateDeleteMessages):
                for message_id in update.messages:
                    self.discard(message_id)
            elif isinstance(update, types.UpdateEditMessage):
                self.remember(update.message, live=True)

    def get(self, message_id, user_id=None):
        for cache in (self.live, self.previews):
            entry = cache.get(message_id)
            if entry:
                expires, media, owner = entry
                if expires > self.clock():
                    if user_id is None or user_id == owner:
                        return media
                else:
                    del cache[message_id]
        return None

    async def lookup_message(self, message_id, fetch):
        # A whole conversation can mount at once. Combine simultaneous misses,
        # including duplicate IDs, without waiting here for a file download.
        task = self.in_flight.get(message_id)
        if task is None:
            if self.batch is None or len(self.pending) >= 100:
                self.pending = {}
                self.batch = asyncio.create_task(self._lookup_batch(self.pending, fetch))
            self.pending[message_id] = None
            task = self.in_flight[message_id] = self.batch
        result = await asyncio.shield(task)
        return result.get(message_id)

    async def _lookup_batch(self, pending, fetch):
        await asyncio.sleep(0.04)
        if pending is self.pending:
            self.batch = None
            self.pending = {}
        try:
            result = await fetch(list(pending))
            found = {}
            for message in result.messages:
                if isinstance(message, (types.Message, types.MessageService, types.MessageEmpty)) and message.id in pending:
                    found[message.id] = message
            return found
        finally:
            for message_id in pending:
                self.in_flight.pop(message_id, None)
