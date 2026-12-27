from __future__ import annotations

import asyncio
import logging
import re

from bs4 import BeautifulSoup, Tag

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.models import RedeemCode

logger = logging.getLogger(__name__)

CODE_SOURCES: list[tuple[str, str]] = [
    ("MrBelieverHub", "https://mrbelieverhub.com/fcmobile-redeem-codes"),
    ("Beebom", "https://beebom.com/fc-mobile-codes/"),
]

_CODE_TOKEN_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{3,23}$")
_INLINE_LINE_RE = re.compile(
    r"^(?:code\s*[:\-]\s*)?([A-Z0-9][A-Z0-9_-]{3,23})\s*(?:[-–—:|]|for\s+)\s*(.+)$",
    re.IGNORECASE,
)

# Words that commonly appear in headers/lists and are NOT redeem codes.
_STOPWORDS = {
    "ACTIVE",
    "EXPIRED",
    "WORKING",
    "CODE",
    "CODES",
    "REWARD",
    "REWARDS",
    "STATUS",
    "DATE",
    "ADDED",
    "UPDATED",
    "NOTES",
    "NOTE",
    "NONE",
    "NULL",
    "FREE",
    "PACK",
    "PACKS",
    "GEMS",
    "COINS",
    "SHARDS",
    "MOBILE",
    "REDEEM",
    "OFFICIAL",
    "WEBSITE",
    "CLICK",
    "HERE",
    "STEP",
    "STEPS",
    "GUIDE",
    "HOWTO",
    "LOGIN",
    "ACCOUNT",
    "INBOX",
    "CLAIM",
    "NEW",
    "EXPIRE",
    "VALID",
    "INVALID",
    "CHECK",
    "LATEST",
    "JANUARY",
    "FEBRUARY",
    "MARCH",
    "APRIL",
    "MAY",
    "JUNE",
    "JULY",
    "AUGUST",
    "SEPTEMBER",
    "OCTOBER",
    "NOVEMBER",
    "DECEMBER",
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY",
    "FCMOBILE",
    "EASPORTS",
}

_ACTIVE_HEADING_KEYWORDS = ("active", "working", "all ", "current", "list of", "latest", "redeem codes")
_STOP_HEADING_KEYWORDS = ("expired", "inactive", "upcoming", "old code", "previous", "how to redeem", "where to find", "faq", "what are")


def is_valid_code_token(token: str) -> bool:
    cleaned = token.strip()
    if not cleaned:
        return False
    # FC Mobile codes are almost always uppercase or mixed-case single tokens without spaces.
    if " " in cleaned:
        return False
    upper = cleaned.upper()
    if upper in _STOPWORDS:
        return False
    if not _CODE_TOKEN_RE.match(upper):
        return False
    # Reject pure years like 2025 / 2026
    if upper.isdigit() and len(upper) <= 5:
        return False
    # Require at least 2 letters so random numeric IDs aren't matched
    if sum(ch.isalpha() for ch in upper) < 2:
        return False
    return True


def _clean_reward(text: str) -> str:
    cleaned = re.sub(r"\(\s*new!?\s*\)", "", text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\bcopy\b\s*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—:|\t\n\r")
    if not cleaned:
        return "In-game Reward"
    return cleaned[:140]


def _extract_from_list_item(li: Tag) -> tuple[str, str] | None:
    full_text = re.sub(r"\s+", " ", li.get_text(" ", strip=True)).strip()
    if not full_text or len(full_text) > 220:
        return None
    if "(expired" in full_text.lower() or "expired)" in full_text.lower():
        return None

    # Prefer bold/strong/code child element as the code token
    emphasis = li.find(["strong", "b", "code"])
    if emphasis:
        candidate = emphasis.get_text("", strip=True).strip(":-–— ")
        if is_valid_code_token(candidate):
            # Remove the candidate from full text to isolate the reward description
            remainder = full_text.replace(emphasis.get_text("", strip=True), "", 1)
            reward = _clean_reward(remainder)
            return candidate.upper(), reward

    # Fallback: match "CODE - Reward" pattern where code is uppercase in the original text
    match = _INLINE_LINE_RE.match(full_text)
    if match:
        raw_code, raw_reward = match.group(1), match.group(2)
        if raw_code == raw_code.upper() and is_valid_code_token(raw_code):
            return raw_code.upper(), _clean_reward(raw_reward)

    return None


def _extract_from_table(table: Tag) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for row in table.find_all("tr"):
        cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)).strip() for c in row.find_all(["td", "th"])]
        if len(cells) < 2:
            continue
        row_joined = " ".join(cells).lower()
        if "expired" in row_joined or "inactive" in row_joined:
            continue
        candidate = cells[0].strip()
        if is_valid_code_token(candidate):
            reward = _clean_reward(cells[1])
            found.append((candidate.upper(), reward))
    return found


def _extract_from_redeem_cards(soup: BeautifulSoup) -> list[tuple[str, str]]:
    """Extract active codes from semantic card elements like <article data-redeem-card='active'>."""
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for card in soup.find_all(attrs={"data-redeem-card": "active"}):
        heading = card.find(["h2", "h3", "h4", "code", "strong"])
        if not heading:
            continue
        candidate = heading.get_text("", strip=True).strip()
        if not is_valid_code_token(candidate):
            continue
        code = candidate.upper()
        if code in seen:
            continue
        seen.add(code)

        # Pick the most informative non-boilerplate paragraph/description inside the card
        reward = "In-game Reward"
        for p in card.find_all("p"):
            txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
            low = txt.lower()
            if not txt or txt.upper() == code:
                continue
            if any(skip in low for skip in ("tap anywhere", "copy", "released ", "newest code")):
                continue
            reward = _clean_reward(txt)
            break
        found.append((code, reward))
    return found


def parse_redeem_codes_html(html_text: str, source_name: str) -> list[RedeemCode]:
    """Extract active FC Mobile redeem codes from a guide page while ignoring expired sections."""
    soup = BeautifulSoup(html_text, "html.parser")

    # 1. Prefer explicit semantic active-code cards when present (e.g. MrBelieverHub).
    card_pairs = _extract_from_redeem_cards(soup)
    if card_pairs:
        return [
            RedeemCode(code=code, reward=reward, source=source_name, status="active")
            for code, reward in card_pairs
        ]

    # 2. Otherwise walk main article body headings + lists/tables.
    container = soup.find("article") or soup.find("main") or soup.body or soup

    in_active_section = False
    found_pairs: list[tuple[str, str]] = []
    seen_codes: set[str] = set()

    for elem in container.find_all(["h1", "h2", "h3", "h4", "ul", "ol", "table"]):
        tag_name = elem.name.lower()
        if tag_name in {"h1", "h2", "h3", "h4"}:
            heading_text = re.sub(r"\s+", " ", elem.get_text(" ", strip=True)).lower()
            if any(stop in heading_text for stop in _STOP_HEADING_KEYWORDS):
                in_active_section = False
            elif any(act in heading_text for act in _ACTIVE_HEADING_KEYWORDS):
                in_active_section = True
            continue

        if not in_active_section:
            continue

        if tag_name in {"ul", "ol"}:
            for li in elem.find_all("li", recursive=False):
                parsed = _extract_from_list_item(li)
                if parsed and parsed[0] not in seen_codes:
                    seen_codes.add(parsed[0])
                    found_pairs.append(parsed)
        elif tag_name == "table":
            for code, reward in _extract_from_table(elem):
                if code not in seen_codes:
                    seen_codes.add(code)
                    found_pairs.append((code, reward))

    return [
        RedeemCode(code=code, reward=reward, source=source_name, status="active")
        for code, reward in found_pairs
    ]


class CodesFetcher:
    """Polls community trackers for active EA Sports FC Mobile redeem codes."""

    def __init__(self, sources: list[tuple[str, str]] | None = None) -> None:
        self.sources = sources if sources is not None else CODE_SOURCES

    async def fetch_all(self) -> list[RedeemCode]:
        async with build_async_client() as client:
            tasks = [self._fetch_source(client, name, url) for name, url in self.sources]
            batches = await asyncio.gather(*tasks, return_exceptions=True)

        merged_by_code: dict[str, RedeemCode] = {}
        for batch in batches:
            if isinstance(batch, Exception):
                logger.warning("Code source failed: %s", batch)
                continue
            for item in batch:
                existing = merged_by_code.get(item.code)
                if existing is None:
                    merged_by_code[item.code] = item
                elif (
                    existing.reward.lower() in {"in-game reward", "reward", "free reward"}
                    and item.reward.lower() not in {"in-game reward", "reward", "free reward"}
                ):
                    merged_by_code[item.code] = item

        return list(merged_by_code.values())

    async def _fetch_source(self, client, name: str, url: str) -> list[RedeemCode]:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            codes = parse_redeem_codes_html(resp.text, name)
            logger.info("Fetched %d active codes from %s", len(codes), name)
            return codes
        except Exception as exc:
            logger.warning("Failed to fetch redeem codes from %s (%s): %s", name, url, exc)
            return []
