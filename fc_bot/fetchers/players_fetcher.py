from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from bs4 import BeautifulSoup

from fc_bot.fetchers.http_client import build_async_client
from fc_bot.models import PlayerCard

logger = logging.getLogger(__name__)

RENDERZ_HOME_URL = "https://renderz.app/"
RENDERZ_PLAYERS_URL = "https://renderz.app/players"
RENDERZ_PLAYERS_DATA_URL = "https://renderz.app/players/__data.json"
RENDERZ_PROGRAMS_DATA_URL = "https://renderz.app/programs/__data.json"
RENDERZ_PLAYER_URL_TEMPLATE = "https://renderz.app/player/{asset_id}"
RENDERZ_OG_IMAGE_TEMPLATE = "https://renderz.app/og/players/{asset_id}.jpg"

_WORKRATE_MAP = {0: "Med", 1: "Low", 2: "High"}
_FOOT_MAP = {1: "Right", 2: "Left"}

_PROGRAM_LABELS = {
    "PROGRAM_WW27": "Winter Wonders 27",
    "PROGRAM_TOTW27": "Team of the Week",
    "PROGRAM_TOTW26": "Team of the Week",
    "PROGRAM_TOTY27": "Team of the Year",
    "PROGRAM_TOTY26": "Team of the Year",
    "PROGRAM_ICONS": "Icons",
    "PROGRAM_HEROS8": "Heroes",
    "PROGRAM_HEROES": "Heroes",
    "PROGRAM_UEFA27": "UCL 27",
    "PROGRAM_UECL27": "UECL 27",
    "PROGRAM_SS27": "Shapeshifters 27",
    "PROGRAM_RIVALS27": "Rivals 27",
    "PROGRAM_RV27": "Rivals 27",
    "PROGRAM_TOTS27": "Team of the Season",
    "PROGRAM_STREETSTARS27": "Street Stars 27",
    "PROGRAM_BDR27": "Ballon d'Or 27",
}

_EVENT_TAG_LABELS = {
    "WW27": "Winter Wonders 27",
    "STELLAR26": "Stellar",
    "SS27": "Shapeshifters 27",
    "RV27": "Rivals 27",
    "STR27": "Street Stars 27",
    "BDR27": "Ballon d'Or 27",
    "ST27": "Scream Team 27",
    "TOTY27": "Team of the Year 27",
    "TOTS27": "Team of the Season 27",
    "ANN27": "Anniversary 27",
    "UEFA27": "UCL 27",
    "BAR27": "Barclays 27",
    "UB26": "Unbreakable 26",
}

_GENERIC_TAGS = {
    "ICONS",
    "ICONS10",
    "HEROS8",
    "HEROS10",
    "HEROES",
    "HOFS",
    "CLUB",
    "NO_AUCTION",
    "ZEROWEIGHTEDPLAYER",
}


def renderz_og_image_url(asset_id: int) -> str:
    return RENDERZ_OG_IMAGE_TEMPLATE.format(asset_id=asset_id)


def decode_sveltekit_data(data_arr: list[Any]) -> Any:
    """Decode SvelteKit __data.json devalue-style indexed pointer arrays."""
    if not isinstance(data_arr, list) or not data_arr:
        return None
    memo: dict[int, Any] = {}

    def _resolve(idx: Any, depth: int = 0) -> Any:
        if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0 or idx >= len(data_arr):
            return idx
        if idx in memo:
            return memo[idx]
        if depth > 25:
            return None
        val = data_arr[idx]
        if isinstance(val, dict):
            res: dict[str, Any] = {}
            memo[idx] = res
            for k, v in val.items():
                res[k] = _resolve(v, depth + 1)
            return res
        if isinstance(val, list):
            res_list: list[Any] = []
            memo[idx] = res_list
            for item in val:
                res_list.append(_resolve(item, depth + 1))
            return res_list
        return val

    return _resolve(0)


def _extract_event_tag(tags: str = "", source: str = "", binding_xml: str = "") -> str:
    """Extract the normalized promo/event tag (e.g. 'WW27', 'STELLAR26', 'SS27')."""
    if tags:
        for raw_part in tags.split(","):
            part = raw_part.strip().upper()
            if not part or part.isdigit():
                continue
            if part in _GENERIC_TAGS:
                continue
            if part.startswith(("PHASE_", "BASEOVR_", "RANK_", "S_", "GC")):
                continue
            if part.endswith(("_BADGE", "_ALL", "_FORBIDDEN")):
                continue
            return part

    if source:
        src = re.sub(r"^PROGRAM_", "", source.strip().upper())
        if src and src not in _GENERIC_TAGS:
            return src

    if binding_xml:
        cleaned = re.sub(r"^PlayerCardUI_", "", binding_xml, flags=re.IGNORECASE)
        first = cleaned.split("_")[0].strip().upper()
        if first and first not in _GENERIC_TAGS:
            return first
    return ""


def humanize_event_name(event_tag: str = "", sample_program: str = "") -> str:
    tag = (event_tag or "").strip().upper()
    if tag in _EVENT_TAG_LABELS:
        return _EVENT_TAG_LABELS[tag]
    if f"PROGRAM_{tag}" in _PROGRAM_LABELS:
        return _PROGRAM_LABELS[f"PROGRAM_{tag}"]
    if sample_program:
        clean = re.sub(r"\b(Icon|Hero|Heroes|Base|Special|High|Low|Med|Static|Loop)\b", "", sample_program, flags=re.I)
        clean = re.sub(r"\s+", " ", clean).strip()
        if clean:
            return clean
    if tag:
        pretty = re.sub(r"([A-Z]+)(\d+)", r"\1 \2", tag).replace("_", " ").title()
        return pretty
    return "Latest Event"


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
    if binding_xml:
        cleaned = re.sub(r"^PlayerCardUI_", "", binding_xml, flags=re.IGNORECASE)
        cleaned = re.sub(r"_(H|L|M|S|STATIC|LOOP)$", "", cleaned, flags=re.IGNORECASE)
        parts = [p for p in cleaned.split("_") if p]
        if parts:
            pretty = " ".join(re.sub(r"([a-z])([A-Z0-9])", r"\1 \2", p) for p in parts)
            pretty = re.sub(r"\s+", " ", pretty).strip()
            if pretty:
                # Normalize all-caps strings like SHAPESHIFTER27 ICON
                if pretty.isupper():
                    pretty = re.sub(r"([A-Z]+)(\d+)", r"\1 \2", pretty).title()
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
            return "Winter Wonders 27"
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
            return _EVENT_TAG_LABELS.get(first_tag.upper(), first_tag)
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


def _humanize_playstyles_list(raw_playstyles: Any) -> tuple[str, ...]:
    if not isinstance(raw_playstyles, list):
        return ()
    seen: set[str] = set()
    result: list[str] = []
    for item in raw_playstyles:
        name = ""
        if isinstance(item, dict):
            name = str(item.get("name") or "")
        elif isinstance(item, str):
            name = item
        m = re.match(r"^PLAYSTYLE_([A-Z0-9_]+)$", name)
        if not m:
            continue
        clean = m.group(1).replace("_", " ").strip().title()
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


def _extract_shard_prices(html_text: str) -> tuple[int, int]:
    """Extract (shard_cost, shard_sell) from RenderZ player detail page Star Signings auction data."""
    m = re.search(r'auction:\{([^}]+)\}', html_text)
    if m:
        block = m.group(1)
        if "SHARD" in block.upper():
            can_purchase = _js_bool(block, "canPurchase", True)
            buy = _js_int(block, "purchasePrice", 0) if can_purchase else 0
            sell = _js_int(block, "sellPrice", 0)
            if buy > 0 or sell > 0:
                return (buy, sell)

    # Fallback: rendered HTML badge next to alt="Star Signings price"
    badge_m = re.search(
        r'alt="Star Signings price"[^>]*>.*?<span[^>]+title="([\d,]+)"',
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    if badge_m:
        try:
            return (int(badge_m.group(1).replace(",", "")), 0)
        except ValueError:
            pass
    return (0, 0)


def _dedupe_prefer_untradeable(players: list[PlayerCard]) -> list[PlayerCard]:
    """Deduplicate by (card_name, ovr, position), preferring the untradeable (shard-eligible) variant."""
    ordered_keys: list[tuple[str, int, str]] = []
    by_key: dict[tuple[str, int, str], PlayerCard] = {}

    for p in players:
        key = (p.card_name.lower(), p.ovr, p.position.upper())
        existing = by_key.get(key)
        if existing is None:
            ordered_keys.append(key)
            by_key[key] = p
        else:
            # Prefer untradeable card (Star Signings shard costs live on untradeable assetIds)
            if existing.auctionable and not p.auctionable:
                merged_price = p.base_price or existing.base_price
                by_key[key] = PlayerCard(
                    asset_id=p.asset_id,
                    name=p.name if len(p.name) >= len(existing.name) else existing.name,
                    card_name=p.card_name,
                    ovr=p.ovr,
                    position=p.position,
                    program=p.program or existing.program,
                    event_tag=p.event_tag or existing.event_tag,
                    section=p.section,
                    image_url=p.image_url or existing.image_url,
                    pac=p.pac or existing.pac,
                    sho=p.sho or existing.sho,
                    pas=p.pas or existing.pas,
                    dri=p.dri or existing.dri,
                    def_stat=p.def_stat or existing.def_stat,
                    phy=p.phy or existing.phy,
                    skill_moves=p.skill_moves or existing.skill_moves,
                    weak_foot=p.weak_foot or existing.weak_foot,
                    preferred_foot=p.preferred_foot or existing.preferred_foot,
                    work_rate=p.work_rate or existing.work_rate,
                    height_cm=p.height_cm or existing.height_cm,
                    meta_rating=p.meta_rating or existing.meta_rating,
                    base_price=merged_price,
                    shard_cost=p.shard_cost or existing.shard_cost,
                    shard_sell=p.shard_sell or existing.shard_sell,
                    auctionable=False,
                    playstyles=p.playstyles or existing.playstyles,
                    detailed_stats=p.detailed_stats or existing.detailed_stats,
                    added_at=p.added_at or existing.added_at,
                )
    return [by_key[k] for k in ordered_keys]


def _dict_to_player_card(raw: dict[str, Any], *, section: str = "top") -> PlayerCard | None:
    try:
        asset_id = int(raw.get("assetId") or raw.get("id") or 0)
        ovr = int(raw.get("rating") or 0)
    except (TypeError, ValueError):
        return None
    card_name = str(raw.get("cardName") or "").strip()
    position = str(raw.get("position") or raw.get("cardMetaPosition") or "").strip().upper()
    if not asset_id or not ovr or not card_name or not position:
        return None

    first_name = str(raw.get("firstName") or "").strip()
    last_name = str(raw.get("lastName") or "").strip()
    full_name = f"{first_name} {last_name}".strip() if (first_name or last_name) else card_name

    source = str(raw.get("source") or "")
    binding_xml = str(raw.get("bindingXml") or "")
    tags = str(raw.get("tags") or "")
    card_ui_style = str(raw.get("cardUiStyle") or "")
    program = _humanize_program(source=source, binding_xml=binding_xml, card_ui_style=card_ui_style, tags=tags)
    event_tag = _extract_event_tag(tags=tags, source=source, binding_xml=binding_xml)

    avg_block = raw.get("avgGkStats") if position == "GK" else raw.get("avgStats")
    if not isinstance(avg_block, dict):
        avg_block = raw.get("avgStats") if isinstance(raw.get("avgStats"), dict) else {}
    pac = int(avg_block.get("avg1") or 0)
    sho = int(avg_block.get("avg2") or 0)
    pas = int(avg_block.get("avg3") or 0)
    dri = int(avg_block.get("avg4") or 0)
    def_stat = int(avg_block.get("avg5") or 0)
    phy = int(avg_block.get("avg6") or 0)

    raw_stats = raw.get("stats")
    detailed_stats: tuple[tuple[str, int], ...] = ()
    if isinstance(raw_stats, dict):
        pairs = []
        for k, v in raw_stats.items():
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool):
                pairs.append((k, int(v)))
        detailed_stats = tuple(pairs)

    wr_att = _WORKRATE_MAP.get(int(raw.get("workRateAtt") if raw.get("workRateAtt") is not None else -1), "")
    wr_def = _WORKRATE_MAP.get(int(raw.get("workRateDef") if raw.get("workRateDef") is not None else -1), "")
    work_rate = f"{wr_att}/{wr_def}" if (wr_att and wr_def) else ""
    foot_val = raw.get("foot")
    pref_foot = _FOOT_MAP.get(int(foot_val), "") if isinstance(foot_val, int) else ""

    price_data = raw.get("priceData")
    base_price = 0
    if isinstance(price_data, dict):
        r0 = price_data.get("0") or price_data.get(0)
        if isinstance(r0, dict):
            base_price = int(r0.get("basePrice") or 0)

    meta_raw = raw.get("cardMeta") or raw.get("bestMeta") or 0.0
    try:
        meta_rating = float(meta_raw)
    except (TypeError, ValueError):
        meta_rating = 0.0

    added_raw = str(raw.get("added") or "")
    added_at = added_raw[:10] if len(added_raw) >= 10 else ""

    return PlayerCard(
        asset_id=asset_id,
        name=full_name,
        card_name=card_name,
        ovr=ovr,
        position=position,
        program=program,
        event_tag=event_tag,
        section=section,
        image_url=renderz_og_image_url(asset_id),
        pac=pac,
        sho=sho,
        pas=pas,
        dri=dri,
        def_stat=def_stat,
        phy=phy,
        skill_moves=int(raw.get("skillMovesLevel") or 0),
        weak_foot=int(raw.get("weakFoot") or 0),
        preferred_foot=pref_foot,
        work_rate=work_rate,
        height_cm=int(raw.get("height") or 0) if isinstance(raw.get("height"), int) else 0,
        meta_rating=meta_rating,
        base_price=base_price,
        auctionable=bool(raw.get("auctionable", True)),
        playstyles=_humanize_playstyles_list(raw.get("playStyles")),
        detailed_stats=detailed_stats,
        added_at=added_at,
    )


def parse_renderz_players_data_json(payload: dict[str, Any], *, section: str = "top") -> tuple[list[PlayerCard], bool]:
    """Parse SvelteKit /players/__data.json response -> (players, has_more)."""
    nodes = payload.get("nodes") or []
    for node in nodes:
        if not isinstance(node, dict) or not node.get("data"):
            continue
        decoded = decode_sveltekit_data(node["data"])
        if isinstance(decoded, dict) and isinstance(decoded.get("players"), list):
            cards: list[PlayerCard] = []
            for raw in decoded["players"]:
                if isinstance(raw, dict):
                    card = _dict_to_player_card(raw, section=section)
                    if card is not None:
                        cards.append(card)
            has_more = bool(decoded.get("hasMore", False))
            return cards, has_more
    return [], False


def parse_renderz_programs_data_json(payload: dict[str, Any]) -> list[tuple[str, int, str]]:
    """Parse /programs/__data.json -> list of (event_tag, player_count, added_on)."""
    nodes = payload.get("nodes") or []
    for node in nodes:
        if not isinstance(node, dict) or not node.get("data"):
            continue
        decoded = decode_sveltekit_data(node["data"])
        if isinstance(decoded, dict) and isinstance(decoded.get("programs"), list):
            result: list[tuple[str, int, str]] = []
            for prog in decoded["programs"]:
                if not isinstance(prog, dict):
                    continue
                pid = str(prog.get("id") or "")
                tag = re.sub(r"^PROGRAM_", "", pid.upper()).strip()
                count = int(prog.get("playerCount") or 0)
                added = str(prog.get("addedOn") or "")[:10]
                if tag:
                    result.append((tag, count, added))
            return result
    return []


def select_latest_event_players(
    pool: list[PlayerCard],
    *,
    preferred_program_tags: list[str] | None = None,
    min_ovr: int = 122,
    max_ovr: int | None = None,
) -> tuple[str, list[PlayerCard]]:
    """Identify the latest major event in the high-OVR pool and return all its unique cards in [min_ovr, max_ovr]."""
    in_range = [
        p
        for p in pool
        if p.ovr >= min_ovr and (max_ovr is None or p.ovr <= max_ovr) and p.event_tag
    ]
    if not in_range:
        return "", []

    by_event: dict[str, list[PlayerCard]] = {}
    for p in in_range:
        by_event.setdefault(p.event_tag.upper(), []).append(p)

    # 1. Prefer the newest main program from /programs if it has >= 5 unique cards in range
    chosen_tag = ""
    if preferred_program_tags:
        for tag in preferred_program_tags:
            norm = tag.upper()
            if norm in by_event and len(by_event[norm]) >= 5:
                chosen_tag = norm
                break

    # 2. Otherwise pick the event tag with the newest added_at date (requiring >= 5 cards if possible)
    if not chosen_tag:
        candidates = [
            (
                max((p.added_at for p in cards), default=""),
                len(cards),
                tag,
            )
            for tag, cards in by_event.items()
            if len(cards) >= 5
        ]
        if not candidates:
            candidates = [
                (max((p.added_at for p in cards), default=""), len(cards), tag)
                for tag, cards in by_event.items()
            ]
        candidates.sort(reverse=True)
        chosen_tag = candidates[0][2]

    event_cards = [
        PlayerCard(
            asset_id=p.asset_id,
            name=p.name,
            card_name=p.card_name,
            ovr=p.ovr,
            position=p.position,
            program=p.program,
            event_tag=p.event_tag,
            section="event",
            image_url=p.image_url,
            pac=p.pac,
            sho=p.sho,
            pas=p.pas,
            dri=p.dri,
            def_stat=p.def_stat,
            phy=p.phy,
            skill_moves=p.skill_moves,
            weak_foot=p.weak_foot,
            preferred_foot=p.preferred_foot,
            work_rate=p.work_rate,
            height_cm=p.height_cm,
            meta_rating=p.meta_rating,
            base_price=p.base_price,
            shard_cost=p.shard_cost,
            shard_sell=p.shard_sell,
            auctionable=p.auctionable,
            playstyles=p.playstyles,
            detailed_stats=p.detailed_stats,
            added_at=p.added_at,
        )
        for p in by_event[chosen_tag]
    ]
    return chosen_tag, event_cards


def parse_renderz_players_page(html_text: str, *, section: str = "top", limit: int = 24) -> list[PlayerCard]:
    """Parse full hydrated player cards from https://renderz.app/players HTML."""
    objects = _iter_js_objects_in_array(html_text, "players:[")
    raw_players: list[PlayerCard] = []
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
        seen_ids.add(asset_id)

        first_name = _js_str(blob, "firstName")
        last_name = _js_str(blob, "lastName")
        full_name = f"{first_name} {last_name}".strip() if (first_name or last_name) else card_name

        source = _js_str(blob, "source")
        binding_xml = _js_str(blob, "bindingXml")
        tags = _js_str(blob, "tags")
        program = _humanize_program(source=source, binding_xml=binding_xml, tags=tags)
        event_tag = _extract_event_tag(tags=tags, source=source, binding_xml=binding_xml)

        pac, sho, pas, dri, def_stat, phy = _extract_avg_stats(blob, position)
        wr_att = _WORKRATE_MAP.get(_js_int(blob, "workRateAtt", -1), "")
        wr_def = _WORKRATE_MAP.get(_js_int(blob, "workRateDef", -1), "")
        work_rate = f"{wr_att}/{wr_def}" if (wr_att and wr_def) else ""
        pref_foot = _FOOT_MAP.get(_js_int(blob, "foot", 0), "")
        added_raw = _js_str(blob, "added")
        added_at = added_raw[:10] if len(added_raw) >= 10 else ""

        raw_players.append(
            PlayerCard(
                asset_id=asset_id,
                name=full_name,
                card_name=card_name,
                ovr=ovr,
                position=position.upper(),
                program=program,
                event_tag=event_tag,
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

    deduped = _dedupe_prefer_untradeable(raw_players)
    return deduped[:limit]


def parse_renderz_home_latest(html_text: str, *, limit: int = 24) -> list[PlayerCard]:
    """Parse the 'Latest FC Mobile Players & Ratings' cards from https://renderz.app/."""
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
    """Enrich a PlayerCard with Star Shard cost, full stats, program, weak foot, skill moves, and height."""
    soup = BeautifulSoup(html_text, "html.parser")

    def _meta(key: str) -> str:
        tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
        return str(tag.get("content", "")).strip() if tag and tag.get("content") else ""

    og_title = _meta("og:title")
    og_desc = _meta("og:description") or _meta("description")
    og_img = _meta("og:image") or base.image_url or renderz_og_image_url(base.asset_id)

    name = base.name
    program = base.program
    if og_title:
        title_m = re.match(r"^(.+?)\s+\d+\s+OVR\s+[A-Z]{2,3}\s*-\s*([^|]+)", og_title)
        if title_m:
            name = title_m.group(1).strip() or name
            if not program or program == "FC Mobile":
                program = title_m.group(2).strip() or program

    id_marker = f"id:{base.asset_id},"
    start = html_text.find(id_marker)
    detail_blob = html_text[start : start + 12000] if start != -1 else html_text

    first_name = _js_str(detail_blob, "firstName")
    last_name = _js_str(detail_blob, "lastName")
    if first_name or last_name:
        full = f"{first_name} {last_name}".strip()
        if len(full) >= len(name):
            name = full

    pac, sho, pas, dri, def_stat, phy = _extract_avg_stats(detail_blob, base.position)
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

    shard_cost, shard_sell = _extract_shard_prices(html_text)
    if not shard_cost:
        shard_cost = base.shard_cost
    if not shard_sell:
        shard_sell = base.shard_sell

    return PlayerCard(
        asset_id=base.asset_id,
        name=name,
        card_name=base.card_name,
        ovr=base.ovr,
        position=base.position,
        program=program,
        event_tag=base.event_tag,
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
        shard_cost=shard_cost,
        shard_sell=shard_sell,
        auctionable=base.auctionable,
        playstyles=playstyles,
        detailed_stats=detailed_stats,
        added_at=added_at,
    )


def _with_section(player: PlayerCard, section: str) -> PlayerCard:
    return PlayerCard(
        asset_id=player.asset_id,
        name=player.name,
        card_name=player.card_name,
        ovr=player.ovr,
        position=player.position,
        program=player.program,
        event_tag=player.event_tag,
        section=section,
        image_url=player.image_url,
        pac=player.pac,
        sho=player.sho,
        pas=player.pas,
        dri=player.dri,
        def_stat=player.def_stat,
        phy=player.phy,
        skill_moves=player.skill_moves,
        weak_foot=player.weak_foot,
        preferred_foot=player.preferred_foot,
        work_rate=player.work_rate,
        height_cm=player.height_cm,
        meta_rating=player.meta_rating,
        base_price=player.base_price,
        shard_cost=player.shard_cost,
        shard_sell=player.shard_sell,
        auctionable=player.auctionable,
        playstyles=player.playstyles,
        detailed_stats=player.detailed_stats,
        added_at=player.added_at,
    )


class PlayersFetcher:
    """Fetches latest event (122-124 OVR with Star Shard costs), top high-OVR, and latest drop cards from RenderZ."""

    def __init__(
        self,
        *,
        latest_limit: int = 24,
        top_limit: int = 60,
        min_event_ovr: int = 122,
        max_scan_pages: int = 22,
    ) -> None:
        self.latest_limit = latest_limit
        self.top_limit = top_limit
        self.min_event_ovr = min_event_ovr
        self.max_scan_pages = max_scan_pages

    async def fetch_all(self) -> list[PlayerCard]:
        async with build_async_client(timeout_seconds=22.0) as client:
            latest_raw, high_ovr_pool, program_tags = await asyncio.gather(
                self._fetch_home_latest(client),
                self._fetch_high_ovr_pool(client),
                self._fetch_recent_program_tags(client),
            )

            # Determine dynamic OVR floor: always cover top 3 OVR tiers (currently 122-124)
            top_ovr = max((p.ovr for p in high_ovr_pool), default=124)
            target_min_ovr = max(self.min_event_ovr, top_ovr - 2)

            event_tag, event_raw = select_latest_event_players(
                high_ovr_pool,
                preferred_program_tags=program_tags,
                min_ovr=target_min_ovr,
                max_ovr=top_ovr,
            )

            # Build Top OVR list covering 124, 123, and 122 OVR across latest & recent events
            top_candidates = [p for p in high_ovr_pool if target_min_ovr <= p.ovr <= top_ovr]
            top_candidates.sort(
                key=lambda p: (
                    0 if (event_tag and p.event_tag.upper() == event_tag.upper()) else 1,
                    -p.ovr,
                    p.added_at or "",
                )
            )
            # Re-sort so OVR stays descending while favoring newest events inside each OVR
            top_candidates.sort(
                key=lambda p: (
                    -p.ovr,
                    0 if (event_tag and p.event_tag.upper() == event_tag.upper()) else 1,
                    -(int(p.added_at.replace("-", "")) if p.added_at and p.added_at.replace("-", "").isdigit() else 0),
                    -p.meta_rating,
                )
            )
            # Ensure all 3 OVR tiers (124, 123, 122) are represented cleanly in Top list
            per_tier_cap = max(20, self.top_limit // 3)
            tier_counts: dict[int, int] = {}
            top_raw: list[PlayerCard] = []
            overflow: list[PlayerCard] = []
            for p in top_candidates:
                if tier_counts.get(p.ovr, 0) < per_tier_cap:
                    tier_counts[p.ovr] = tier_counts.get(p.ovr, 0) + 1
                    top_raw.append(_with_section(p, "top"))
                else:
                    overflow.append(_with_section(p, "top"))
            if len(top_raw) < self.top_limit:
                top_raw.extend(overflow[: self.top_limit - len(top_raw)])
            top_raw = top_raw[: self.top_limit]

            # Supplement latest drops with newest high-OVR cards if home returns fewer than latest_limit
            latest_list = list(latest_raw)
            seen_latest_ids = {p.asset_id for p in latest_list}
            if len(latest_list) < self.latest_limit and high_ovr_pool:
                newest_high = sorted(
                    high_ovr_pool,
                    key=lambda p: (p.added_at or "", p.ovr, p.meta_rating),
                    reverse=True,
                )
                for p in newest_high:
                    if p.asset_id not in seen_latest_ids:
                        seen_latest_ids.add(p.asset_id)
                        latest_list.append(_with_section(p, "latest"))
                        if len(latest_list) >= self.latest_limit:
                            break

            # Deduplicate detail fetches across event + latest + top (all event & latest + top untradeable cards)
            to_enrich_map: dict[int, PlayerCard] = {}
            for p in event_raw:
                to_enrich_map[p.asset_id] = p
            for p in latest_list:
                to_enrich_map.setdefault(p.asset_id, p)
            for p in top_raw:
                if not p.auctionable or not p.pac:
                    to_enrich_map.setdefault(p.asset_id, p)

            sem = asyncio.Semaphore(8)

            async def _enrich_one(aid: int, card: PlayerCard) -> tuple[int, PlayerCard]:
                async with sem:
                    enriched = await self._enrich_player(client, card)
                    return aid, enriched

            enriched_pairs = await asyncio.gather(
                *(_enrich_one(aid, card) for aid, card in to_enrich_map.items())
            )
            enriched_by_id = dict(enriched_pairs)

            enriched_event = [
                _with_section(enriched_by_id.get(p.asset_id, p), "event") for p in event_raw
            ]
            # Sort event players: OVR desc -> Star Shard players first -> shard cost desc -> meta desc
            enriched_event.sort(
                key=lambda p: (
                    -p.ovr,
                    0 if p.shard_cost > 0 else 1,
                    -p.shard_cost,
                    -p.meta_rating,
                    p.name.lower(),
                )
            )

            enriched_top = [
                _with_section(enriched_by_id.get(p.asset_id, p), "top") for p in top_raw
            ]
            enriched_top.sort(
                key=lambda p: (
                    -p.ovr,
                    0 if (event_tag and p.event_tag.upper() == event_tag.upper()) else 1,
                    0 if p.shard_cost > 0 else 1,
                    -p.shard_cost,
                    -p.meta_rating,
                )
            )

            enriched_latest = [
                _with_section(enriched_by_id.get(p.asset_id, p), "latest") for p in latest_list
            ]

            logger.info(
                "Fetched RenderZ players: event=%d (%s, %d with shards), top=%d, latest=%d",
                len(enriched_event),
                event_tag or "unknown",
                sum(1 for p in enriched_event if p.shard_cost > 0),
                len(enriched_top),
                len(enriched_latest),
            )
            return [*enriched_event, *enriched_top, *enriched_latest]

    async def _fetch_recent_program_tags(self, client) -> list[str]:
        try:
            resp = await client.get(RENDERZ_PROGRAMS_DATA_URL)
            resp.raise_for_status()
            programs = parse_renderz_programs_data_json(resp.json())
            # Prefer major events (>= 15 players) first, then remaining in newest order
            major = [tag for tag, count, _ in programs if count >= 15]
            minor = [tag for tag, count, _ in programs if count < 15]
            return [*major, *minor]
        except Exception as exc:
            logger.debug("Failed to fetch RenderZ programs list: %s", exc)
            return []

    async def _fetch_players_page_json(self, client, page: int) -> tuple[list[PlayerCard], bool]:
        try:
            resp = await client.get(f"{RENDERZ_PLAYERS_DATA_URL}?page={page}")
            resp.raise_for_status()
            return parse_renderz_players_data_json(resp.json(), section="top")
        except Exception as exc:
            logger.debug("Failed to fetch RenderZ players page %d JSON: %s", page, exc)
            return [], False

    async def _fetch_high_ovr_pool(self, client) -> list[PlayerCard]:
        """Scan /players/__data.json pages until OVR drops below min_event_ovr (e.g. 122)."""
        first_page, has_more = await self._fetch_players_page_json(client, 1)
        if not first_page:
            # Fallback to single HTML page if JSON endpoint ever fails
            return await self._fetch_top_players_html_fallback(client)

        all_cards: list[PlayerCard] = list(first_page)
        top_ovr = max(p.ovr for p in first_page)
        target_min_ovr = max(self.min_event_ovr, top_ovr - 2)

        next_page = 2
        batch_size = 6
        while has_more and next_page <= self.max_scan_pages:
            batch_pages = list(range(next_page, min(next_page + batch_size, self.max_scan_pages + 1)))
            batch_results = await asyncio.gather(
                *(self._fetch_players_page_json(client, pg) for pg in batch_pages)
            )
            stop = False
            for page_cards, page_has_more in batch_results:
                if not page_cards:
                    stop = True
                    break
                all_cards.extend(page_cards)
                if not page_has_more:
                    has_more = False
                    stop = True
                    break
                if max(p.ovr for p in page_cards) < target_min_ovr:
                    stop = True
                    break
            if stop:
                break
            next_page += batch_size

        deduped = _dedupe_prefer_untradeable(all_cards)
        logger.info(
            "Scanned RenderZ high-OVR pool: %d raw -> %d unique players (top OVR %d, floor %d)",
            len(all_cards),
            len(deduped),
            top_ovr,
            target_min_ovr,
        )
        return deduped

    async def _fetch_top_players_html_fallback(self, client) -> list[PlayerCard]:
        try:
            resp = await client.get(RENDERZ_PLAYERS_URL)
            resp.raise_for_status()
            return parse_renderz_players_page(resp.text, section="top", limit=self.top_limit)
        except Exception as exc:
            logger.warning("Failed to fetch RenderZ players database fallback: %s", exc)
            return []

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

    async def _enrich_player(self, client, player: PlayerCard) -> PlayerCard:
        url = RENDERZ_PLAYER_URL_TEMPLATE.format(asset_id=player.asset_id)
        try:
            resp = await client.get(url)
            resp.raise_for_status()
            return parse_renderz_player_detail(resp.text, player)
        except Exception as exc:
            logger.debug("Could not enrich RenderZ player %s: %s", player.asset_id, exc)
            return player
