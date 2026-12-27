from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class NewsItem:
    item_id: str
    title: str
    url: str
    category: str  # "Patch Notes" | "Live Event" | "Official News" | "Community News"
    source: str
    summary: str = ""
    published_at: str = ""
    image_url: str = ""
    body: str = ""
    extra_images: tuple[str, ...] = ()


@dataclass(frozen=True)
class RedeemCode:
    code: str
    reward: str
    source: str
    status: str = "active"  # "active" | "expired"
    first_seen_at: str = ""
    last_seen_at: str = ""


@dataclass(frozen=True)
class EventCountdown:
    event_id: int
    chat_id: int
    name: str
    ends_at_utc: datetime
    notified_24h: bool = False
    notified_1h: bool = False
    notified_end: bool = False


@dataclass(frozen=True)
class Subscriber:
    chat_id: int
    news_enabled: bool = True
    codes_enabled: bool = True
    resets_enabled: bool = True
    created_at: str = ""
