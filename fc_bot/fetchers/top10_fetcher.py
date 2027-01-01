from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Iterable

from bs4 import BeautifulSoup

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.models import TopPlayerEntry

logger = logging.getLogger(__name__)

FCMF_BASE_URL = "https://fcmobileforum.com"
FCMF_TOP_URL_TEMPLATE = "https://fcmobileforum.com/top-20/{position}"
FCMF_PLAYER_OG_TEMPLATE = "https://fcmobileforum.com/api/og/player/{card_id}"

TOP10_POSITIONS: tuple[str, ...] = (
    "ST",
    "LW",
    "RW",
    "CAM",
    "CM",
    "CDM",
    "LM",
    "RM",
    "LB",
    "CB",
    "RB",
    "GK",
)

POSITION_LABELS: dict[str, str] = {
    "ST": "Strikers",
    "LW": "Left Wingers",
    "RW": "Right Wingers",
    "CAM": "Attacking Midfielders",
    "CM": "Central Midfielders",
    "CDM": "Defensive Midfielders",
    "LM": "Left Midfielders",
    "RM": "Right Midfielders",
    "LB": "Left Backs",
    "CB": "Center Backs",
    "RB": "Right Backs",
    "GK": "Goalkeepers",
}

_PROGRAM_PREFIX_LABELS: dict[str, str] = {
    "UTOTS26": "UTOTS 26",
    "UTOTS27": "UTOTS 27",
    "TOTS26": "TOTS 26",
    "TOTS27": "TOTS 27",
    "TOTY26": "TOTY 26",
    "TOTY27": "TOTY 27",
    "BD27": "Ballon d'Or 27",
    "BDR27": "Ballon d'Or 27",
    "WW27": "Winter Wonders 27",
    "RV27": "Rivals 27",
    "ANN27": "Anniversary 27",
    "NUMERO26": "Numero 26",
    "NUMERO27": "Numero 27",
    "STELLAR26": "Stellar 26",
    "STELLAR27": "Stellar 27",
    "SS26": "Shapeshifters 26",
    "SS27": "Shapeshifters 27",
    "SST27": "Street Stars 27",
    "ST27": "Scream Team 27",
    "CHA26": "Champions 26",
    "CHA27": "Champions 27",
    "TWG26": "TOTS Winners 26",
    "TWG27": "TOTS Winners 27",
    "BAR27": "Barclays 27",
    "UB26": "Unbreakable 26",
    "UB27": "Unbreakable 27",
    "UEFA26": "UCL 26",
    "UEFA27": "UCL 27",
    "CL26": "UCL 26",
    "CL27": "UCL 27",
    "RH26": "Retro Heroes 26",
    "GC26": "Golden Class 26",
}

_NEXT_F_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)')
_IMAGE_TAG_RE = re.compile(r"/players/\d+_([A-Za-z0-9_]+)_[0-9a-f]{6,}\.[a-z0-9]+$", re.IGNORECASE)


def normalize_top10_position(raw: str) -> str:
    pos = (raw or "").strip().upper()
    if pos in TOP10_POSITIONS:
        return pos
    return "ST"


def fcmf_player_og_image_url(card_id: str) -> str:
    cid = (card_id or "").strip()
    if not cid:
        return ""
    return FCMF_PLAYER_OG_TEMPLATE.format(card_id=cid)


def humanize_fcmf_program_from_image(image_url: str) -> str:
    """Derive a clean FC Mobile event/program label from a fcmobileforum CDN image URL."""
    m = _IMAGE_TAG_RE.search(image_url or "")
    if not m:
        return ""
    raw_tag = m.group(1).upper()
    parts = [p for p in raw_tag.split("_") if p]
    if not parts:
        return ""

    base = parts[0]
    label = _PROGRAM_PREFIX_LABELS.get(base)
    if not label:
        label = re.sub(r"([A-Z]+)(\d+)", r"\1 \2", base).title()

    extras = set(parts[1:])
    if "ICON" in extras and "icon" not in label.lower():
        label = f"{label} Icon"
    elif "HERO" in extras or "HEROES" in extras:
        if "hero" not in label.lower():
            label = f"{label} Hero"
    elif "BEST11" in extras:
        label = f"{label} Best XI"
    elif "WINNER" in extras and "winner" not in label.lower():
        label = f"{label} Winner"
    return label


def _extract_json_array_at(text: str, start_idx: int) -> list[dict] | None:
    """Extract a bracket-balanced JSON array starting at `start_idx`."""
    if start_idx < 0 or start_idx >= len(text) or text[start_idx] != "[":
        return None
    depth = 0
    in_str = False
    escaped = False
    for idx in range(start_idx, len(text)):
        ch = text[idx]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(text[start_idx : idx + 1])
                        return parsed if isinstance(parsed, list) else None
                    except json.JSONDecodeError:
                        return None
    return None


def _parse_int(value: object, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    cleaned = re.sub(r"[^\d-]", "", str(value))
    if not cleaned:
        return default
    try:
        return int(cleaned)
    except ValueError:
        return default


def _extract_initial_players_from_rsc(html_text: str) -> list[dict]:
    """Concatenate Next.js App Router self.__next_f.push chunks and extract `initialPlayers`."""
    chunks = _NEXT_F_PUSH_RE.findall(html_text)
    if not chunks:
        return []
    decoded_parts: list[str] = []
    for raw_chunk in chunks:
        try:
            decoded_parts.append(json.loads(f'"{raw_chunk}"'))
        except json.JSONDecodeError:
            decoded_parts.append(raw_chunk)
    stream = "".join(decoded_parts)

    marker = '"initialPlayers":['
    idx = stream.find(marker)
    if idx == -1:
        return []
    arr = _extract_json_array_at(stream, idx + len('"initialPlayers":'))
    if not arr:
        return []
    return [item for item in arr if isinstance(item, dict)]


def _fallback_parse_rendered_html(html_text: str, position: str, *, limit: int = 10) -> list[TopPlayerEntry]:
    """Fallback HTML parser if the Next.js RSC payload structure ever changes."""
    soup = BeautifulSoup(html_text, "html.parser")
    entries: list[TopPlayerEntry] = []
    seen_ranks: set[int] = set()

    updated_m = re.search(r"Last Updated\s*:\s*([A-Za-z0-9 ,]+)", soup.get_text(" ", strip=True), re.IGNORECASE)
    updated_date = updated_m.group(1).strip() if updated_m else ""

    for img in soup.find_all("img", src=True):
        src = str(img.get("src") or "").strip()
        if "cdn.fcmobileforum.com/players/" not in src:
            continue
        name = str(img.get("alt") or "").strip()
        if not name:
            continue
        rank = len(entries) + 1
        if rank in seen_ranks:
            continue
        seen_ranks.add(rank)
        entries.append(
            TopPlayerEntry(
                position=position,
                rank=rank,
                name=name,
                program=humanize_fcmf_program_from_image(src),
                image_url=src,
                render_url=src,
                updated_date=updated_date,
                source="FC Mobile Forum",
            )
        )
        if len(entries) >= limit:
            break
    return entries


def parse_fcmobileforum_top10_html(
    html_text: str,
    position: str,
    *,
    limit: int = 10,
) -> list[TopPlayerEntry]:
    """Parse Top 10 ranked players for a position from https://fcmobileforum.com/top-20/{pos}."""
    norm_pos = normalize_top10_position(position)
    raw_items = _extract_initial_players_from_rsc(html_text)
    if not raw_items:
        return _fallback_parse_rendered_html(html_text, norm_pos, limit=limit)

    entries: list[TopPlayerEntry] = []
    seen_ranks: set[int] = set()
    for idx, item in enumerate(raw_items, start=1):
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        rank = _parse_int(item.get("rank"), default=idx)
        if rank <= 0 or rank in seen_ranks:
            continue
        seen_ranks.add(rank)

        card_id = str(item.get("cardId") or "").strip()
        render_url = str(item.get("image") or "").strip()
        image_url = fcmf_player_og_image_url(card_id) or render_url
        pos_val = str(item.get("position") or norm_pos).strip().upper() or norm_pos

        entries.append(
            TopPlayerEntry(
                position=norm_pos,
                rank=rank,
                name=name,
                card_id=card_id,
                program=humanize_fcmf_program_from_image(render_url),
                shard_value=_parse_int(item.get("marketValue"), default=0),
                weak_foot=_parse_int(item.get("weakFoot"), default=0),
                skill_moves=_parse_int(item.get("skillMoves"), default=0),
                preferred_foot=str(item.get("preferredFoot") or "").strip(),
                image_url=image_url,
                render_url=render_url,
                updated_date=str(item.get("updatedDate") or "").strip(),
                source="FC Mobile Forum",
            )
        )

    entries.sort(key=lambda e: e.rank)
    return entries[:limit]


class Top10Fetcher:
    """Fetches position-by-position Top 10 player rankings from FC Mobile Forum."""

    def __init__(self, positions: Iterable[str] | None = None, *, limit: int = 10) -> None:
        self.positions = tuple(
            normalize_top10_position(p) for p in (positions if positions is not None else TOP10_POSITIONS)
        )
        self.limit = max(1, limit)

    async def fetch_position(self, position: str, *, limit: int | None = None) -> list[TopPlayerEntry]:
        norm_pos = normalize_top10_position(position)
        lim = limit if limit is not None else self.limit
        url = FCMF_TOP_URL_TEMPLATE.format(position=norm_pos.lower())
        async with build_async_client(timeout_seconds=18.0) as client:
            return await self._fetch_one(client, norm_pos, url, lim)

    async def fetch_all(
        self,
        positions: Iterable[str] | None = None,
        *,
        limit: int | None = None,
    ) -> list[TopPlayerEntry]:
        target_positions = (
            tuple(normalize_top10_position(p) for p in positions)
            if positions is not None
            else self.positions
        )
        lim = limit if limit is not None else self.limit
        sem = asyncio.Semaphore(4)

        async with build_async_client(timeout_seconds=18.0) as client:
            async def _guarded(pos: str) -> list[TopPlayerEntry]:
                async with sem:
                    url = FCMF_TOP_URL_TEMPLATE.format(position=pos.lower())
                    return await self._fetch_one(client, pos, url, lim)

            batches = await asyncio.gather(*(_guarded(p) for p in target_positions), return_exceptions=True)

        merged: list[TopPlayerEntry] = []
        for batch in batches:
            if isinstance(batch, Exception):
                logger.warning("FC Mobile Forum Top 10 batch failed: %s", batch)
                continue
            merged.extend(batch)
        return merged

    async def _fetch_one(
        self,
        client,
        position: str,
        url: str,
        limit: int,
    ) -> list[TopPlayerEntry]:
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            entries = parse_fcmobileforum_top10_html(resp.text, position, limit=limit)
            logger.info("Fetched %d Top 10 %s players from FC Mobile Forum", len(entries), position)
            return entries
        except Exception as exc:
            logger.warning("Failed to fetch Top 10 %s from %s: %s", position, url, exc)
            return []
