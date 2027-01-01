from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class NewsItem:
    item_id: str
    title: str
    url: str
    category: str  # "Upcoming Players" | "Season Changes" | "Patch Notes" | "Live Event" | "Official News" | "Community News"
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
class PlayerCard:
    asset_id: int
    name: str
    card_name: str
    ovr: int
    position: str
    program: str = ""
    event_tag: str = ""
    section: str = "latest"  # "event" | "latest" | "top"
    image_url: str = ""
    pac: int = 0
    sho: int = 0
    pas: int = 0
    dri: int = 0
    def_stat: int = 0
    phy: int = 0
    skill_moves: int = 0
    weak_foot: int = 0
    preferred_foot: str = ""
    work_rate: str = ""
    height_cm: int = 0
    meta_rating: float = 0.0
    base_price: int = 0
    shard_cost: int = 0
    shard_sell: int = 0
    auctionable: bool = True
    playstyles: tuple[str, ...] = ()
    detailed_stats: tuple[tuple[str, int], ...] = ()
    added_at: str = ""


@dataclass(frozen=True)
class TopPlayerEntry:
    position: str
    rank: int
    name: str
    card_id: str = ""
    program: str = ""
    shard_value: int = 0
    weak_foot: int = 0
    skill_moves: int = 0
    preferred_foot: str = ""
    image_url: str = ""
    render_url: str = ""
    updated_date: str = ""
    source: str = "FC Mobile Forum"


@dataclass(frozen=True)
class Subscriber:
    chat_id: int
    news_enabled: bool = True
    codes_enabled: bool = True
    resets_enabled: bool = True
    players_enabled: bool = True
    created_at: str = ""
