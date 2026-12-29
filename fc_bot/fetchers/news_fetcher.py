from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime
from urllib.parse import urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup, Tag

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.models import NewsItem

logger = logging.getLogger(__name__)

EA_NEWS_URL = "https://www.ea.com/games/ea-sports-fc/fc-mobile/news"
EA_NEWS_URL_RU = "https://www.ea.com/ru/games/ea-sports-fc/fc-mobile/news"
MRBELIEVER_BASE_URL = "https://mrbelieverhub.com"
MRBELIEVER_NEWS_PAGE_URL = "https://mrbelieverhub.com/fc-mobile-news"
MRBELIEVER_WP_NEWS_URL = "https://mrbelieverhub.com/wp-json/wp/v2/posts?categories=1069&per_page=15&_embed"
GOOGLE_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
RU_ACCEPT_LANGUAGE = "ru-RU,ru;q=0.9,en-US;q=0.7,en;q=0.5"
GOOGLE_NEWS_RSS_URL = (
    "https://news.google.com/rss/search?"
    "q=%22FC+Mobile%22+(update+OR+%22patch+notes%22+OR+%22pitch+notes%22+OR+event+OR+%22redeem%22)"
    "&hl=en-US&gl=US&ceid=US:en"
)

_WEEK_NUMBER_RE = re.compile(
    r"\b(?:weeks?\s*\d+|w\d+(?:\s*[-–—]\s*\d+)?|недел[яиейью]\s*\d+|\d+\s*[-–—]?(?:я|й|ю)?\s*недел[яиейью])\b",
    re.IGNORECASE,
)

_UPCOMING_PLAYER_CONTEXT_KEYWORDS = (
    "prediction",
    "leak",
    "upcoming",
    "confirmed",
    "teaser",
    "reveal",
    "player",
    "icon",
    "hero",
    "draft",
    "box",
    "ovr",
    "card",
    "lineup",
    "roster",
    "next week",
    "arrives",
    "gallery",
    "прогноз",
    "утечк",
    "слив",
    "предстоящ",
    "следующ",
    "игрок",
    "кумир",
    "геро",
    "драфт",
)

_SEASON_CHANGE_TITLE_KEYWORDS = (
    "new beta",
    "limited beta",
    "beta feature",
    "beta leak",
    "playstyle",
    "next season",
    "new season",
    "season reset",
    "season update",
    "season change",
    "fc mobile 27 update",
    "fc mobile 28 update",
    "patch note",
    "pitch note",
    "gameplay update",
    "gameplay change",
    "title update",
    "deep dive",
    "new mode",
    "elite rank up",
    "новый сезон",
    "следующий сезон",
    "бета",
    "стили игры",
    "полевые заметки",
    "обновление геймплея",
    "обновления игры",
    "патч",
)

_SEASON_CHANGE_EXCLUDE_KEYWORDS = (
    "trivia",
    "guide",
    "pro tips",
    "pros & cons",
    "pros and cons",
    "card review",
    "player review",
    "how to ",
    "redeem code",
    "active codes",
    "winter market",
    "winter sale",
    "reward calendar",
    "vote now",
)

_UPCOMING_EXCLUDE_TITLE_KEYWORDS = (
    "trivia",
    "event guide",
    "pro tips",
    "preparation guide",
    "prep guide",
    "pros & cons",
    "pros and cons",
    "rank up points guide",
    "vouchers guide",
    "skill points guide",
    "investment guide",
    "how to ",
    "card review",
    "player review",
    "patch notes",
    "pitch notes",
    "gameplay update",
    "limited beta",
    "new beta",
    "livestream alert",
    "stream summary",
    "playstyle edit",
    "playstyles draft",
    "redeem code",
    "active codes",
    "winter market",
    "reward calendar",
)

_UPCOMING_NON_WEEK_EXCLUDE_KEYWORDS = (
    "winter sale",
    "black friday",
    "store box",
    "toty concept",
)

_NON_PLAYER_SECTION_HEADINGS = (
    "related guide",
    "related post",
    "latest video",
    "redeem code",
    "winter market",
    "market price",
    "extra time",
    "new year countdown",
    "new year 2027 gifts",
    "mystery event",
    "google play",
    "quick status",
    "live dec",
    "how to redeem",
    "trivia",
    "faq",
    "conclusion",
    "final thoughts",
    "stellar:",
    "capricorn",
    "playstyle twist",
)

_GREETING_LINE_RE = re.compile(
    r"^(?:what\s+is\s+up|hey\s+believers|welcome\s+back|hello\s+believers)\b",
    re.IGNORECASE,
)

_QUOTE_LINE_RE = re.compile(r'^[“"«]|—\s*@')

_PATCH_KEYWORDS = (
    "patch note",
    "pitch note",
    "gameplay update",
    "title update",
    "tuning",
    "maintenance",
    "changelog",
    "hotfix",
    "update ",
    "полевые заметки",
    "заметки об обновлен",
    "обновления игры",
    "обновлени",
    "патч",
    "исправлени",
    "техработ",
)
_EVENT_KEYWORDS = (
    "event",
    "toty",
    "tots",
    "winter",
    "carnival",
    "champions league",
    "ucl",
    "euro",
    "ballon",
    "star pass",
    "campaign",
    "promo",
    "icon",
    "heroes",
    "fest",
    "событи",
    "испытани",
    "команда года",
    "команда сезона",
    "зимн",
    "лига чемпионов",
    "кумир",
    "геро",
    "звездный абонемент",
    "кампани",
    "пятерк",
)
_FC_MOBILE_KEYWORDS = ("fc mobile", "eafc mobile", "easfcmobile", "fut mobile")

_BOILERPLATE_PHRASES = (
    "cookie preferences",
    "user agreement",
    "privacy & cookie policy",
    "your privacy choices",
    "legal & privacy",
    "terms of service",
    "download on the app store",
    "get it on google play",
    "follow us on",
    "join the conversation",
    "subscribe to ea",
    "related news",
    "latest news",
    "view all news",
    "sign up today to receive",
    "electronic arts inc.",
    "настройки файлов cookie",
    "пользовательское соглашение",
    "политика конфиденциальности",
    "условия использования",
    "загрузите в app store",
    "скачать в app store",
    "доступно в google play",
    "подпишитесь на ea",
    "связанные новости",
    "последние новости",
    "свежие новости",
    "смотреть все новости",
    "присоединяйтесь к обсуждению",
)

_IMAGE_SKIP_KEYWORDS = (
    "logo",
    "icon",
    "avatar",
    "badge",
    "rating",
    "esrb",
    "pegi",
    "app-store",
    "google-play",
    "apple-store",
    "nav-logo",
    "social",
)

_MONTH_DATE_RE = re.compile(
    r"\b("
    r"January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
    r")\s+(\d{1,2}),?\s+(\d{4})\b",
    re.IGNORECASE,
)

_RU_MONTHS = {
    "январ": 1,
    "янв": 1,
    "феврал": 2,
    "фев": 2,
    "март": 3,
    "мар": 3,
    "апрел": 4,
    "апр": 4,
    "май": 5,
    "мая": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "авг": 8,
    "сентябр": 9,
    "сент": 9,
    "сен": 9,
    "октябр": 10,
    "окт": 10,
    "ноябр": 11,
    "ноя": 11,
    "декабр": 12,
    "дек": 12,
}

_RU_MONTH_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+("
    r"января|январь|янв\.?|"
    r"февраля|февраль|фев\.?|"
    r"марта|март|мар\.?|"
    r"апреля|апрель|апр\.?|"
    r"мая|май|"
    r"июня|июнь|июн\.?|"
    r"июля|июль|июл\.?|"
    r"августа|август|авг\.?|"
    r"сентября|сентябрь|сент\.?|сен\.?|"
    r"октября|октябрь|окт\.?|"
    r"ноября|ноябрь|ноя\.?|"
    r"декабря|декабрь|дек\.?"
    r")\s+(\d{4})(?:\s*г\.?(?!\w)|\b)",
    re.IGNORECASE,
)

_EA_LOCALE_PREFIX_RE = re.compile(r"^/[a-z]{2}(?:-[a-z]{2})?(?=/games/)", re.IGNORECASE)
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text or ""))


def make_item_id(url: str, title: str = "") -> str:
    parsed = urlparse(url.strip())
    if parsed.netloc:
        netloc = parsed.netloc.lower()
        path = parsed.path.rstrip("/")
        if netloc.endswith("ea.com"):
            path = _EA_LOCALE_PREFIX_RE.sub("", path)
        canonical = f"{netloc}{path}"
    else:
        canonical = title.strip().lower()
    if not canonical:
        canonical = title.strip().lower()
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]


def is_upcoming_players_news(title: str, summary: str = "") -> bool:
    """Return True only for news about upcoming next-week players (e.g. Winter Wonders Week 3 predictions/leaks)."""
    clean_title = (title or "").strip().lower()
    if not clean_title:
        return False
    combined = f"{clean_title} {(summary or '').strip().lower()}"

    has_week_num = bool(_WEEK_NUMBER_RE.search(clean_title))

    if any(kw in clean_title for kw in _UPCOMING_EXCLUDE_TITLE_KEYWORDS):
        # Allow if the title explicitly highlights a weekly player drop despite mentioning e.g. redeem code
        if not (has_week_num and any(k in clean_title for k in ("player", "icon", "hero", "prediction", "confirmed", "draft", "leak"))):
            return False

    if not has_week_num and any(kw in clean_title for kw in _UPCOMING_NON_WEEK_EXCLUDE_KEYWORDS):
        return False

    # 1. Explicit weekly player release/leak/prediction (e.g., "Winter Wonders Week 3 Predictions", "Rivals Week 2 Confirmed Icons")
    if has_week_num and any(kw in combined for kw in _UPCOMING_PLAYER_CONTEXT_KEYWORDS):
        return True

    # 2. Explicit upcoming / next-week player news
    if any(marker in clean_title for marker in ("upcoming", "next week", "предстоящ", "следующ")):
        if any(k in combined for k in ("player", "icon", "hero", "card", "ovr", "draft", "roster", "lineup", "игрок", "кумир", "геро")):
            return True

    # 3. Draft / Confirmed player leaks (e.g. "Rivals Box G, Draft H & Leaks", "Confirmed Icons & Live Players")
    if re.search(r"\bdrafts?\b", clean_title) and any(
        k in clean_title for k in ("leak", "prediction", "player", "confirmed", "upcoming", "icon", "hero")
    ):
        return True

    if "confirmed" in clean_title and any(k in clean_title for k in ("player", "icon", "hero", "card", "lineup")):
        return True

    if any(phrase in clean_title for phrase in ("leaked players", "predicted players", "upcoming players", "new players leak")):
        return True

    return False


def is_season_change_news(title: str, summary: str = "") -> bool:
    """Return True for news about next-season or core gameplay/feature changes (Beta, PlayStyles, Patch Notes, etc.)."""
    clean_title = (title or "").strip().lower()
    if not clean_title:
        return False
    if any(kw in clean_title for kw in _SEASON_CHANGE_EXCLUDE_KEYWORDS):
        return False
    return any(kw in clean_title for kw in _SEASON_CHANGE_TITLE_KEYWORDS)


def is_relevant_news(title: str, summary: str = "") -> bool:
    """Return True for upcoming next-week players OR next-season/gameplay changes."""
    return is_upcoming_players_news(title, summary) or is_season_change_news(title, summary)


def relevant_news_category(title: str, summary: str = "") -> str:
    if is_upcoming_players_news(title, summary):
        return "Upcoming Players"
    if is_season_change_news(title, summary):
        return "Season Changes"
    return ""


def classify_news(title: str, summary: str = "", *, official: bool = False) -> str:
    if not official and is_upcoming_players_news(title, summary):
        return "Upcoming Players"
    haystack = f"{title} {summary}".lower()
    if any(kw in haystack for kw in _PATCH_KEYWORDS):
        return "Patch Notes"
    if not official and is_season_change_news(title, summary):
        return "Season Changes"
    if any(kw in haystack for kw in _EVENT_KEYWORDS):
        return "Live Event"
    return "Official News" if official else "Community News"


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    if "<" not in raw and "&" not in raw:
        text = re.sub(r"\s+", " ", raw).strip()
    else:
        text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
        text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([.,!?;:])", r"\1", text)


def normalize_image_url(raw_url: str, base_url: str = "https://www.ea.com") -> str:
    """Resolve relative image URLs and strip EA CDN crop queries that Telegram URL fetchers sometimes reject."""
    url = (raw_url or "").strip()
    if not url or url.startswith("data:"):
        return ""
    # Handle srcset values like "https://... 1x, https://... 2x"
    if " " in url and ("," in url or url.endswith(("1x", "2x", "3x", "w"))):
        url = url.split(",")[0].strip().split()[0].strip()
    full_url = urljoin(base_url, url)
    parsed = urlparse(full_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    if "drop-assets.ea.com" in parsed.netloc.lower() and parsed.query:
        # Clean direct image path works reliably in Telegram without query parentheses/commas
        full_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return full_url


def _is_usable_article_image(url: str) -> bool:
    if not url:
        return False
    lower = url.lower()
    if lower.endswith(".svg"):
        return False
    path = urlparse(lower).path
    filename = path.rsplit("/", 1)[-1]
    return not any(skip in filename for skip in _IMAGE_SKIP_KEYWORDS)


def normalize_date_str(raw: str) -> str:
    """Normalize ISO timestamps, English dates ('December 17, 2026'), or Russian dates ('17 декабря 2026 г.') to YYYY-MM-DD."""
    text = (raw or "").strip()
    if not text:
        return ""
    iso_match = re.search(r"\b(\d{4}-\d{2}-\d{2})(?!\d)", text)
    if iso_match:
        return iso_match.group(1)
    m = _MONTH_DATE_RE.search(text)
    if m:
        month_str, day_str, year_str = m.group(1), m.group(2), m.group(3)
        for fmt in ("%B %d %Y", "%b %d %Y"):
            try:
                dt = datetime.strptime(f"{month_str} {day_str} {year_str}", fmt)
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                continue
    ru_m = _RU_MONTH_DATE_RE.search(text)
    if ru_m:
        day_num = int(ru_m.group(1))
        month_raw = ru_m.group(2).lower().rstrip(".")
        year_num = int(ru_m.group(3))
        month_num = None
        for prefix, num in _RU_MONTHS.items():
            if month_raw.startswith(prefix):
                month_num = num
                break
        if month_num is not None:
            try:
                return datetime(year_num, month_num, day_num).strftime("%Y-%m-%d")
            except ValueError:
                pass
    return ""


def _extract_img_from_tag(tag: Tag | None, base_url: str) -> str:
    if tag is None:
        return ""
    img = tag.find("img")
    if img:
        for attr in ("src", "data-src", "data-lazy-src", "srcset"):
            val = img.get(attr)
            if isinstance(val, str):
                candidate = normalize_image_url(val, base_url)
                if _is_usable_article_image(candidate):
                    return candidate
    source = tag.find("source", srcset=True)
    if source and isinstance(source.get("srcset"), str):
        candidate = normalize_image_url(source["srcset"], base_url)
        if _is_usable_article_image(candidate):
            return candidate
    return ""


def _extract_image_from_json_dict(obj: dict, base_url: str) -> str:
    for key in ("image", "imageUrl", "thumbnail", "thumbnailUrl", "featuredImage", "heroImage", "media"):
        val = obj.get(key)
        if isinstance(val, str):
            candidate = normalize_image_url(val, base_url)
            if _is_usable_article_image(candidate):
                return candidate
        elif isinstance(val, dict):
            nested = val.get("url") or val.get("src") or val.get("path")
            if isinstance(nested, str):
                candidate = normalize_image_url(nested, base_url)
                if _is_usable_article_image(candidate):
                    return candidate
        elif isinstance(val, list) and val:
            first = val[0]
            if isinstance(first, str):
                candidate = normalize_image_url(first, base_url)
                if _is_usable_article_image(candidate):
                    return candidate
            elif isinstance(first, dict):
                nested = first.get("url") or first.get("src")
                if isinstance(nested, str):
                    candidate = normalize_image_url(nested, base_url)
                    if _is_usable_article_image(candidate):
                        return candidate
    return ""


def _extract_from_json_blob(obj: object, base_url: str, results: list[NewsItem], seen_urls: set[str]) -> None:
    """Recursively scan JSON-LD / Next.js state for FC Mobile news article dicts."""
    if isinstance(obj, list):
        for elem in obj:
            _extract_from_json_blob(elem, base_url, results, seen_urls)
        return
    if not isinstance(obj, dict):
        return

    href = obj.get("url") or obj.get("slug") or obj.get("href") or obj.get("path")
    title = obj.get("title") or obj.get("headline") or obj.get("name")
    if isinstance(href, str) and isinstance(title, str) and "/fc-mobile/news/" in href:
        full_url = urljoin(base_url, href)
        clean_title = _strip_html(title)
        if clean_title and full_url not in seen_urls and full_url.rstrip("/") != EA_NEWS_URL:
            seen_urls.add(full_url)
            summary = _strip_html(str(obj.get("description") or obj.get("summary") or obj.get("subtitle") or ""))
            published = normalize_date_str(
                str(obj.get("datePublished") or obj.get("publishedAt") or obj.get("date") or "")
            )
            image_url = _extract_image_from_json_dict(obj, base_url)
            results.append(
                NewsItem(
                    item_id=make_item_id(full_url, clean_title),
                    title=clean_title,
                    url=full_url,
                    category=classify_news(clean_title, summary, official=True),
                    source="EA Official",
                    summary=summary,
                    published_at=published,
                    image_url=image_url,
                )
            )

    for value in obj.values():
        if isinstance(value, (dict, list)):
            _extract_from_json_blob(value, base_url, results, seen_urls)


def parse_ea_news_html(html_text: str, base_url: str = "https://www.ea.com") -> list[NewsItem]:
    """Parse articles (including banner images & publish dates) from the official EA Sports FC Mobile news page."""
    soup = BeautifulSoup(html_text, "html.parser")
    results: list[NewsItem] = []
    seen_urls: set[str] = set()

    # 1. Check JSON-LD and Next.js __NEXT_DATA__ blocks first (cleanest structured data).
    for script in soup.find_all("script"):
        script_type = (script.get("type") or "").lower()
        script_id = (script.get("id") or "").lower()
        if script_type == "application/ld+json" or script_id == "__next_data__":
            raw_json = script.string or script.get_text()
            if not raw_json:
                continue
            try:
                parsed = json.loads(raw_json)
                _extract_from_json_blob(parsed, base_url, results, seen_urls)
            except json.JSONDecodeError:
                continue

    # 2. Check EA custom web components (<ea-tile>, <ea-card>).
    for tile in soup.find_all(["ea-tile", "ea-card"]):
        title = _strip_html(
            tile.get("title-text")
            or tile.get("heading")
            or (tile.find(["h1", "h2", "h3", "h4"]).get_text(" ", strip=True) if tile.find(["h1", "h2", "h3", "h4"]) else "")
        )
        link_el = tile.find("a", href=True)
        href = tile.get("cta-href") or tile.get("href") or (link_el["href"] if link_el else "")
        if not title or not href or "/fc-mobile/news/" not in href:
            continue
        full_url = urljoin(base_url, href)
        if full_url in seen_urls or full_url.rstrip("/") == EA_NEWS_URL:
            continue
        seen_urls.add(full_url)
        summary = _strip_html(tile.get("copy-text") or tile.get("description") or "")
        published = normalize_date_str(tile.get("eyebrow-secondary-text") or tile.get("date") or "")
        image_url = normalize_image_url(tile.get("media") or tile.get("image") or "", base_url) or _extract_img_from_tag(tile, base_url)
        results.append(
            NewsItem(
                item_id=make_item_id(full_url, title),
                title=title,
                url=full_url,
                category=classify_news(title, summary, official=True),
                source="EA Official",
                summary=summary,
                published_at=published,
                image_url=image_url,
            )
        )

    # 3. Scan <a> cards pointing to /fc-mobile/news/<article-slug> (modern EA Next.js cards).
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if "/fc-mobile/news/" not in href:
            continue
        full_url = urljoin(base_url, href)
        path = urlparse(full_url).path.rstrip("/")
        if path.endswith("/fc-mobile/news") or full_url in seen_urls:
            continue

        heading = anchor.find(["h1", "h2", "h3", "h4"])
        title = _strip_html(heading.get_text(" ", strip=True) if heading else anchor.get_text(" ", strip=True))
        if len(title) < 6:
            parent = anchor.find_parent(["article", "div", "li"])
            if parent:
                p_heading = parent.find(["h1", "h2", "h3", "h4"])
                if p_heading:
                    title = _strip_html(p_heading.get_text(" ", strip=True))
        if len(title) < 6 or title.lower() in {"read more", "learn more", "view all"}:
            continue

        seen_urls.add(full_url)
        container = anchor if anchor.find("img") else anchor.find_parent(["article", "div", "li"])
        image_url = _extract_img_from_tag(anchor, base_url) or _extract_img_from_tag(container, base_url)

        raw_card_text = anchor.get_text(" ", strip=True)
        published = normalize_date_str(raw_card_text)
        if not published and container is not None:
            published = normalize_date_str(container.get_text(" ", strip=True))

        # Remove leading "News Article <Date>" / Russian eyebrow prefixes if anchor had no heading element
        if not heading and published:
            cleaned = re.sub(
                r"^(?:News Article|Game Updates?|Новостная статья|Обновления игры|Полевые заметки)\s+",
                "",
                title,
                flags=re.IGNORECASE,
            )
            cleaned = _MONTH_DATE_RE.sub("", cleaned)
            cleaned = _RU_MONTH_DATE_RE.sub("", cleaned).strip(" .-|•")
            if len(cleaned) >= 6:
                title = cleaned

        summary = ""
        if container is not None:
            for para in container.find_all("p"):
                p_text = _strip_html(para.get_text(" ", strip=True))
                if p_text and p_text != title and not _MONTH_DATE_RE.fullmatch(p_text):
                    summary = p_text
                    break

        results.append(
            NewsItem(
                item_id=make_item_id(full_url, title),
                title=title,
                url=full_url,
                category=classify_news(title, summary, official=True),
                source="EA Official",
                summary=summary,
                published_at=published,
                image_url=image_url,
            )
        )

    return results[:15]


def _is_non_player_section_heading(text: str) -> bool:
    low = (text or "").strip().lower()
    return any(kw in low for kw in _NON_PLAYER_SECTION_HEADINGS)


def _shorten_bullet(text: str, max_len: int = 96) -> str:
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if len(clean) <= max_len:
        return clean
    cut = clean[: max_len - 1].rsplit(" ", 1)[0].rstrip(" ,;:-—|(")
    if not cut:
        cut = clean[: max_len - 1].rstrip()
    return cut + "…"


def _format_html_table_rows(table: Tag, *, compact: bool = False) -> list[str]:
    """Convert an HTML table of upcoming players into readable bullet lines."""
    rows: list[str] = []
    for row_idx, tr in enumerate(table.find_all("tr")):
        ths = tr.find_all("th")
        cells = [_strip_html(c.get_text(" ", strip=True)) for c in tr.find_all(["th", "td"])]
        cells = [c for c in cells if c]
        if not cells:
            continue
        # Skip header row
        if row_idx == 0 and (
            ths
            or any(
                h in cells[0].lower()
                for h in ("player", "draft", "item", "ovr", "position", "name", "box", "week")
            )
        ):
            continue
        if compact:
            # Trim overly verbose final-column notes (e.g. PlayStyle icon commentary) to keep bullets short
            cleaned_cells: list[str] = []
            for idx, cell in enumerate(cells):
                if idx == len(cells) - 1 and len(cell) > 48:
                    # Keep shards info if present at end of a long note
                    shard_m = re.search(r"\(([\d,]+\s*Shards?)\)", cell, re.IGNORECASE)
                    prefix = cell.split("—", 1)[0].strip() if "—" in cell else _shorten_bullet(cell, 44)
                    cell = f"{prefix} ({shard_m.group(1)})" if shard_m and shard_m.group(1) not in prefix else _shorten_bullet(prefix, 48)
                cleaned_cells.append(cell)
            rows.append("• " + _shorten_bullet(" | ".join(cleaned_cells), 96))
        else:
            rows.append("• " + " | ".join(cells))
    return rows


def _extract_player_key_from_bullet(line: str) -> str:
    """Return a normalized player name key if a table bullet contains a player name + OVR, for deduplication."""
    raw = line.lstrip("• ").strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 2:
        return ""
    # Find the cell containing an OVR (e.g. '124 GK' or '124') and take the adjacent player name cell
    for idx, part in enumerate(parts):
        if re.search(r"\b1[0-3]\d\b", part):
            name_cell = parts[idx - 1] if idx > 0 else ""
            if name_cell and not re.match(r"^(?:draft|box|week)\b", name_cell, re.IGNORECASE):
                return re.sub(r"\W+", "", name_cell.lower())
    return ""


def _extract_short_highlights_and_images(
    root: Tag,
    *,
    base_url: str,
    existing_image_url: str = "",
    max_bullets: int = 8,
) -> tuple[str, list[str], str]:
    """Extract ONLY short, scannable bullet points (no long prose) and relevant images."""
    root_copy = BeautifulSoup(str(root), "html.parser")
    for noisy in root_copy.find_all(["nav", "footer", "aside", "script", "style", "noscript", "form", "button"]):
        noisy.decompose()

    image_url = existing_image_url
    seen_imgs: set[str] = {image_url} if image_url else set()
    extra_images: list[str] = []

    table_bullets: list[str] = []
    list_bullets: list[str] = []
    heading_fallbacks: list[str] = []
    seen_norm: set[str] = set()
    seen_players: set[str] = set()
    skip_section = False

    for el in root_copy.find_all(["h2", "h3", "table", "li", "img"]):
        if el.name == "h2":
            text = _strip_html(el.get_text(" ", strip=True))
            if _is_non_player_section_heading(text):
                skip_section = True
                continue
            skip_section = False
            if 6 <= len(text) <= 95 and not any(p in text.lower() for p in _BOILERPLATE_PHRASES):
                heading_fallbacks.append(f"• {_shorten_bullet(text, 90)}")
            continue

        if el.name == "h3":
            text = _strip_html(el.get_text(" ", strip=True))
            if _is_non_player_section_heading(text):
                skip_section = True
                continue
            continue

        if skip_section:
            continue

        if el.name == "img":
            raw_src = el.get("src") or el.get("data-src") or ""
            cand = normalize_image_url(str(raw_src), base_url)
            if not _is_usable_article_image(cand) or cand in seen_imgs:
                continue
            seen_imgs.add(cand)
            if not image_url:
                image_url = cand
            elif len(extra_images) < 5:
                extra_images.append(cand)
            continue

        if el.name == "table":
            for line in _format_html_table_rows(el, compact=True):
                norm = re.sub(r"\W+", "", line.lower())
                if not norm or norm in seen_norm:
                    continue
                pkey = _extract_player_key_from_bullet(line)
                if pkey and pkey in seen_players:
                    continue
                seen_norm.add(norm)
                if pkey:
                    seen_players.add(pkey)
                table_bullets.append(line)
            continue

        if el.name == "li":
            if el.find_parent("table") is not None:
                continue
            text = _strip_html(el.get_text(" ", strip=True))
            if len(text) < 12 or _GREETING_LINE_RE.match(text) or _QUOTE_LINE_RE.search(text):
                continue
            lower = text.lower()
            if any(phrase in lower for phrase in _BOILERPLATE_PHRASES):
                continue
            if any(skip in lower for skip in ("redeem code", "check our ", "watch our ", "claim rewards on our")):
                continue
            short_line = f"• {_shorten_bullet(text, 94)}"
            norm = re.sub(r"\W+", "", short_line.lower())
            if norm and norm not in seen_norm:
                seen_norm.add(norm)
                list_bullets.append(short_line)

    # Combine concisely: prioritize structured player tables, then key change bullets, then headings
    chosen: list[str] = []
    for line in table_bullets:
        chosen.append(line)
        if len(chosen) >= max_bullets:
            break
    if len(chosen) < max_bullets:
        for line in list_bullets:
            chosen.append(line)
            if len(chosen) >= max_bullets:
                break
    if not chosen:
        chosen = heading_fallbacks[:max_bullets]

    return "\n".join(chosen), extra_images, image_url


def _extract_content_blocks_and_images(
    root: Tag,
    *,
    base_url: str,
    existing_image_url: str = "",
    page_title: str = "",
    upcoming_players_only: bool = False,
) -> tuple[str, list[str], str]:
    """Extract clean readable text blocks (including tables) and usable images from an article container."""
    root_copy = BeautifulSoup(str(root), "html.parser")
    for noisy in root_copy.find_all(["nav", "footer", "aside", "script", "style", "noscript", "form", "button"]):
        noisy.decompose()

    norm_title = re.sub(r"\W+", "", page_title.lower()) if page_title else ""
    image_url = existing_image_url
    seen_imgs: set[str] = {image_url} if image_url else set()
    extra_images: list[str] = []
    body_blocks: list[str] = []
    seen_blocks: set[str] = set()
    skip_section = False

    for el in root_copy.find_all(["h2", "h3", "p", "li", "table", "img"]):
        if el.name == "h2":
            text = _strip_html(el.get_text(" ", strip=True))
            if upcoming_players_only and _is_non_player_section_heading(text):
                skip_section = True
                continue
            skip_section = False
            if len(text) < 4 or len(text) > 120:
                continue
            lower = text.lower()
            if any(phrase in lower for phrase in _BOILERPLATE_PHRASES):
                continue
            norm = re.sub(r"\W+", "", lower)
            if norm and norm != norm_title and norm not in seen_blocks:
                seen_blocks.add(norm)
                body_blocks.append(f"## {text}")
            continue

        if el.name == "h3":
            text = _strip_html(el.get_text(" ", strip=True))
            if upcoming_players_only and _is_non_player_section_heading(text):
                skip_section = True
                continue
            if skip_section or len(text) < 4 or len(text) > 120:
                continue
            lower = text.lower()
            if any(phrase in lower for phrase in _BOILERPLATE_PHRASES):
                continue
            norm = re.sub(r"\W+", "", lower)
            if norm and norm != norm_title and norm not in seen_blocks:
                seen_blocks.add(norm)
                body_blocks.append(f"## {text}")
            continue

        if skip_section:
            continue

        if el.name == "img":
            raw_src = el.get("src") or el.get("data-src") or ""
            cand = normalize_image_url(str(raw_src), base_url)
            if not _is_usable_article_image(cand) or cand in seen_imgs:
                continue
            seen_imgs.add(cand)
            if not image_url:
                image_url = cand
            elif len(extra_images) < 5:
                extra_images.append(cand)
            continue

        if el.name == "table":
            for line in _format_html_table_rows(el):
                norm = re.sub(r"\W+", "", line.lower())
                if norm and norm not in seen_blocks:
                    seen_blocks.add(norm)
                    body_blocks.append(line)
            continue

        # Skip text nodes inside tables (already formatted cleanly above) or nested <p> inside <li>
        if el.find_parent("table") is not None:
            continue
        if el.name == "p" and el.find_parent("li") is not None:
            continue

        text = _strip_html(el.get_text(" ", strip=True))
        if len(text) < 4:
            continue
        if upcoming_players_only and _GREETING_LINE_RE.match(text):
            continue
        lower = text.lower()
        if any(phrase in lower for phrase in _BOILERPLATE_PHRASES):
            continue
        norm = re.sub(r"\W+", "", lower)
        if not norm or norm == norm_title or norm in seen_blocks:
            continue
        if el.name == "li":
            if len(text) < 12:
                continue
            seen_blocks.add(norm)
            body_blocks.append(f"• {text}")
        else:
            if len(text) < 20:
                continue
            seen_blocks.add(norm)
            body_blocks.append(text)

    # Remove trailing orphan headings with no content under them
    while body_blocks and body_blocks[-1].startswith("## "):
        body_blocks.pop()

    body_text = "\n\n".join(body_blocks)
    if len(body_text) > 8000:
        body_text = body_text[:7997].rsplit(" ", 1)[0].rstrip() + "..."
    return body_text, extra_images, image_url


def parse_article_html(
    html_text: str,
    base_url: str = "https://www.ea.com",
    *,
    upcoming_players_only: bool = False,
) -> dict[str, object]:
    """Extract og:image, summary, publish date, readable body text, and extra images from an article page."""
    soup = BeautifulSoup(html_text, "html.parser")

    def _meta(prop_or_name: str) -> str:
        tag = soup.find("meta", attrs={"property": prop_or_name}) or soup.find("meta", attrs={"name": prop_or_name})
        return _strip_html(tag.get("content", "")) if tag and tag.get("content") else ""

    image_url = normalize_image_url(_meta("og:image") or _meta("twitter:image"), base_url)
    if not _is_usable_article_image(image_url):
        image_url = ""

    summary = _meta("og:description") or _meta("description")
    published_at = normalize_date_str(
        _meta("article:published_time") or _meta("og:updated_time") or _meta("pubdate")
    )

    root = soup.find("main") or soup.find("article") or soup.body
    body_text = ""
    extra_images: list[str] = []

    if root is not None:
        if upcoming_players_only:
            body_text, extra_images, image_url = _extract_short_highlights_and_images(
                root,
                base_url=base_url,
                existing_image_url=image_url,
            )
        else:
            body_text, extra_images, image_url = _extract_content_blocks_and_images(
                root,
                base_url=base_url,
                existing_image_url=image_url,
                page_title=_meta("og:title"),
                upcoming_players_only=False,
            )

    if not summary and body_text:
        for block in body_text.split("\n\n"):
            if not block.startswith("## "):
                summary = block.lstrip("• ").strip()[:220]
                break

    return {
        "image_url": image_url,
        "summary": summary,
        "published_at": published_at,
        "body": body_text,
        "extra_images": tuple(extra_images),
    }


def parse_mrbeliever_wp_posts(
    posts: list[dict],
    *,
    upcoming_only: bool = True,
    limit: int = 10,
) -> list[NewsItem]:
    """Parse WordPress REST API posts from MrBelieverHub into concise picture cards (upcoming players & season changes)."""
    results: list[NewsItem] = []
    seen_ids: set[str] = set()

    for post in posts:
        if not isinstance(post, dict):
            continue
        raw_title = (post.get("title") or {}).get("rendered") if isinstance(post.get("title"), dict) else ""
        title = _strip_html(str(raw_title or ""))
        if not title:
            continue

        raw_excerpt = (post.get("excerpt") or {}).get("rendered") if isinstance(post.get("excerpt"), dict) else ""
        excerpt = _strip_html(str(raw_excerpt or ""))

        category = relevant_news_category(title, excerpt) if upcoming_only else classify_news(title, excerpt, official=False)
        if upcoming_only and not category:
            continue

        slug = str(post.get("slug") or "").strip().strip("/")
        link = f"{MRBELIEVER_NEWS_PAGE_URL}/{slug}" if slug else str(post.get("link") or "").strip()
        if not link:
            continue

        item_id = make_item_id(link, title)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        published_at = normalize_date_str(str(post.get("date") or post.get("date_gmt") or ""))

        # Extract featured banner from _embedded["wp:featuredmedia"]
        featured_url = ""
        embedded = post.get("_embedded")
        if isinstance(embedded, dict):
            media_list = embedded.get("wp:featuredmedia")
            if isinstance(media_list, list) and media_list and isinstance(media_list[0], dict):
                cand = normalize_image_url(str(media_list[0].get("source_url") or ""), MRBELIEVER_BASE_URL)
                if _is_usable_article_image(cand):
                    featured_url = cand

        raw_content = (post.get("content") or {}).get("rendered") if isinstance(post.get("content"), dict) else ""
        body_text = ""
        extra_images: list[str] = []
        image_url = featured_url
        if raw_content:
            content_soup = BeautifulSoup(str(raw_content), "html.parser")
            if upcoming_only:
                body_text, extra_images, image_url = _extract_short_highlights_and_images(
                    content_soup,
                    base_url=MRBELIEVER_BASE_URL,
                    existing_image_url=featured_url,
                )
            else:
                body_text, extra_images, image_url = _extract_content_blocks_and_images(
                    content_soup,
                    base_url=MRBELIEVER_BASE_URL,
                    existing_image_url=featured_url,
                    page_title=title,
                    upcoming_players_only=False,
                )

        if upcoming_only and not image_url:
            continue

        # Keep summary empty when concise bullets already exist so captions stay short and non-repetitive
        summary = "" if (upcoming_only and body_text) else (excerpt[:220] if excerpt else "")

        results.append(
            NewsItem(
                item_id=item_id,
                title=title,
                url=link,
                category=category,
                source="MrBelieverHub",
                summary=summary,
                published_at=published_at,
                image_url=image_url,
                body=body_text,
                extra_images=tuple(extra_images),
            )
        )
        if len(results) >= limit:
            break

    return results


def parse_mrbeliever_news_html(
    html_text: str,
    *,
    base_url: str = MRBELIEVER_NEWS_PAGE_URL,
    upcoming_only: bool = True,
    limit: int = 10,
) -> list[NewsItem]:
    """Fallback parser for https://mrbelieverhub.com/fc-mobile-news HTML listing."""
    soup = BeautifulSoup(html_text, "html.parser")
    results: list[NewsItem] = []
    seen_ids: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        href = anchor["href"].strip()
        if "/fc-mobile-news/" not in href:
            continue
        full_url = urljoin(base_url, href)
        path = urlparse(full_url).path.rstrip("/")
        if path.endswith("/fc-mobile-news"):
            continue

        container = anchor.find_parent(["article", "div", "li"]) or anchor
        heading = anchor.find(["h1", "h2", "h3", "h4"]) or container.find(["h1", "h2", "h3", "h4"])
        title = _strip_html(heading.get_text(" ", strip=True) if heading else anchor.get_text(" ", strip=True))
        if len(title) < 8 or title.lower() in {"read article", "read more", "news & leaks"}:
            slug_part = path.rsplit("/", 1)[-1].replace("-", " ").strip()
            if len(slug_part) < 8:
                continue
            title = slug_part.title()

        summary = ""
        for para in container.find_all("p"):
            p_text = _strip_html(para.get_text(" ", strip=True))
            if p_text and p_text != title and len(p_text) > 20:
                summary = p_text[:220]
                break

        category = relevant_news_category(title, summary) if upcoming_only else classify_news(title, summary, official=False)
        if upcoming_only and not category:
            continue

        item_id = make_item_id(full_url, title)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        image_url = _extract_img_from_tag(anchor, base_url) or _extract_img_from_tag(container, base_url)
        published_at = normalize_date_str(container.get_text(" ", strip=True))

        results.append(
            NewsItem(
                item_id=item_id,
                title=title,
                url=full_url,
                category=category,
                source="MrBelieverHub",
                summary=summary,
                published_at=published_at,
                image_url=image_url,
            )
        )
        if len(results) >= limit:
            break

    return results


def _extract_rss_image(entry: object, base_url: str) -> str:
    # 1. media:content / media:thumbnail
    for key in ("media_content", "media_thumbnail"):
        media_list = entry.get(key) if hasattr(entry, "get") else None
        if isinstance(media_list, list):
            for media in media_list:
                if isinstance(media, dict) and media.get("url"):
                    cand = normalize_image_url(str(media["url"]), base_url)
                    if _is_usable_article_image(cand):
                        return cand
    # 2. enclosures
    enclosures = entry.get("enclosures") if hasattr(entry, "get") else None
    if isinstance(enclosures, list):
        for enc in enclosures:
            if isinstance(enc, dict):
                enc_type = str(enc.get("type") or "").lower()
                href = enc.get("href") or enc.get("url")
                if href and (not enc_type or enc_type.startswith("image/")):
                    cand = normalize_image_url(str(href), base_url)
                    if _is_usable_article_image(cand):
                        return cand
    # 3. <img> inside summary/content HTML
    raw_html = ""
    if hasattr(entry, "get"):
        raw_html = str(entry.get("summary") or entry.get("description") or "")
        content_list = entry.get("content")
        if isinstance(content_list, list) and content_list and isinstance(content_list[0], dict):
            raw_html = f"{raw_html} {content_list[0].get('value', '')}"
    if "<img" in raw_html.lower():
        soup = BeautifulSoup(raw_html, "html.parser")
        return _extract_img_from_tag(soup, base_url)
    return ""


def parse_rss_feed(
    xml_text: str,
    *,
    source_name: str,
    official: bool = False,
    require_fc_mobile_keyword: bool = False,
    limit: int = 12,
) -> list[NewsItem]:
    """Parse an RSS or Atom feed into NewsItem entries (including embedded images)."""
    feed = feedparser.parse(xml_text)
    items: list[NewsItem] = []
    seen_ids: set[str] = set()

    for entry in feed.entries:
        title = _strip_html(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue
        raw_summary = entry.get("summary") or entry.get("description") or ""
        summary = _strip_html(raw_summary)
        if require_fc_mobile_keyword:
            combined = f"{title} {summary}".lower()
            if not any(kw in combined for kw in _FC_MOBILE_KEYWORDS):
                continue

        entry_source = source_name
        if hasattr(entry, "source") and isinstance(entry.source, dict) and entry.source.get("title"):
            entry_source = str(entry.source["title"])

        published = ""
        if entry.get("published_parsed"):
            pp = entry.published_parsed
            published = f"{pp.tm_year:04d}-{pp.tm_mon:02d}-{pp.tm_mday:02d}"
        elif entry.get("published"):
            published = normalize_date_str(str(entry.published))

        item_id = make_item_id(link, title)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        image_url = _extract_rss_image(entry, link)
        is_official = official or "ea.com" in link.lower() or "electronic arts" in entry_source.lower()
        clean_summary = summary[:280] if summary != title else ""
        items.append(
            NewsItem(
                item_id=item_id,
                title=title,
                url=link,
                category=classify_news(title, clean_summary, official=is_official),
                source=entry_source,
                summary=clean_summary,
                published_at=published,
                image_url=image_url,
                body=summary if len(summary) > 120 and summary != title else "",
            )
        )
        if len(items) >= limit:
            break

    return items


def _split_for_translation(text: str, max_chars: int = 1200) -> list[str]:
    """Split text into chunks <= max_chars while preserving paragraph breaks."""
    blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    if not blocks:
        return []
    chunks: list[str] = []
    current = ""
    for block in blocks:
        if len(block) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            remaining = block
            while len(remaining) > max_chars:
                cut = remaining[:max_chars].rsplit(" ", 1)[0].strip()
                if not cut:
                    cut = remaining[:max_chars]
                chunks.append(cut)
                remaining = remaining[len(cut) :].strip()
            if remaining:
                current = remaining
            continue
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = block
    if current:
        chunks.append(current)
    return chunks


async def translate_text_to_russian(client, text: str) -> str:
    """Translate non-Russian text to Russian via Google Translate with graceful fallback to original text."""
    clean = (text or "").strip()
    if not clean or has_cyrillic(clean):
        return clean

    chunks = _split_for_translation(clean, max_chars=1200)
    if not chunks:
        return clean

    translated_chunks: list[str] = []
    for chunk in chunks:
        try:
            resp = await client.post(
                GOOGLE_TRANSLATE_URL,
                params={"client": "gtx", "sl": "auto", "tl": "ru", "dt": "t"},
                data={"q": chunk},
                timeout=10.0,
            )
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, list) and payload and isinstance(payload[0], list):
                out = "".join(
                    str(seg[0]) for seg in payload[0] if isinstance(seg, list) and seg and seg[0] is not None
                ).strip()
                if out:
                    out = re.sub(r"(?m)^#\s*#\s*", "## ", out)
                    translated_chunks.append(out)
                    continue
        except Exception as exc:
            logger.debug("Russian translation fallback failed: %s", exc)
        translated_chunks.append(chunk)

    return "\n\n".join(translated_chunks).strip() or clean


def _is_player_roster_bullet(line: str) -> bool:
    """Detect structured player-table bullets (e.g. '• Theo Hernández | 124 LB | 68,900') that should not be machine-translated."""
    stripped = (line or "").strip()
    return stripped.startswith("• ") and "|" in stripped and bool(re.search(r"\b1[0-3]\d\b", stripped))


async def _translate_body_preserving_player_rows(client, body: str) -> str:
    """Translate prose/feature bullets to Russian while keeping player-roster table rows accurate (no mangled names/LB->lb)."""
    lines = [ln for ln in (body or "").splitlines() if ln.strip()]
    if not lines:
        return body

    translatable_indices: list[int] = []
    translatable_lines: list[str] = []
    for idx, line in enumerate(lines):
        if _is_player_roster_bullet(line) or has_cyrillic(line):
            continue
        translatable_indices.append(idx)
        translatable_lines.append(line)

    if not translatable_lines:
        return "\n".join(lines)

    translated_blob = await translate_text_to_russian(client, "\n\n".join(translatable_lines))
    translated_parts = [p.strip() for p in translated_blob.split("\n\n") if p.strip()]
    if len(translated_parts) == len(translatable_indices):
        for idx, new_line in zip(translatable_indices, translated_parts):
            lines[idx] = new_line
        return "\n".join(lines)

    # Fallback: translate line-by-line if paragraph count differed
    for idx in translatable_indices:
        lines[idx] = await translate_text_to_russian(client, lines[idx])
    return "\n".join(lines)


class NewsFetcher:
    """Fetches upcoming next-week FC Mobile player news (e.g. Winter Wonders Week 3 leaks & predictions)."""

    def __init__(
        self,
        extra_rss_feeds: list[str] | None = None,
        *,
        enrich_limit: int = 4,
        prefer_russian: bool = True,
        translate_to_russian: bool = True,
        upcoming_players_only: bool = True,
    ) -> None:
        self.extra_rss_feeds = extra_rss_feeds or []
        self.enrich_limit = enrich_limit
        self.prefer_russian = prefer_russian
        self.translate_to_russian = translate_to_russian
        self.upcoming_players_only = upcoming_players_only

    def _lang_headers(self) -> dict[str, str]:
        if self.prefer_russian:
            return {"Accept-Language": RU_ACCEPT_LANGUAGE}
        return {}

    async def fetch_all(self) -> list[NewsItem]:
        async with build_async_client() as client:
            tasks = [
                self._fetch_mrbeliever_upcoming_players(client),
                self._fetch_ea_official(client),
            ]
            for feed_url in self.extra_rss_feeds:
                host = urlparse(feed_url).netloc or "Custom Feed"
                tasks.append(
                    self._fetch_rss(
                        client,
                        feed_url,
                        source_name=host,
                        require_fc_mobile_keyword=False,
                    )
                )

            batches = await asyncio.gather(*tasks, return_exceptions=True)

            merged: list[NewsItem] = []
            seen_ids: set[str] = set()
            seen_titles: set[str] = set()

            for batch in batches:
                if isinstance(batch, Exception):
                    logger.warning("News source failed: %s", batch)
                    continue
                for item in batch:
                    if self.upcoming_players_only:
                        cat = (
                            item.category
                            if item.category in {"Upcoming Players", "Season Changes"}
                            else relevant_news_category(item.title, item.summary)
                        )
                        if not cat:
                            continue
                        if cat != item.category:
                            item = NewsItem(
                                item_id=item.item_id,
                                title=item.title,
                                url=item.url,
                                category=cat,
                                source=item.source,
                                summary=item.summary,
                                published_at=item.published_at,
                                image_url=item.image_url,
                                body=item.body,
                                extra_images=item.extra_images,
                            )
                    norm_title = re.sub(r"\W+", "", item.title.lower())
                    if item.item_id in seen_ids or norm_title in seen_titles:
                        continue
                    seen_ids.add(item.item_id)
                    seen_titles.add(norm_title)
                    merged.append(item)

            # Newest published updates first (keeps upcoming week drops & latest season changes at top)
            merged.sort(key=lambda it: (it.published_at or "", 1 if it.image_url else 0), reverse=True)

            # Enrich top articles PLUS the newest Season Changes article so both categories are ready
            enrich_indices: list[int] = list(range(min(self.enrich_limit, len(merged))))
            for idx, it in enumerate(merged):
                if it.category == "Season Changes" and idx not in enrich_indices:
                    enrich_indices.append(idx)
                    break
            enrich_set = set(enrich_indices)
            sem = asyncio.Semaphore(4)

            async def _enrich_one(item: NewsItem) -> NewsItem:
                needs_translation = self.prefer_russian and self.translate_to_russian and (
                    not has_cyrillic(item.title)
                    or (item.summary and not has_cyrillic(item.summary))
                    or (item.body and not has_cyrillic(item.body))
                )
                if item.image_url and item.body and not needs_translation:
                    return item
                async with sem:
                    return await self._enrich_article(client, item)

            enriched_results = await asyncio.gather(*(_enrich_one(merged[i]) for i in enrich_indices))
            enriched_by_idx = dict(zip(enrich_indices, enriched_results))
            final_items = [enriched_by_idx.get(i, it) for i, it in enumerate(merged)]
            if self.upcoming_players_only:
                # Only keep picture news (must have an image)
                final_items = [it for it in final_items if it.image_url]
            return final_items

    async def _enrich_article(self, client, item: NewsItem) -> NewsItem:
        title = item.title
        image_url = item.image_url
        summary = item.summary
        published_at = item.published_at
        body = item.body
        extra_images = item.extra_images

        # Skip redundant HTTP fetch if WP API already supplied image and concise bullets
        if not (image_url and body):
            try:
                resp = await client.get(item.url, headers=self._lang_headers())
                resp.raise_for_status()
                details = parse_article_html(
                    resp.text,
                    base_url=str(resp.url),
                    upcoming_players_only=self.upcoming_players_only,
                )
                image_url = image_url or str(details["image_url"] or "")
                if not body:
                    body = str(details["body"] or "")
                if not self.upcoming_players_only or not body:
                    summary = summary or str(details["summary"] or "")
                published_at = published_at or str(details["published_at"] or "")
                extra_images = tuple(details["extra_images"]) if details["extra_images"] else extra_images
            except Exception as exc:
                logger.debug("Could not enrich article %s: %s", item.url, exc)

        if self.upcoming_players_only and body:
            # Avoid duplicating a prose summary above the concise bullet list
            summary = ""

        if item.category in {"Upcoming Players", "Season Changes"}:
            category = item.category
        elif self.upcoming_players_only:
            category = relevant_news_category(title, summary) or "Upcoming Players"
        else:
            category = classify_news(title, summary, official=(item.source == "EA Official"))

        if self.prefer_russian and self.translate_to_russian:
            if title and not has_cyrillic(title):
                title = await translate_text_to_russian(client, title)
            if summary and not has_cyrillic(summary):
                summary = await translate_text_to_russian(client, summary)
            if body and not has_cyrillic(body):
                body = await _translate_body_preserving_player_rows(client, body)

        return NewsItem(
            item_id=item.item_id,
            title=title,
            url=item.url,
            category=category,
            source=item.source,
            summary=summary,
            published_at=published_at,
            image_url=image_url,
            body=body,
            extra_images=extra_images,
        )

    async def _fetch_mrbeliever_upcoming_players(self, client) -> list[NewsItem]:
        # 1. Primary: MrBelieverHub WordPress REST API (fc-mobile-news category)
        try:
            resp = await client.get(MRBELIEVER_WP_NEWS_URL)
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, list):
                items = parse_mrbeliever_wp_posts(
                    payload,
                    upcoming_only=self.upcoming_players_only,
                )
                if items:
                    logger.info(
                        "Fetched %d upcoming-player news items from MrBelieverHub WP API",
                        len(items),
                    )
                    return items
        except Exception as exc:
            logger.warning("Failed to fetch MrBelieverHub WP news API: %s", exc)

        # 2. Fallback: MrBelieverHub HTML news listing
        try:
            resp = await client.get(MRBELIEVER_NEWS_PAGE_URL)
            resp.raise_for_status()
            items = parse_mrbeliever_news_html(
                resp.text,
                base_url=str(resp.url),
                upcoming_only=self.upcoming_players_only,
            )
            if items:
                logger.info(
                    "Fetched %d upcoming-player news items from MrBelieverHub HTML fallback",
                    len(items),
                )
                return items
        except Exception as exc:
            logger.warning("Failed to fetch MrBelieverHub HTML news page: %s", exc)
        return []

    async def _fetch_ea_official(self, client) -> list[NewsItem]:
        urls = [EA_NEWS_URL_RU, EA_NEWS_URL] if self.prefer_russian else [EA_NEWS_URL]
        headers = self._lang_headers()
        for idx, target_url in enumerate(urls):
            try:
                req_headers = headers if (idx == 0 and self.prefer_russian) else {}
                resp = await client.get(target_url, headers=req_headers)
                resp.raise_for_status()
                items = parse_ea_news_html(resp.text, base_url=str(resp.url))
                if items:
                    logger.info("Fetched %d items from EA Official news page (%s)", len(items), target_url)
                    return items
            except Exception as exc:
                logger.warning("Failed to fetch EA Official news page (%s): %s", target_url, exc)
        return []

    async def _fetch_rss(
        self,
        client,
        url: str,
        *,
        source_name: str,
        require_fc_mobile_keyword: bool,
    ) -> list[NewsItem]:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            items = parse_rss_feed(
                resp.text,
                source_name=source_name,
                require_fc_mobile_keyword=require_fc_mobile_keyword,
            )
            logger.info("Fetched %d items from RSS %s", len(items), source_name)
            return items
        except Exception as exc:
            logger.warning("Failed to fetch RSS %s: %s", url, exc)
            return []
