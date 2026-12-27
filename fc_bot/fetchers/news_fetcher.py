from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from urllib.parse import urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.models import NewsItem

logger = logging.getLogger(__name__)

EA_NEWS_URL = "https://www.ea.com/games/ea-sports-fc/fc-mobile/news"
GOOGLE_NEWS_RSS_URL = (
    "https://news.google.com/rss/search?"
    "q=%22FC+Mobile%22+(update+OR+%22patch+notes%22+OR+%22pitch+notes%22+OR+event+OR+%22redeem%22)"
    "&hl=en-US&gl=US&ceid=US:en"
)

_PATCH_KEYWORDS = ("patch note", "pitch note", "gameplay update", "title update", "tuning", "maintenance", "changelog", "hotfix", "update ")
_EVENT_KEYWORDS = ("event", "toty", "tots", "winter", "carnival", "champions league", "ucl", "euro", "ballon", "star pass", "campaign", "promo", "icon", "heroes", "fest")
_FC_MOBILE_KEYWORDS = ("fc mobile", "eafc mobile", "easfcmobile", "fut mobile")


def make_item_id(url: str, title: str = "") -> str:
    parsed = urlparse(url.strip())
    canonical = f"{parsed.netloc.lower()}{parsed.path.rstrip('/')}" if parsed.netloc else title.strip().lower()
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
    text = BeautifulSoup(raw, "html.parser").get_text(" ", strip=True)
    return re.sub(r"\s+", " ", text).strip()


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
            published = str(obj.get("datePublished") or obj.get("publishedAt") or obj.get("date") or "")[:10]
            results.append(
                NewsItem(
                    item_id=make_item_id(full_url, clean_title),
                    title=clean_title,
                    url=full_url,
                    category=classify_news(clean_title, summary, official=True),
                    source="EA Official",
                    summary=summary,
                    published_at=published,
                )
            )

    for value in obj.values():
        if isinstance(value, (dict, list)):
            _extract_from_json_blob(value, base_url, results, seen_urls)


def parse_ea_news_html(html_text: str, base_url: str = "https://www.ea.com") -> list[NewsItem]:
    """Parse articles from the official EA Sports FC Mobile news page."""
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
        published = _strip_html(tile.get("eyebrow-secondary-text") or tile.get("date") or "")
        results.append(
            NewsItem(
                item_id=make_item_id(full_url, title),
                title=title,
                url=full_url,
                category=classify_news(title, summary, official=True),
                source="EA Official",
                summary=summary,
                published_at=published,
            )
        )

    # 3. Fallback: scan <a> links pointing to /fc-mobile/news/<article-slug>.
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
            # Try parent container heading
            parent = anchor.find_parent(["article", "div", "li"])
            if parent:
                p_heading = parent.find(["h1", "h2", "h3", "h4"])
                if p_heading:
                    title = _strip_html(p_heading.get_text(" ", strip=True))
        if len(title) < 6 or title.lower() in {"read more", "learn more", "view all"}:
            continue

        seen_urls.add(full_url)
        summary = ""
        parent = anchor.find_parent(["article", "div", "li"])
        if parent:
            para = parent.find("p")
            if para:
                p_text = _strip_html(para.get_text(" ", strip=True))
                if p_text and p_text != title:
                    summary = p_text

        results.append(
            NewsItem(
                item_id=make_item_id(full_url, title),
                title=title,
                url=full_url,
                category=classify_news(title, summary, official=True),
                source="EA Official",
                summary=summary,
            )
        )

    return results[:15]


def parse_rss_feed(
    xml_text: str,
    *,
    source_name: str,
    official: bool = False,
    require_fc_mobile_keyword: bool = False,
    limit: int = 12,
) -> list[NewsItem]:
    """Parse an RSS or Atom feed into NewsItem entries."""
    feed = feedparser.parse(xml_text)
    items: list[NewsItem] = []
    seen_ids: set[str] = set()

    for entry in feed.entries:
        title = _strip_html(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue
        summary = _strip_html(entry.get("summary") or entry.get("description") or "")
        if require_fc_mobile_keyword:
            combined = f"{title} {summary}".lower()
            if not any(kw in combined for kw in _FC_MOBILE_KEYWORDS):
                continue

        # Clean up Google News trailing " - Publisher" for display if desired
        entry_source = source_name
        if hasattr(entry, "source") and isinstance(entry.source, dict) and entry.source.get("title"):
            entry_source = str(entry.source["title"])

        published = ""
        if entry.get("published_parsed"):
            pp = entry.published_parsed
            published = f"{pp.tm_year:04d}-{pp.tm_mon:02d}-{pp.tm_mday:02d}"
        elif entry.get("published"):
            published = str(entry.published)[:16]

        item_id = make_item_id(link, title)
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        is_official = official or "ea.com" in link.lower() or "electronic arts" in entry_source.lower()
        items.append(
            NewsItem(
                item_id=item_id,
                title=title,
                url=link,
                category=classify_news(title, summary, official=is_official),
                source=entry_source,
                summary=summary[:280] if summary != title else "",
                published_at=published,
            )
        )
        if len(items) >= limit:
            break

    return items


class NewsFetcher:
    """Fetches FC Mobile official news, patch notes, and live events from multiple sources."""

    def __init__(self, extra_rss_feeds: list[str] | None = None) -> None:
        self.extra_rss_feeds = extra_rss_feeds or []

    async def fetch_all(self) -> list[NewsItem]:
        async with build_async_client() as client:
            tasks = [
                self._fetch_ea_official(client),
                self._fetch_rss(
                    client,
                    GOOGLE_NEWS_RSS_URL,
                    source_name="FC Mobile News",
                    require_fc_mobile_keyword=True,
                ),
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
                norm_title = re.sub(r"\W+", "", item.title.lower())
                if item.item_id in seen_ids or norm_title in seen_titles:
                    continue
                seen_ids.add(item.item_id)
                seen_titles.add(norm_title)
                merged.append(item)

        return merged

    async def _fetch_ea_official(self, client) -> list[NewsItem]:
        try:
            resp = await client.get(EA_NEWS_URL)
            resp.raise_for_status()
            items = parse_ea_news_html(resp.text)
            logger.info("Fetched %d items from EA Official news page", len(items))
            return items
        except Exception as exc:
            logger.warning("Failed to fetch EA Official news page: %s", exc)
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
