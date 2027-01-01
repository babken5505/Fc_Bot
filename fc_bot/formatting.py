from __future__ import annotations

import html
import re
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from fc_bot.fetchers.players_fetcher import humanize_event_name
from fc_bot.fetchers.top10_fetcher import POSITION_LABELS, TOP10_POSITIONS, normalize_top10_position
from fc_bot.models import EventCountdown, NewsItem, PlayerCard, RedeemCode, Subscriber, TopPlayerEntry
from fc_bot.schedule_utils import (
    WEEKDAY_NAMES,
    format_timedelta,
    get_next_daily_reset,
    get_next_weekly_reset,
)

OFFICIAL_REDEEM_URL = "https://redeem.fcm.ea.com"

CATEGORY_EMOJI = {
    "Upcoming Players": "🔮",
    "Season Changes": "⚡",
    "Patch Notes": "🛠️",
    "Live Event": "🏆",
    "Official News": "📰",
    "Community News": "📣",
}

CAPTION_MAX_CHARS = 960
MESSAGE_MAX_CHARS = 3800


def esc(text: str) -> str:
    return html.escape(text or "")


def _truncate_text(text: str, max_len: int) -> str:
    clean = text.strip()
    if len(clean) <= max_len:
        return clean
    cut = clean[: max(0, max_len - 3)].rsplit(" ", 1)[0].rstrip(" ,;:-")
    if not cut:
        cut = clean[: max(0, max_len - 3)].rstrip()
    return cut + "..."


def _extract_caption_preview(item: NewsItem, max_chars: int) -> tuple[str, bool]:
    """Build a short, bullet-only preview (no long prose) for a photo caption."""
    bullet_lines = [
        line.strip()
        for line in (item.body or "").splitlines()
        if line.strip().startswith("• ")
    ]
    if bullet_lines:
        kept: list[str] = []
        for line in bullet_lines[:8]:
            candidate = "\n".join([*kept, line])
            if len(candidate) > max_chars:
                break
            kept.append(line)
        if kept:
            return "\n".join(kept), False

    if item.summary:
        return _truncate_text(item.summary.strip(), min(max_chars, 260)), False

    body_blocks = [b.strip() for b in (item.body or "").split("\n\n") if b.strip() and not b.strip().startswith("## ")]
    if body_blocks:
        return _truncate_text(body_blocks[0], min(max_chars, 260)), False
    return "", False


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("🔮 Upcoming & Changes", callback_data="menu:news"),
                InlineKeyboardButton("⚽ New Players", callback_data="menu:players"),
            ],
            [
                InlineKeyboardButton("🏆 Top 10 Players", callback_data="menu:top10"),
                InlineKeyboardButton("💎 Event Shards", callback_data="menu:shards"),
            ],
            [
                InlineKeyboardButton("🎁 Redeem Codes", callback_data="menu:codes"),
                InlineKeyboardButton("⏰ Reset Timers", callback_data="menu:reset"),
            ],
            [
                InlineKeyboardButton("📅 Events", callback_data="menu:events"),
                InlineKeyboardButton("🔄 Check Now", callback_data="menu:refresh"),
            ],
            [
                InlineKeyboardButton("⚙️ Alert Settings", callback_data="menu:settings"),
            ],
        ]
    )


def redeem_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔗 Open EA Redeem Site", url=OFFICIAL_REDEEM_URL)],
            [InlineKeyboardButton("🔄 Check for New Codes", callback_data="menu:refresh_codes")],
        ]
    )


def settings_keyboard(sub: Subscriber) -> InlineKeyboardMarkup:
    def icon(flag: bool) -> str:
        return "✅ ON" if flag else "❌ OFF"

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"🔮 Upcoming & Season Alerts: {icon(sub.news_enabled)}",
                    callback_data="toggle:news",
                )
            ],
            [
                InlineKeyboardButton(
                    f"⚽ New Player Alerts: {icon(sub.players_enabled)}",
                    callback_data="toggle:players",
                )
            ],
            [
                InlineKeyboardButton(
                    f"🎁 Redeem Code Alerts: {icon(sub.codes_enabled)}",
                    callback_data="toggle:codes",
                )
            ],
            [
                InlineKeyboardButton(
                    f"⏰ Reset & Event Reminders: {icon(sub.resets_enabled)}",
                    callback_data="toggle:resets",
                )
            ],
            [InlineKeyboardButton("⬅️ Back to Menu", callback_data="menu:home")],
        ]
    )


def news_browser_keyboard(item: NewsItem, *, index: int, total: int) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    if total > 1:
        prev_idx = (index - 1) % total
        next_idx = (index + 1) % total
        rows.append(
            [
                InlineKeyboardButton("⬅️ Prev", callback_data=f"news:page:{prev_idx}"),
                InlineKeyboardButton(f"📰 {index + 1} / {total}", callback_data="news:noop"),
                InlineKeyboardButton("Next ➡️", callback_data=f"news:page:{next_idx}"),
            ]
        )

    if item.extra_images:
        rows.append(
            [
                InlineKeyboardButton(
                    f"🖼️ All Photos ({len(item.extra_images)})",
                    callback_data=f"news:photos:{item.item_id}",
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="news:refresh"),
            InlineKeyboardButton("🏠 Menu", callback_data="menu:home_new"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def news_alert_keyboard(item: NewsItem) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if item.extra_images:
        rows.append(
            [
                InlineKeyboardButton(
                    f"🖼️ All Photos ({len(item.extra_images)})",
                    callback_data=f"news:photos:{item.item_id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("🔮 Browse Upcoming & Changes", callback_data="menu:news")])
    return InlineKeyboardMarkup(rows)


def format_coins(amount: int) -> str:
    if amount <= 0:
        return ""
    if amount >= 1_000_000_000:
        return f"{amount / 1_000_000_000:.2f}B".rstrip("0").rstrip(".")
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:.1f}M".rstrip("0").rstrip(".")
    if amount >= 1_000:
        return f"{amount / 1_000:.0f}K"
    return str(amount)


def format_shards(amount: int) -> str:
    if amount <= 0:
        return ""
    return f"{amount:,}"


def players_browser_keyboard(
    player: PlayerCard,
    *,
    section: str,
    index: int,
    total: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []

    if total > 1:
        prev_idx = (index - 1) % total
        next_idx = (index + 1) % total
        rows.append(
            [
                InlineKeyboardButton("⬅️ Prev", callback_data=f"players:page:{section}:{prev_idx}"),
                InlineKeyboardButton(f"⚽ {index + 1} / {total}", callback_data="players:noop"),
                InlineKeyboardButton("Next ➡️", callback_data=f"players:page:{section}:{next_idx}"),
            ]
        )

    event_label = "✅ 🏆 Event" if section == "event" else "🏆 Event"
    top_label = "✅ 🔥 Top OVR" if section == "top" else "🔥 Top OVR"
    latest_label = "✅ 🆕 Latest" if section == "latest" else "🆕 Latest"
    rows.append(
        [
            InlineKeyboardButton(event_label, callback_data="players:tab:event"),
            InlineKeyboardButton(top_label, callback_data="players:tab:top"),
            InlineKeyboardButton(latest_label, callback_data="players:tab:latest"),
        ]
    )

    detail_row: list[InlineKeyboardButton] = [
        InlineKeyboardButton("📋 Full Shard List", callback_data=f"players:list:{section}"),
    ]
    if player.detailed_stats:
        detail_row.append(InlineKeyboardButton("📊 Full Stats", callback_data=f"players:stats:{player.asset_id}"))
    rows.append(detail_row)

    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data=f"players:refresh:{section}"),
            InlineKeyboardButton("🏠 Menu", callback_data="menu:home_new"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def player_alert_keyboard(player: PlayerCard) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if player.detailed_stats:
        rows.append([InlineKeyboardButton("📊 Full Stats", callback_data=f"players:stats:{player.asset_id}")])
    rows.append(
        [
            InlineKeyboardButton("📋 Event Shard List", callback_data="players:list:event"),
            InlineKeyboardButton("⚽ Browse Players", callback_data="menu:players"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def format_player_card_caption(
    player: PlayerCard,
    *,
    section: str | None = None,
    index: int | None = None,
    total: int | None = None,
) -> str:
    """Format a RenderZ player card caption (<= 1024 chars) readable right inside Telegram."""
    sec = section or player.section
    if sec == "event":
        event_title = humanize_event_name(player.event_tag, player.program)
        sec_label = f"🏆 {event_title} (122–124)"
    elif sec == "top":
        sec_label = "🔥 Top 122–124 OVR"
    else:
        sec_label = "🆕 Latest Drops"
    counter = f"  •  <b>{index + 1}/{total}</b>" if (index is not None and total is not None) else ""

    lines = [
        f"⚽ <b>New Players • {esc(sec_label)}</b>{counter}",
        f"<b>{esc(player.name)} — {player.ovr} OVR ({esc(player.position)})</b>",
    ]

    meta_bits: list[str] = []
    if player.program:
        meta_bits.append(f"🏷️ {esc(player.program)}")
    if player.meta_rating > 0:
        meta_bits.append(f"⭐ Meta {player.meta_rating:.1f}")
    if not player.auctionable:
        meta_bits.append("🔒 Untradeable")
    elif player.base_price > 0:
        meta_bits.append(f"💰 {format_coins(player.base_price)} Coins")
    if meta_bits:
        lines.append(f"<i>{' • '.join(meta_bits)}</i>")

    if player.shard_cost > 0:
        shard_line = f"💎 <b>Shard Cost:</b> {format_shards(player.shard_cost)} Star Shards"
        if player.shard_sell > 0:
            shard_line += f" <i>(Release: {format_shards(player.shard_sell)})</i>"
        lines.append(shard_line)
    elif sec == "event" and not player.auctionable:
        lines.append("💎 <b>Shard Cost:</b> <i>Pack / Event Exclusive</i>")

    if any((player.pac, player.sho, player.pas, player.dri, player.def_stat, player.phy)):
        if player.position.upper() == "GK":
            lines.append(
                f"\n🧤 DIV <b>{player.pac}</b>  |  🤲 POS <b>{player.sho}</b>  |  🖐️ HAN <b>{player.pas}</b>\n"
                f"⚡ REF <b>{player.dri}</b>  |  🦵 KIC <b>{player.def_stat}</b>  |  💪 PHY <b>{player.phy}</b>"
            )
        else:
            lines.append(
                f"\n⚡ PAC <b>{player.pac}</b>  |  🎯 SHO <b>{player.sho}</b>  |  🎨 PAS <b>{player.pas}</b>\n"
                f"🪄 DRI <b>{player.dri}</b>  |  🛡️ DEF <b>{player.def_stat}</b>  |  💪 PHY <b>{player.phy}</b>"
            )

    profile_bits: list[str] = []
    if player.skill_moves:
        profile_bits.append(f"Skill: {player.skill_moves}★")
    if player.weak_foot:
        profile_bits.append(f"WF: {player.weak_foot}★")
    if player.preferred_foot:
        profile_bits.append(f"Foot: {esc(player.preferred_foot)}")
    if player.work_rate:
        profile_bits.append(f"WR: {esc(player.work_rate)}")
    if player.height_cm:
        profile_bits.append(f"{player.height_cm}cm")
    if profile_bits:
        lines.append("\n" + " • ".join(profile_bits))

    if player.playstyles:
        lines.append(f"✨ <b>PlayStyles:</b> {esc(', '.join(player.playstyles))}")

    footer_bits = ["Source: RenderZ"]
    if player.added_at:
        footer_bits.append(f"Added {esc(player.added_at)}")
    lines.append(f"\n<i>{' • '.join(footer_bits)}</i>")

    caption = "\n".join(lines)
    if len(caption) > 1020:
        caption = caption[:1017].rstrip() + "..."
    return caption


def format_players_shard_list(players: list[PlayerCard], *, section: str = "event") -> list[str]:
    """Render a full OVR-grouped list of players with exact Star Shard costs (chunked for Telegram)."""
    if not players:
        return [
            "⚽ <b>FC Mobile Players &amp; Shard Costs</b>\n\n"
            "No players cached yet. Tap <b>🔄 Refresh</b> or run /refresh."
        ]

    ovrs = sorted({p.ovr for p in players}, reverse=True)
    ovr_span = f"{ovrs[-1]}–{ovrs[0]} OVR" if len(ovrs) > 1 else f"{ovrs[0]} OVR"

    if section == "event":
        sample = players[0]
        event_title = humanize_event_name(sample.event_tag, sample.program)
        header = (
            f"🏆 <b>{esc(event_title)} — {ovr_span} Players &amp; Shard Costs</b>\n"
            f"<i>{len(players)} players • Star Signings prices from RenderZ</i>"
        )
    elif section == "top":
        header = (
            f"🔥 <b>Top {ovr_span} Players &amp; Shard Costs</b>\n"
            f"<i>{len(players)} players • Star Signings prices from RenderZ</i>"
        )
    else:
        header = (
            f"🆕 <b>Latest Drops — Players &amp; Shard Costs</b>\n"
            f"<i>{len(players)} players • Source: RenderZ</i>"
        )

    blocks: list[str] = []
    for ovr in ovrs:
        tier = [p for p in players if p.ovr == ovr]
        tier_lines = [f"<b>⭐ {ovr} OVR ({len(tier)})</b>"]
        for p in tier:
            if p.shard_cost > 0:
                cost_str = f"💎 <b>{format_shards(p.shard_cost)}</b> Shards"
                if p.shard_sell > 0:
                    cost_str += f" <i>(Sell: {format_shards(p.shard_sell)})</i>"
            elif not p.auctionable:
                cost_str = "📦 <i>Pack / Exclusive</i>"
            elif p.base_price > 0:
                cost_str = f"💰 {format_coins(p.base_price)} Coins"
            else:
                cost_str = "<i>N/A</i>"
            prog_suffix = f" · {esc(p.program)}" if (section != "event" and p.program) else ""
            tier_lines.append(f"• <b>{esc(p.name)}</b> ({esc(p.position)}) — {cost_str}{prog_suffix}")
        blocks.append("\n".join(tier_lines))

    chunks: list[str] = []
    current = header
    for block in blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) <= MESSAGE_MAX_CHARS:
            current = candidate
        else:
            chunks.append(current)
            # If a single OVR tier block exceeds MESSAGE_MAX_CHARS, split line by line
            if len(block) > MESSAGE_MAX_CHARS:
                sub = ""
                for line in block.split("\n"):
                    cand_sub = f"{sub}\n{line}" if sub else line
                    if len(cand_sub) <= MESSAGE_MAX_CHARS:
                        sub = cand_sub
                    else:
                        if sub:
                            chunks.append(sub)
                        sub = line
                current = sub
            else:
                current = block
    if current:
        chunks.append(current)
    return chunks


_STAT_GROUPS_OUTFIELD: list[tuple[str, list[tuple[str, str]]]] = [
    ("⚡ Pace", [("acc", "Acceleration"), ("spd", "Sprint Speed")]),
    ("🎯 Shooting", [("pos", "Positioning"), ("fin", "Finishing"), ("sho", "Shot Power"), ("lsa", "Long Shots"), ("vol", "Volleys"), ("pen", "Penalties")]),
    ("🎨 Passing", [("vis", "Vision"), ("cro", "Crossing"), ("frk", "Free Kick"), ("spa", "Short Pass"), ("lpa", "Long Pass"), ("cur", "Curve")]),
    ("🪄 Dribbling", [("agi", "Agility"), ("bal", "Balance"), ("rea", "Reactions"), ("bac", "Ball Control"), ("dri", "Dribbling")]),
    ("🛡️ Defending", [("mrk", "Marking"), ("stt", "Stand Tackle"), ("slt", "Slide Tackle"), ("awr", "Awareness"), ("hea", "Heading")]),
    ("💪 Physical", [("jmp", "Jumping"), ("str", "Strength"), ("agg", "Aggression"), ("sta", "Stamina")]),
]

_STAT_GROUPS_GK: list[tuple[str, list[tuple[str, str]]]] = [
    ("🧤 Goalkeeping", [("gkd", "GK Diving"), ("gkp", "GK Positioning"), ("han", "GK Handling"), ("ref", "GK Reflexes"), ("gkk", "GK Kicking")]),
    ("💪 Physical & Reactions", [("rea", "Reactions"), ("jmp", "Jumping"), ("str", "Strength"), ("agi", "Agility"), ("lpa", "Long Pass")]),
]


def format_player_full_stats(player: PlayerCard) -> str:
    """Format the full detailed RenderZ stat breakdown right inside Telegram."""
    stats_map = dict(player.detailed_stats)
    lines = [
        f"📊 <b>{esc(player.name)} — {player.ovr} OVR ({esc(player.position)})</b>",
    ]
    if player.program:
        lines.append(f"<i>{esc(player.program)} • RenderZ Full Stats</i>")
    if not stats_map:
        lines.append("\nDetailed stats are not available for this card yet.")
        return "\n".join(lines)

    groups = _STAT_GROUPS_GK if player.position.upper() == "GK" else _STAT_GROUPS_OUTFIELD
    for heading, fields in groups:
        vals = [f"{label}: <b>{stats_map[key]}</b>" for key, label in fields if key in stats_map]
        if vals:
            lines.append(f"\n<b>{heading}</b>\n" + " • ".join(vals))

    if "total" in stats_map:
        lines.append(f"\n🧮 <b>Total Stats:</b> {stats_map['total']}")
    return "\n".join(lines)


def top10_list_keyboard(position: str) -> InlineKeyboardMarkup:
    active_pos = normalize_top10_position(position)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton("🃏 Inspect Cards (1–10)", callback_data=f"top10:cards:{active_pos}:0"),
            InlineKeyboardButton("🔄 Refresh", callback_data=f"top10:refresh:{active_pos}"),
        ]
    ]
    # 12 positions in 3 neat rows of 4
    for start in range(0, len(TOP10_POSITIONS), 4):
        group = TOP10_POSITIONS[start : start + 4]
        rows.append(
            [
                InlineKeyboardButton(
                    f"✅ {pos}" if pos == active_pos else pos,
                    callback_data=f"top10:pos:{pos}",
                )
                for pos in group
            ]
        )
    rows.append([InlineKeyboardButton("🏠 Menu", callback_data="menu:home_new")])
    return InlineKeyboardMarkup(rows)


def top10_card_keyboard(
    entry: TopPlayerEntry,
    *,
    index: int,
    total: int,
) -> InlineKeyboardMarkup:
    pos = normalize_top10_position(entry.position)
    rows: list[list[InlineKeyboardButton]] = []
    if total > 1:
        prev_idx = (index - 1) % total
        next_idx = (index + 1) % total
        rows.append(
            [
                InlineKeyboardButton("⬅️ Prev", callback_data=f"top10:cards:{pos}:{prev_idx}"),
                InlineKeyboardButton(f"🏆 #{entry.rank} / {total}", callback_data="top10:noop"),
                InlineKeyboardButton("Next ➡️", callback_data=f"top10:cards:{pos}:{next_idx}"),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(f"🖼️ Top 10 {pos} Grid", callback_data=f"top10:pos:{pos}"),
            InlineKeyboardButton("🔄 Refresh", callback_data=f"top10:refresh_cards:{pos}"),
        ]
    )
    rows.append([InlineKeyboardButton("🏠 Menu", callback_data="menu:home_new")])
    return InlineKeyboardMarkup(rows)


def format_top10_grid_caption(position: str, entries: list[TopPlayerEntry]) -> str:
    """Short caption shown underneath the FC Mobile Forum-style Top 10 visual grid."""
    pos = normalize_top10_position(position)
    pos_title = POSITION_LABELS.get(pos, pos)
    if not entries:
        return (
            f"🏆 <b>Top 10 {esc(pos_title)} ({esc(pos)})</b>\n\n"
            "No rankings cached for this position yet. Tap <b>🔄 Refresh</b> to fetch from FC Mobile Forum."
        )
    updated = next((e.updated_date for e in entries if e.updated_date), "")
    meta = f"Source: FC Mobile Forum{f' • Updated {esc(updated)}' if updated else ''}"
    return (
        f"🏆 <b>Top 10 {esc(pos_title)} ({esc(pos)})</b>\n"
        f"<i>{meta}</i>\n\n"
        "Tap any position below to switch, or tap <b>🃏 Inspect Cards (1–10)</b> for individual full-stat cards."
    )


def format_top10_list(position: str, entries: list[TopPlayerEntry]) -> str:
    pos = normalize_top10_position(position)
    pos_title = POSITION_LABELS.get(pos, pos)
    if not entries:
        return (
            f"🏆 <b>Top 10 Players — {esc(pos_title)} ({esc(pos)})</b>\n\n"
            "No rankings cached for this position yet. Tap <b>🔄 Refresh</b> to fetch from FC Mobile Forum."
        )

    updated = next((e.updated_date for e in entries if e.updated_date), "")
    lines = [
        f"🏆 <b>Top 10 {esc(pos_title)} ({esc(pos)})</b>",
        f"<i>Source: FC Mobile Forum{f' • Updated {esc(updated)}' if updated else ''}</i>\n",
    ]
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    for entry in entries[:10]:
        prefix = medals.get(entry.rank, f"<b>{entry.rank}.</b>")
        prog = f" · <i>{esc(entry.program)}</i>" if entry.program else ""
        lines.append(f"{prefix} <b>{esc(entry.name)}</b>{prog}")

        details: list[str] = []
        if entry.shard_value > 0:
            details.append(f"💎 <b>{format_shards(entry.shard_value)}</b> Shards")
        if entry.skill_moves or entry.weak_foot:
            sm = f"{entry.skill_moves}★ SM" if entry.skill_moves else ""
            wf = f"{entry.weak_foot}★ WF" if entry.weak_foot else ""
            details.append(" / ".join(x for x in (sm, wf) if x))
        if entry.preferred_foot:
            details.append(f"🦶 {esc(entry.preferred_foot)}")
        if details:
            lines.append("    " + " • ".join(details))

    lines.append("\n<i>Tap any position below to switch, or tap Browse Cards to view full card graphics.</i>")
    return "\n".join(lines)


def format_top10_card_caption(
    entry: TopPlayerEntry,
    *,
    index: int | None = None,
    total: int | None = None,
) -> str:
    pos = normalize_top10_position(entry.position)
    pos_title = POSITION_LABELS.get(pos, pos)
    counter = f"  •  <b>{index + 1}/{total}</b>" if (index is not None and total is not None) else ""
    lines = [
        f"🏆 <b>Top 10 {esc(pos_title)} ({esc(pos)})</b>{counter}",
        f"<b>#{entry.rank} — {esc(entry.name)}</b>",
    ]
    if entry.program:
        lines.append(f"<i>🏷️ {esc(entry.program)}</i>")

    if entry.shard_value > 0:
        lines.append(f"💎 <b>Shard Value:</b> {format_shards(entry.shard_value)} Star Shards")

    profile_bits: list[str] = []
    if entry.skill_moves:
        profile_bits.append(f"Skill: {entry.skill_moves}★")
    if entry.weak_foot:
        profile_bits.append(f"WF: {entry.weak_foot}★")
    if entry.preferred_foot:
        profile_bits.append(f"Foot: {esc(entry.preferred_foot)}")
    if profile_bits:
        lines.append("\n" + " • ".join(profile_bits))

    footer_bits = [f"Source: {entry.source or 'FC Mobile Forum'}"]
    if entry.updated_date:
        footer_bits.append(f"Updated {entry.updated_date}")
    lines.append(f"\n<i>{' • '.join(esc(b) for b in footer_bits)}</i>")

    caption = "\n".join(lines)
    if len(caption) > 1020:
        caption = caption[:1017].rstrip() + "..."
    return caption


def format_welcome_message() -> str:
    return (
        "⚽ <b>Welcome to FC Mobile Info Bot!</b>\n\n"
        "You are now subscribed to automatic alerts for:\n"
        "• 🔮 <b>Upcoming Players &amp; Next-Season Changes</b> — pictures + short bullets (no long text)\n"
        "• ⚽ <b>New Players Chapter (from RenderZ)</b> — card pics, OVR &amp; full stats\n"
        "• 🏆 <b>Top 10 Players (from FC Mobile Forum)</b> — meta rankings by position\n"
        "• 🎁 <b>Active Redeem Codes &amp; Free Rewards</b>\n"
        "• ⏰ <b>Daily &amp; Weekly Reset + Event Countdown Reminders</b>\n\n"
        "Use the buttons below or type /help to see all commands."
    )


def format_help_message() -> str:
    return (
        "⚽ <b>FC Mobile Bot Commands</b>\n\n"
        "🔮 /news — Upcoming next-week players &amp; next-season changes (pictures + short list)\n"
        "⚽ /players — Latest Event 122–124 OVR cards, shard costs &amp; stats (RenderZ)\n"
        "🏆 /top10 <code>[position]</code> — Top 10 Players by position from FC Mobile Forum (e.g. /top10 st, /top10 cb)\n"
        "💎 /shards — Full latest event 122–124 OVR player list with Star Shard costs\n"
        "🎁 /codes — Latest 2 active FC Mobile redeem codes (tap to copy)\n"
        "⏰ /reset — Live countdown to Daily &amp; Weekly resets\n"
        "📅 /events — View your tracked event countdowns\n"
        "➕ /addevent <code>Name | 3d 5h</code> or <code>Name | 2026-12-31 01:00</code> — Track an event\n"
        "🗑️ /delevent <code>id</code> — Remove a tracked event\n"
        "🎟️ /addcode <code>CODE Reward</code> — Save/share a redeem code\n"
        "🚫 /expirecode <code>CODE</code> — Mark a code as expired\n"
        "🔄 /refresh — Force-check all sources right now\n"
        "⚙️ /settings — Toggle which push alerts you receive\n"
        "🔕 /stop — Unsubscribe from automatic alerts"
    )


def format_news_card_caption(
    item: NewsItem,
    *,
    index: int | None = None,
    total: int | None = None,
) -> str:
    """Format a concise picture-news caption (<= 1024 chars) with short bullets and no long prose."""
    emoji = CATEGORY_EMOJI.get(item.category, "📰")
    counter = f"  •  <b>{index + 1}/{total}</b>" if (index is not None and total is not None) else ""
    header_lines = [
        f"{emoji} <b>FC Mobile {esc(item.category)}</b>{counter}",
        f"<b>{esc(item.title)}</b>",
    ]

    meta_parts: list[str] = []
    if item.published_at:
        meta_parts.append(f"📅 {esc(item.published_at)}")
    meta_parts.append(esc(item.source))
    header_lines.append(f"<i>{' • '.join(meta_parts)}</i>")
    header = "\n".join(header_lines)

    available_plain = max(120, CAPTION_MAX_CHARS - len(header) - 40)
    preview, _ = _extract_caption_preview(item, available_plain)

    parts = [header]
    if preview:
        escaped_preview = esc(preview)
        max_escaped = CAPTION_MAX_CHARS - len(header) - 8
        if len(escaped_preview) > max_escaped:
            ratio = max_escaped / max(1, len(escaped_preview))
            preview = _truncate_text(preview, max(80, int(len(preview) * ratio) - 10))
            escaped_preview = esc(preview)
        parts.append(escaped_preview)

    return "\n\n".join(parts)


def format_news_alert(item: NewsItem) -> str:
    return format_news_card_caption(item)


def format_news_full_article(item: NewsItem) -> list[str]:
    """Render the full article into one or more Telegram HTML messages (<= 3800 chars each)."""
    emoji = CATEGORY_EMOJI.get(item.category, "📰")
    meta_parts = []
    if item.published_at:
        meta_parts.append(f"📅 {esc(item.published_at)}")
    meta_parts.append(esc(item.source))

    header = (
        f"{emoji} <b>{esc(item.title)}</b>\n"
        f"<i>{' • '.join(meta_parts)}</i>"
    )

    raw_blocks = [b.strip() for b in item.body.split("\n\n") if b.strip()] if item.body else []
    if not raw_blocks and item.summary:
        raw_blocks = [item.summary.strip()]
    if not raw_blocks:
        return [f"{header}\n\nNo additional details were included in this post."]

    formatted_blocks: list[str] = []
    for block in raw_blocks:
        if block.startswith("## "):
            heading = block[3:].strip()
            formatted_blocks.append(f"<b>▸ {esc(heading)}</b>")
        else:
            formatted_blocks.append(esc(block))

    chunks: list[str] = []
    current = header
    for block in formatted_blocks:
        candidate = f"{current}\n\n{block}"
        if len(candidate) <= MESSAGE_MAX_CHARS:
            current = candidate
        else:
            chunks.append(current)
            if len(block) > MESSAGE_MAX_CHARS:
                current = _truncate_text(block, MESSAGE_MAX_CHARS)
            else:
                current = block
    if current:
        chunks.append(current)
    return chunks


def format_news_digest(items: list[NewsItem]) -> str:
    if not items:
        return (
            "🔮 <b>FC Mobile Upcoming Players News</b>\n\n"
            "No upcoming next-week player news cached yet. Tap <b>Check Now</b> or run /refresh to fetch the latest drops."
        )
    lines = ["🔮 <b>Upcoming FC Mobile Next-Week Players News</b>\n"]
    for idx, item in enumerate(items, 1):
        emoji = CATEGORY_EMOJI.get(item.category, "📰")
        date_suffix = f" ({esc(item.published_at)})" if item.published_at else ""
        summary_line = f"\n    {esc(_truncate_text(item.summary, 140))}" if item.summary else ""
        lines.append(
            f"{idx}. {emoji} <b>[{esc(item.category)}] {esc(item.title)}</b>"
            f"\n    <i>{esc(item.source)}{date_suffix}</i>{summary_line}"
        )
    return "\n\n".join(lines)


def format_new_codes_alert(codes: list[RedeemCode]) -> str:
    header = "🚨🎁 <b>NEW FC Mobile Redeem Code!</b>" if len(codes) == 1 else "🚨🎁 <b>NEW FC Mobile Redeem Codes!</b>"
    lines = [header, "<i>Tap any code to copy, then redeem on the official EA site:</i>\n"]
    for item in codes:
        lines.append(f"• <code>{esc(item.code)}</code> — {esc(item.reward)}")
    lines.append(f'\n🔗 Redeem at: <a href="{OFFICIAL_REDEEM_URL}">redeem.fcm.ea.com</a>')
    return "\n".join(lines)


def format_codes_list(codes: list[RedeemCode]) -> str:
    if not codes:
        return (
            "🎁 <b>Latest FC Mobile Redeem Codes</b>\n\n"
            "No active redeem codes found right now. I'll notify you as soon as a new code drops!\n"
            "Tip: If you catch a livestream code first, add it with <code>/addcode CODE Reward</code>.\n\n"
            f'🔗 Official site: <a href="{OFFICIAL_REDEEM_URL}">redeem.fcm.ea.com</a>'
        )
    lines = [
        "🎁 <b>Latest FC Mobile Redeem Codes</b>",
        "<i>Tap any code to copy it:</i>\n",
    ]
    for item in codes:
        lines.append(f"• <code>{esc(item.code)}</code> — {esc(item.reward)} <i>({esc(item.source)})</i>")
    lines.append(f'\n🔗 Redeem at: <a href="{OFFICIAL_REDEEM_URL}">redeem.fcm.ea.com</a>')
    lines.append("<i>Codes expire quickly — redeem as soon as possible!</i>")
    return "\n".join(lines)


def format_reset_status(
    *,
    reset_hour: int,
    reset_minute: int,
    weekly_weekday: int,
    events: list[EventCountdown],
    now_utc: datetime | None = None,
) -> str:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    next_daily = get_next_daily_reset(now, reset_hour=reset_hour, reset_minute=reset_minute)
    next_weekly = get_next_weekly_reset(
        now,
        reset_hour=reset_hour,
        reset_minute=reset_minute,
        weekly_weekday=weekly_weekday,
    )
    weekday_name = WEEKDAY_NAMES[weekly_weekday]
    lines = [
        "⏰ <b>FC Mobile Reset Timers</b>\n",
        f"🌅 <b>Daily Reset ({reset_hour:02d}:{reset_minute:02d} UTC)</b>",
        f"    In <b>{format_timedelta(next_daily - now)}</b> ({next_daily.strftime('%Y-%m-%d %H:%M UTC')})\n",
        f"📆 <b>Weekly Reset ({weekday_name} {reset_hour:02d}:{reset_minute:02d} UTC)</b>",
        f"    In <b>{format_timedelta(next_weekly - now)}</b> ({next_weekly.strftime('%Y-%m-%d %H:%M UTC')})",
    ]
    if events:
        lines.append("\n📅 <b>Tracked Event Countdowns</b>")
        for ev in events[:5]:
            remaining = ev.ends_at_utc - now
            if remaining.total_seconds() <= 0:
                status = "Ended"
            else:
                status = f"Ends in <b>{format_timedelta(remaining)}</b>"
            lines.append(
                f"• <code>#{ev.event_id}</code> <b>{esc(ev.name)}</b> — {status} "
                f"<i>({ev.ends_at_utc.strftime('%Y-%m-%d %H:%M UTC')})</i>"
            )
    else:
        lines.append(
            "\n💡 Track any live event with:\n<code>/addevent Winter Wonders | 7d</code>"
        )
    return "\n".join(lines)


def format_events_list(events: list[EventCountdown], now_utc: datetime | None = None) -> str:
    now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not events:
        return (
            "📅 <b>Tracked FC Mobile Events</b>\n\n"
            "You haven't added any event countdowns yet.\n"
            "Add one with:\n"
            "<code>/addevent TOTY Event | 14d</code>\n"
            "or\n"
            "<code>/addevent Star Pass | 2026-12-31 01:00</code>"
        )
    lines = ["📅 <b>Tracked FC Mobile Events</b>\n"]
    for ev in events:
        remaining = ev.ends_at_utc - now
        if remaining.total_seconds() <= 0:
            rem_text = "Ended"
        else:
            rem_text = f"<b>{format_timedelta(remaining)}</b> left"
        lines.append(
            f"• <code>#{ev.event_id}</code> <b>{esc(ev.name)}</b>\n"
            f"    ⏳ {rem_text} ({ev.ends_at_utc.strftime('%Y-%m-%d %H:%M UTC')})"
        )
    lines.append("\nRemove an event with <code>/delevent ID</code>")
    return "\n".join(lines)
