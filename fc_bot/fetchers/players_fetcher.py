from __future__ import annotations

import asyncio
import logging
import re

from bs4 import BeautifulSoup

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.models import PlayerCard

logger = logging.getLogger(__name__)

RENDERZ_HOME_URL = "https://renderz.app/"
RENDERZ_PLAYERS_URL = "https://renderz.app/players"
RENDERZ_PLAYER_URL_TEMPLATE = "https://renderz.app/player/{asset_id}"
RENDERZ_OG_IMAGE_TEMPLATE = "https://renderz.app/og/players/{asset_id}.jpg"

_WORKRATE_MAP = {0: "Med", 1: "Low", 2: "High"}
_FOOT_MAP = {1: "Right", 2: "Left"}

_PROGRAM_LABELS = {
    "PROGRAM_WW27": "Winter Wonders",
    "PROGRAM_TOTW27": "Team of the Week",
    "PROGRAM_TOTW26": "Team of the Week",
    "PROGRAM_TOTY27": "Team of the Year",
    "PROGRAM_TOTY26": "Team of the Year",
    "PROGRAM_ICONS": "Icons",
    "PROGRAM_HEROS8": "Heroes",
    "PROGRAM_HEROES": "Heroes",
    "PROGRAM_UEFA27": "UCL 27",
    "PROGRAM_UECL27": "UECL 27",
    "PROGRAM_SS27": "Shapeshifters",
    "PROGRAM_RIVALS27": "Rivals",
    "PROGRAM_TOTS27": "Team of the Season",
}


def renderz_og_image_url(asset_id: int) -> str:
    return RENDERZ_OG_IMAGE_TEMPLATE.format(asset_id=asset_id)


def _iter_js_objects_in_array(text: str, marker: str) -> list[str]:
    """Extract top-level `{...}` object literals from a JS array starting at `marker` (e.g. `players:[`)."""
    start = text.find(marker)
    if start == -1:
        return []
    pos = start + len(marker)
    n = len(text)
    objects: list[str] = []

    while pos < n:
        ch = text[pos]
        if ch == "]":
            break
        if ch == "{":
            obj_start = pos
            depth = 0
            in_str = False
            quote_char = ""
            escaped = False
            while pos < n:
                c = text[pos]
                if in_str:
                    if escaped:
                        escaped = False
                    elif c == "\\":
                        escaped = True
                    elif c == quote_char:
                        in_str = False
                else:
                    if c in ('"', "'"):
                        in_str = True
                        quote_char = c
                    elif c == "{":
                        depth += 1
                    elif c == "}":
                        depth -= 1
                        if depth == 0:
                            objects.append(text[obj_start : pos + 1])
                            pos += 1
                            break
                pos += 1
            else:
                break
            continue
        pos += 1
    return objects


def _js_str(blob: str, key: str) -> str:
    m = re.search(rf'(?<![A-Za-z0-9_]){re.escape(key)}:"((?:\\.|[^"\\])*)"', blob)
    if not m:
        return ""
    raw = m.group(1)
    # Decode common JS escapes cleanly
    try:
        return bytes(raw, "utf-8").decode("unicode_escape") if "\\u" in raw or '\\"' in raw else raw
    except Exception:
        return raw.replace('\\"', '"').replace("\\\\", "\\")


def _js_int(blob: str, key: str, default: int = 0) -> int:
    m = re.search(rf'(?<![A-Za-z0-9_]){re.escape(key)}:(-?\d+)', blob)
    return int(m.group(1)) if m else default


def _js_float(blob: str, key: str, default: float = 0.0) -> float:
    m = re.search(rf'(?<![A-Za-z0-9_]){re.escape(key)}:(-?\d+(?:\.\d+)?)', blob)
    return float(m.group(1)) if m else default


def _js_bool(blob: str, key: str, default: bool = True) -> bool:
    m = re.search(rf'(?<![A-Za-z0-9_]){re.escape(key)}:(true|false)', blob)
    if not m:
        return default
    return m.group(1) == "true"


def _humanize_program(source: str = "", binding_xml: str = "", card_ui_style: str = "", tags: str = "") -> str:
    # Check bindingXml first for richer event naming (e.g., PlayerCardUI_WinterWonders27_Icon_H)
    if binding_xml:
        cleaned = re.sub(r"^PlayerCardUI_", "", binding_xml)
        cleaned = re.sub(r"_(H|L|M|S|STATIC|LOOP)$", "", cleaned)
        parts = [p for p in cleaned.split("_") if p]
        if parts:
            # Split CamelCase like WinterWonders27 -> Winter Wonders 27
            pretty = " ".join(re.sub(r"([a-z])([A-Z0-9])", r"\1 \2", p) for p in parts)
            pretty = re.sub(r"\s+", " ", pretty).strip()
            if pretty:
                return pretty

    if source in _PROGRAM_LABELS:
        return _PROGRAM_LABELS[source]

    if card_ui_style:
        low = card_ui_style.lower()
        if "totw" in low:
            return "Team of the Week"
        if "toty" in low:
            return "Team of the Year"
        if "tots" in low:
            return "Team of the Season"
        if "winter" in low or "ww27" in low:
            return "Winter Wonders"
        if "ucl" in low or "uefa" in low:
            return "UCL"
        pretty = card_ui_style.replace("_", " ").strip().title()
        if pretty:
            return pretty

    if source:
        clean_src = re.sub(r"^PROGRAM_", "", source).replace("_", " ").strip().title()
        if clean_src:
            return clean_src

    if tags:
        first_tag = tags.split(",")[0].strip()
        if first_tag:
            return first_tag
    return "FC Mobile"


def _humanize_playstyles(blob: str) -> tuple[str, ...]:
    names = re.findall(r'name:"PLAYSTYLE_([A-Z0-9_]+)"', blob)
    seen: set[str] = set()
    result: list[str] = []
    for raw in names:
        clean = raw.replace("_", " ").strip().title()
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return tuple(result[:4])


def _extract_avg_stats(blob: str, position: str) -> tuple[int, int, int, int, int, int]:
    target_key = "avgGkStats" if position.upper() == "GK" else "avgStats"
    m = re.search(rf'{target_key}:\{{([^}}]+)\}}', blob)
    if not m and target_key == "avgGkStats":
        m = re.search(r'avgStats:\{([^}]+)\}', blob)
    if not m:
        return (0, 0, 0, 0, 0, 0)
    block = m.group(1)
    return (
        _js_int(block, "avg1"),
        _js_int(block, "avg2"),
        _js_int(block, "avg3"),
        _js_int(block, "avg4"),
        _js_int(block, "avg5"),
        _js_int(block, "avg6"),
    )


def _extract_detailed_stats(blob: str) -> tuple[tuple[str, int], ...]:
    m = re.search(r'(?<![A-Za-z0-9_])stats:\{([^}]+)\}', blob)
    if not m:
        return ()
    pairs = re.findall(r'([a-z]{2,6}):(\d+)', m.group(1))
    return tuple((k, int(v)) for k, v in pairs)


def _extract_base_price(blob: str) -> int:
    m = re.search(r'priceData:\{.*?"0":\{basePrice:(\d+)', blob)
    return int(m.group(1)) if m else 0


def parse_renderz_players_page(html_text: str, *, section: str = "top", limit: int = 16) -> list[PlayerCard]:
    """Parse full hydrated player cards from https://renderz.app/players."""
    objects = _iter_js_objects_in_array(html_text, "players:[")
    players: list[PlayerCard] = []
    seen_keys: set[tuple[str, int, str]] = set()
    seen_ids: set[int] = set()

    for blob in objects:
        asset_id = _js_int(blob, "assetId")
        ovr = _js_int(blob, "rating")
        card_name = _js_str(blob, "cardName")
        position = _js_str(blob, "position") or _js_str(blob, "cardMetaPosition")
        if not asset_id or not ovr or not card_name or not position:
            continue
        if asset_id in seen_ids:
            continue

        dedup_key = (card_name.lower(), ovr, position.upper())
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        seen_ids.add(asset_id)

        first_name = _js_str(blob, "firstName")
        last_name = _js_str(blob, "lastName")
        full_name = f"{first_name} {last_name}".strip() if (first_name or last_name) else card_name

        source = _js_str(blob, "source")
        binding_xml = _js_str(blob, "bindingXml")
        tags = _js_str(blob, "tags")
        program = _humanize_program(source=source, binding_xml=binding_xml, tags=tags)

        pac, sho, pas, dri, def_stat, phy = _extract_avg_stats(blob, position)
        wr_att = _WORKRATE_MAP.get(_js_int(blob, "workRateAtt", -1), "")
        wr_def = _WORKRATE_MAP.get(_js_int(blob, "workRateDef", -1), "")
        work_rate = f"{wr_att}/{wr_def}" if (wr_att and wr_def) else ""
        pref_foot = _FOOT_MAP.get(_js_int(blob, "foot", 0), "")
        added_raw = _js_str(blob, "added")
        added_at = added_raw[:10] if len(added_raw) >= 10 else ""

        players.append(
            PlayerCard(
                asset_id=asset_id,
                name=full_name,
                card_name=card_name,
                ovr=ovr,
                position=position.upper(),
                program=program,
                section=section,
                image_url=renderz_og_image_url(asset_id),
                pac=pac,
                sho=sho,
                pas=pas,
                dri=dri,
                def_stat=def_stat,
                phy=phy,
                skill_moves=_js_int(blob, "skillMovesLevel"),
                weak_foot=_js_int(blob, "weakFoot"),
                preferred_foot=pref_foot,
                work_rate=work_rate,
                height_cm=_js_int(blob, "height"),
                meta_rating=_js_float(blob, "cardMeta") or _js_float(blob, "bestMeta"),
                base_price=_extract_base_price(blob),
                auctionable=_js_bool(blob, "auctionable", True),
                playstyles=_humanize_playstyles(blob),
                detailed_stats=_extract_detailed_stats(blob),
                added_at=added_at,
            )
        )
        if len(players) >= limit:
            break

    return players


def parse_renderz_home_latest(html_text: str, *, limit: int = 14) -> list[PlayerCard]:
    """Parse the 'Latest FC Mobile Players & Ratings' cards from https://renderz.app/."""
    # Match each home latest player block cleanly around id:<digits>,cardName:"...",rating:...,position:"..."
    pattern = re.compile(
        r'id:(\d+),cardName:"((?:\\.|[^"\\])*)",rating:(\d+),position:"([A-Z]{2,3})"'
    )
    players: list[PlayerCard] = []
    seen_ids: set[int] = set()

    for match in pattern.finditer(html_text):
        asset_id = int(match.group(1))
        if asset_id < 100000 or asset_id in seen_ids:
            continue
        card_name = match.group(2)
        try:
            if "\\u" in card_name:
                card_name = bytes(card_name, "utf-8").decode("unicode_escape")
        except Exception:
            pass
        ovr = int(match.group(3))
        position = match.group(4).upper()
        seen_ids.add(asset_id)

        # Inspect a bounded slice after the match for metadata (cardUiStyle, auctionable, cardMeta, priceData)
        window = html_text[match.start() : match.start() + 2600]
        next_match = pattern.search(html_text, match.end())
        if next_match and next_match.start() < match.start() + 2600:
            window = html_text[match.start() : next_match.start()]

        card_ui_style = _js_str(window, "cardUiStyle")
        program = _humanize_program(card_ui_style=card_ui_style)
        meta_rating = _js_float(window, "cardMeta") or _js_float(window, "bestMeta")
        base_price = _extract_base_price(window)
        auctionable = _js_bool(window, "auctionable", True)

        players.append(
            PlayerCard(
                asset_id=asset_id,
                name=card_name,
                card_name=card_name,
                ovr=ovr,
                position=position,
                program=program,
                section="latest",
                image_url=renderz_og_image_url(asset_id),
                meta_rating=meta_rating,
                base_price=base_price,
                auctionable=auctionable,
            )
        )
        if len(players) >= limit:
            break

    return players


def parse_renderz_player_detail(html_text: str, base: PlayerCard) -> PlayerCard:
    """Enrich a PlayerCard with full stats, program, weak foot, skill moves, and height from /player/{id}."""
    soup = BeautifulSoup(html_text, "html.parser")

    def _meta(key: str) -> str:
        tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
        return str(tag.get("content", "")).strip() if tag and tag.get("content") else ""

    og_title = _meta("og:title")
    og_desc = _meta("og:description") or _meta("description")
    og_img = _meta("og:image") or base.image_url or renderz_og_image_url(base.asset_id)

    name = base.name
    program = base.program
    # Example og:title: "Cody Gakpo 119 OVR LM - Team of the Week | FC Mobile"
    if og_title:
        title_m = re.match(r"^(.+?)\s+\d+\s+OVR\s+[A-Z]{2,3}\s*-\s*([^|]+)", og_title)
        if title_m:
            name = title_m.group(1).strip() or name
            program = title_m.group(2).strip() or program

    # Locate the player's hydration slice if present
    id_marker = f"id:{base.asset_id},"
    start = html_text.find(id_marker)
    detail_blob = html_text[start : start + 8000] if start != -1 else html_text

    first_name = _js_str(detail_blob, "firstName")
    last_name = _js_str(detail_blob, "lastName")
    if first_name or last_name:
        full = f"{first_name} {last_name}".strip()
        if len(full) >= len(name):
            name = full

    pac, sho, pas, dri, def_stat, phy = _extract_avg_stats(detail_blob, base.position)
    # Fallback parse from og:description: "PAC 148, SHO 135, PAS 138, DRI 145, DEF 95, PHY 119"
    if not any((pac, sho, pas, dri, def_stat, phy)) and og_desc:
        stat_nums = re.findall(r"(?:PAC|SHO|PAS|DRI|DEF|PHY|DIV|POS|HAN|REF|KIC)\s+(\d+)", og_desc)
        if len(stat_nums) >= 6:
            pac, sho, pas, dri, def_stat, phy = (int(x) for x in stat_nums[:6])

    skill_moves = base.skill_moves
    weak_foot = base.weak_foot
    if og_desc:
        sm_m = re.search(r"(\d)-star\s+skill\s+moves", og_desc, re.IGNORECASE)
        wf_m = re.search(r"(\d)-star\s+weak\s+foot", og_desc, re.IGNORECASE)
        if sm_m:
            skill_moves = int(sm_m.group(1))
        if wf_m:
            weak_foot = int(wf_m.group(1))
    if not weak_foot:
        wf_raw = _js_str(detail_blob, "weakFootRating")
        wf_num = re.search(r"\((\d)\)", wf_raw)
        if wf_num:
            weak_foot = int(wf_num.group(1))
        else:
            weak_foot = _js_int(detail_blob, "weakFoot", weak_foot)
    if not skill_moves:
        skill_moves = _js_int(detail_blob, "skillMovesLevel", skill_moves)

    pref_foot = base.preferred_foot
    foot_str = _js_str(detail_blob, "foot")
    if "right" in foot_str.lower():
        pref_foot = "Right"
    elif "left" in foot_str.lower():
        pref_foot = "Left"
    elif not pref_foot:
        pref_foot = _FOOT_MAP.get(_js_int(detail_blob, "foot", 0), "")

    work_rate = _js_str(detail_blob, "workRates") or base.work_rate
    if work_rate:
        work_rate = work_rate.replace("Medium", "Med")

    height_cm = base.height_cm
    height_str = _js_str(detail_blob, "height")
    cm_match = re.search(r"(\d{3})\s*cm", height_str)
    if cm_match:
        height_cm = int(cm_match.group(1))
    elif not height_cm:
        height_cm = _js_int(detail_blob, "height", height_cm)

    detailed_stats = _extract_detailed_stats(detail_blob) or base.detailed_stats
    playstyles = _humanize_playstyles(detail_blob) or base.playstyles
    added_raw = _js_str(detail_blob, "added")
    added_at = added_raw[:10] if len(added_raw) >= 10 else base.added_at

    return PlayerCard(
        asset_id=base.asset_id,
        name=name,
        card_name=base.card_name,
        ovr=base.ovr,
        position=base.position,
        program=program,
        section=base.section,
        image_url=og_img,
        pac=pac or base.pac,
        sho=sho or base.sho,
        pas=pas or base.pas,
        dri=dri or base.dri,
        def_stat=def_stat or base.def_stat,
        phy=phy or base.phy,
        skill_moves=skill_moves,
        weak_foot=weak_foot,
        preferred_foot=pref_foot,
        work_rate=work_rate,
        height_cm=height_cm,
        meta_rating=base.meta_rating,
        base_price=base.base_price,
        auctionable=base.auctionable,
        playstyles=playstyles,
        detailed_stats=detailed_stats,
        added_at=added_at,
    )


class PlayersFetcher:
    """Fetches newly released and top promo FC Mobile player cards from RenderZ."""

    def __init__(self, *, latest_limit: int = 12, top_limit: int = 12) -> None:
        self.latest_limit = latest_limit
        self.top_limit = top_limit

    async def fetch_all(self) -> list[PlayerCard]:
        async with build_async_client(timeout_seconds=20.0) as client:
            latest_raw, top_players = await asyncio.gather(
                self._fetch_home_latest(client),
                self._fetch_top_players(client),
            )

            sem = asyncio.Semaphore(5)

            async def _enrich(player: PlayerCard) -> PlayerCard:
                if player.pac and player.detailed_stats:
                    return player
                async with sem:
                    return await self._enrich_player(client, player)

            enriched_latest = await asyncio.gather(*(_enrich(p) for p in latest_raw))
            return [*enriched_latest, *top_players]

    async def _fetch_home_latest(self, client) -> list[PlayerCard]:
        try:
            resp = await client.get(RENDERZ_HOME_URL)
            resp.raise_for_status()
            players = parse_renderz_home_latest(resp.text, limit=self.latest_limit)
            logger.info("Fetched %d latest players from RenderZ home", len(players))
            return players
        except Exception as exc:
            logger.warning("Failed to fetch RenderZ latest players: %s", exc)
            return []

    async def _fetch_top_players(self, client) -> list[PlayerCard]:
        try:
            resp = await client.get(RENDERZ_PLAYERS_URL)
            resp.raise_for_status()
            players = parse_renderz_players_page(resp.text, section="top", limit=self.top_limit)
            logger.info("Fetched %d top promo players from RenderZ database", len(players))
            return players
        except Exception as exc:
            logger.warning("Failed to fetch RenderZ players database: %s", exc)
            return []

    async def _enrich_player(self, client, player: PlayerCard) -> PlayerCard:
        url = RENDERZ_PLAYER_URL_TEMPLATE.format(asset_id=player.asset_id)
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            return parse_renderz_player_detail(resp.text, player)
        except Exception as exc:
            logger.debug("Could not enrich RenderZ player %s: %s", player.asset_id, exc)
            return player
