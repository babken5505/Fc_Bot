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
GOOGLE_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
RU_ACCEPT_LANGUAGE = "ru-RU,ru;q=0.9,en-US;q=0.7,en;q=0.5"
GOOGLE_NEWS_RSS_URL = (
    "https://news.google.com/rss/search?"
    "q=%22FC+Mobile%22+(update+OR+%22patch+notes%22+OR+%22pitch+notes%22+OR+event+OR+%22redeem%22)"
    "&hl=en-US&gl=US&ceid=US:en"
)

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


def classify_news(title: str, summary: str = "", *, official: bool = False) -> str:
    haystack = f"{title} {summary}".lower()
    if any(kw in haystack for kw in _PATCH_KEYWORDS):
        return "Patch Notes"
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


def parse_article_html(html_text: str, base_url: str = "https://www.ea.com") -> dict[str, object]:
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

    # Remove non-content regions before extracting readable text
    root = soup.find("main") or soup.find("article") or soup.body
    body_blocks: list[str] = []
    extra_images: list[str] = []

    if root is not None:
        # Work on a detached copy so we don't mutate caller state
        root_copy = BeautifulSoup(str(root), "html.parser")
        for noisy in root_copy.find_all(["nav", "footer", "aside", "script", "style", "noscript", "form", "button"]):
            noisy.decompose()

        seen_imgs: set[str] = set()
        if image_url:
            seen_imgs.add(image_url)

        for img in root_copy.find_all("img"):
            raw_src = img.get("src") or img.get("data-src") or ""
            cand = normalize_image_url(str(raw_src), base_url)
            if not _is_usable_article_image(cand) or cand in seen_imgs:
                continue
            seen_imgs.add(cand)
            if not image_url:
                image_url = cand
            else:
                extra_images.append(cand)
            if len(extra_images) >= 5:
                break

        page_title = _meta("og:title")
        norm_title = re.sub(r"\W+", "", page_title.lower()) if page_title else ""
        seen_blocks: set[str] = set()

        for el in root_copy.find_all(["h2", "h3", "p", "li"]):
            # Skip elements inside nested lists already captured or navigation links
            if el.name == "p" and el.find_parent("li") is not None:
                continue
            text = _strip_html(el.get_text(" ", strip=True))
            if len(text) < 4:
                continue
            lower = text.lower()
            if any(phrase in lower for phrase in _BOILERPLATE_PHRASES):
                continue
            norm = re.sub(r"\W+", "", lower)
            if not norm or norm == norm_title or norm in seen_blocks:
                continue
            if el.name in {"h2", "h3"}:
                if len(text) > 120:
                    continue
                seen_blocks.add(norm)
                body_blocks.append(f"## {text}")
            elif el.name == "li":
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

    if not summary and body_blocks:
        for block in body_blocks:
            if not block.startswith("## "):
                summary = block.lstrip("• ").strip()[:280]
                break

    return {
        "image_url": image_url,
        "summary": summary,
        "published_at": published_at,
        "body": body_text,
        "extra_images": tuple(extra_images),
    }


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


class NewsFetcher:
    """Fetches FC Mobile picture news, patch notes, and live events with full in-app readable content."""

    def __init__(
        self,
        extra_rss_feeds: list[str] | None = None,
        *,
        enrich_limit: int = 4,
        prefer_russian: bool = True,
        translate_to_russian: bool = True,
    ) -> None:
        self.extra_rss_feeds = extra_rss_feeds or []
        self.enrich_limit = enrich_limit
        self.prefer_russian = prefer_russian
        self.translate_to_russian = translate_to_russian

    def _lang_headers(self) -> dict[str, str]:
        if self.prefer_russian:
            return {"Accept-Language": RU_ACCEPT_LANGUAGE}
        return {}

    async def fetch_all(self) -> list[NewsItem]:
        async with build_async_client() as client:
            tasks = [self._fetch_ea_official(client)]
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
                    norm_title = re.sub(r"\W+", "", item.title.lower())
                    if item.item_id in seen_ids or norm_title in seen_titles:
                        continue
                    seen_ids.add(item.item_id)
                    seen_titles.add(norm_title)
                    merged.append(item)

            # Enrich (and localize to Russian if preferred) top articles
            to_enrich = merged[: self.enrich_limit]
            rest = merged[self.enrich_limit :]
            sem = asyncio.Semaphore(4)

            async def _enrich_one(item: NewsItem) -> NewsItem:
                needs_translation = self.prefer_russian and self.translate_to_russian and (
                    not has_cyrillic(item.title)
                    or (item.summary and not has_cyrillic(item.summary))
                    or (item.body and not has_cyrillic(item.body))
                )
                if item.image_url and item.body and item.summary and not needs_translation:
                    return item
                async with sem:
                    return await self._enrich_article(client, item)

            enriched = await asyncio.gather(*(_enrich_one(it) for it in to_enrich))
            return [*enriched, *rest]

    async def _enrich_article(self, client, item: NewsItem) -> NewsItem:
        title = item.title
        image_url = item.image_url
        summary = item.summary
        published_at = item.published_at
        body = item.body
        extra_images = item.extra_images

        try:
            resp = await client.get(item.url, headers=self._lang_headers())
            resp.raise_for_status()
            details = parse_article_html(resp.text, base_url=str(resp.url))
            image_url = image_url or str(details["image_url"] or "")
            summary = summary or str(details["summary"] or "")
            published_at = published_at or str(details["published_at"] or "")
            body = str(details["body"] or body or "")
            extra_images = tuple(details["extra_images"]) if details["extra_images"] else extra_images
        except Exception as exc:
            logger.debug("Could not enrich article %s: %s", item.url, exc)

        category = classify_news(title, summary, official=(item.source == "EA Official"))

        if self.prefer_russian and self.translate_to_russian:
            if title and not has_cyrillic(title):
                title = await translate_text_to_russian(client, title)
            if summary and not has_cyrillic(summary):
                summary = await translate_text_to_russian(client, summary)
            if body and not has_cyrillic(body):
                body = await translate_text_to_russian(client, body)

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
