"""Turn any Telegram message's media (or service action) into a small, plain dict.

The panel renders from this, so it holds what a person needs to see: a contact's
phone, a poll's answers and votes, a file's name and size. File bytes are never
stored; `has_file` marks media the panel can fetch on demand.
"""
from telethon.tl import types

# Matches the Telegram classes for downloadable attachments, including legacy
# rows that have not yet been described.
FILE_TYPES_SQL = "('MessageMediaPhoto','MessageMediaDocument')"


def _text(value):
    return getattr(value, "text", value) if value is not None else None


def _scalars(obj):
    try:
        data = obj.to_dict()
    except Exception:
        return {}
    return {k: v for k, v in data.items() if k != "_" and isinstance(v, (str, int, float, bool))}


def _geo(geo):
    if isinstance(geo, types.GeoPoint):
        return {"lat": geo.lat, "long": geo.long}
    return {"lat": None, "long": None}


def _photo(media):
    photo = media.photo
    if not isinstance(photo, types.Photo):
        return {"type": "photo", "available": False}
    sized = [s for s in photo.sizes if getattr(s, "w", None) and getattr(s, "h", None)]
    best = max(sized, key=lambda s: s.w * s.h, default=None)
    return {"type": "photo", "w": best.w if best else None, "h": best.h if best else None,
            "spoiler": bool(media.spoiler), "ttl": media.ttl_seconds, "has_file": True}


def _document(media):
    document = media.document
    if not isinstance(document, types.Document):
        return {"type": "document", "available": False}
    attrs = {type(a).__name__: a for a in document.attributes}
    info = {"mime": document.mime_type, "size": document.size, "has_file": True}
    name = attrs.get("DocumentAttributeFilename")
    if name:
        info["file_name"] = name.file_name
    sticker = attrs.get("DocumentAttributeSticker")
    audio = attrs.get("DocumentAttributeAudio")
    video = attrs.get("DocumentAttributeVideo")
    if sticker:
        fmt = {"application/x-tgsticker": "tgs", "video/webm": "webm"}.get(document.mime_type, "webp")
        return {"type": "sticker", "emoji": sticker.alt, "format": fmt, **info}
    if audio and audio.voice:
        return {"type": "voice", "duration": audio.duration, **info}
    if audio:
        return {"type": "audio", "duration": audio.duration, "title": audio.title, "performer": audio.performer, **info}
    if video and video.round_message:
        return {"type": "video_note", "duration": video.duration, **info}
    if "DocumentAttributeAnimated" in attrs:
        return {"type": "animation", "duration": getattr(video, "duration", None),
                "w": getattr(video, "w", None), "h": getattr(video, "h", None), **info}
    if video:
        return {"type": "video", "duration": video.duration, "w": video.w, "h": video.h, **info}
    return {"type": "document", **info}


def _poll(media):
    poll, results = media.poll, media.results
    votes = {r.option: r.voters for r in (getattr(results, "results", None) or [])}
    return {
        "type": "poll", "question": _text(poll.question), "quiz": bool(poll.quiz), "closed": bool(poll.closed),
        "multiple_choice": bool(poll.multiple_choice), "total_voters": getattr(results, "total_voters", None),
        "answers": [{"text": _text(a.text), "voters": votes.get(a.option)} for a in poll.answers],
    }


def describe(message):
    if message is None:
        return None
    action = getattr(message, "action", None)
    if action is not None and not isinstance(action, types.MessageActionEmpty):
        return {"type": "service", "action": type(action).__name__, **_scalars(action)}
    media = getattr(message, "media", None)
    if media is None or isinstance(media, types.MessageMediaEmpty):
        return None
    if isinstance(media, types.MessageMediaContact):
        return {"type": "contact", "phone": media.phone_number, "first_name": media.first_name,
                "last_name": media.last_name, "user_id": media.user_id or None}
    if isinstance(media, types.MessageMediaGeoLive):
        return {"type": "live_location", **_geo(media.geo), "period": media.period, "heading": media.heading}
    if isinstance(media, types.MessageMediaVenue):
        return {"type": "venue", "title": media.title, "address": media.address, **_geo(media.geo),
                "provider": media.provider}
    if isinstance(media, types.MessageMediaGeo):
        return {"type": "location", **_geo(media.geo)}
    if isinstance(media, types.MessageMediaPoll):
        return _poll(media)
    if isinstance(media, types.MessageMediaDice):
        return {"type": "dice", "emoticon": media.emoticon, "value": media.value}
    if isinstance(media, types.MessageMediaPhoto):
        return _photo(media)
    if isinstance(media, types.MessageMediaDocument):
        return _document(media)
    if isinstance(media, types.MessageMediaWebPage):
        page = media.webpage
        if isinstance(page, types.WebPage):
            return {"type": "webpage", "url": page.url, "site_name": page.site_name, "title": page.title,
                    "description": page.description}
        return {"type": "webpage", "url": getattr(page, "url", None)}
    if isinstance(media, types.MessageMediaGame):
        return {"type": "game", "title": media.game.title, "description": media.game.description}
    if isinstance(media, types.MessageMediaInvoice):
        return {"type": "invoice", "title": media.title, "description": media.description,
                "currency": media.currency, "amount": media.total_amount}
    if isinstance(media, types.MessageMediaStory):
        return {"type": "story", "id": media.id}
    if isinstance(media, types.MessageMediaGiveaway):
        return {"type": "giveaway", "quantity": media.quantity, "months": media.months, "stars": media.stars}
    if isinstance(media, types.MessageMediaPaidMedia):
        return {"type": "paid_media", "stars": media.stars_amount}
    if isinstance(media, types.MessageMediaUnsupported):
        return {"type": "unsupported"}
    name = type(media).__name__.removeprefix("MessageMedia")
    return {"type": "".join("_" + c.lower() if c.isupper() else c for c in name).lstrip("_"), **_scalars(media)}
