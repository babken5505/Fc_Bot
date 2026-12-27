from __future__ import annotations

import html
import re
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from fc_bot.models import EventCountdown, NewsItem, RedeemCode, Subscriber
from fc_bot.schedule_utils import (
    WEEKDAY_NAMES,
    format_timedelta,
    get_next_daily_reset,
    get_next_weekly_reset,
)

OFFICIAL_REDEEM_URL = "https://redeem.fcm.ea.com"

CATEGORY_EMOJI = {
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
    """Build a readable plain-text preview for a photo caption and report whether more body text exists."""
    parts: list[str] = []
    seen_norm: set[str] = set()

    if item.summary:
        s = item.summary.strip()
        parts.append(s)
        seen_norm.add(re.sub(r"\W+", "", s.lower())[:60])

    body_blocks = [b.strip() for b in item.body.split("\n\n") if b.strip()] if item.body else []
    extra_body_blocks = 0
    for block in body_blocks:
        if block.startswith("## "):
            continue
        norm = re.sub(r"\W+", "", block.lower())[:60]
        if norm and norm in seen_norm:
            continue
        seen_norm.add(norm)
        parts.append(block)
        extra_body_blocks += 1
        if len("\n\n".join(parts)) >= max_chars + 80:
            break

    combined = "\n\n".join(parts).strip()
    if not combined:
        return "", False

    truncated = len(combined) > max_chars or len(body_blocks) > extra_body_blocks + 1
    if len(combined) > max_chars:
        combined = _truncate_text(combined, max_chars)
    return combined, truncated


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📰 Picture News", callback_data="menu:news"),
                InlineKeyboardButton("🎁 Redeem Codes", callback_data="menu:codes"),
            ],
            [
                InlineKeyboardButton("⏰ Reset Timers", callback_data="menu:reset"),
                InlineKeyboardButton("📅 Events", callback_data="menu:events"),
            ],
            [
                InlineKeyboardButton("🔄 Check Now", callback_data="menu:refresh"),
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
                    f"📰 News & Events Alerts: {icon(sub.news_enabled)}",
                    callback_data="toggle:news",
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

    reader_row: list[InlineKeyboardButton] = []
    if item.body:
        reader_row.append(InlineKeyboardButton("📖 Read Full Story", callback_data=f"news:full:{item.item_id}"))
    if item.extra_images:
        reader_row.append(
            InlineKeyboardButton(
                f"🖼️ More Photos ({len(item.extra_images)})",
                callback_data=f"news:photos:{item.item_id}",
            )
        )
    if reader_row:
        rows.append(reader_row)

    rows.append(
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="news:refresh"),
            InlineKeyboardButton("🏠 Menu", callback_data="menu:home_new"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def news_alert_keyboard(item: NewsItem) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    reader_row: list[InlineKeyboardButton] = []
    if item.body:
        reader_row.append(InlineKeyboardButton("📖 Read Full Story", callback_data=f"news:full:{item.item_id}"))
    if item.extra_images:
        reader_row.append(
            InlineKeyboardButton(
                f"🖼️ More Photos ({len(item.extra_images)})",
                callback_data=f"news:photos:{item.item_id}",
            )
        )
    if reader_row:
        rows.append(reader_row)
    rows.append([InlineKeyboardButton("📰 Browse Picture News", callback_data="menu:news")])
    return InlineKeyboardMarkup(rows)


def format_welcome_message() -> str:
    return (
        "⚽ <b>Welcome to FC Mobile Info Bot!</b>\n\n"
        "You are now subscribed to automatic alerts for:\n"
        "• 🖼️ <b>Picture News, Patch Notes &amp; Live Events</b> (read right in Telegram)\n"
        "• 🎁 <b>Active Redeem Codes &amp; Free Rewards</b>\n"
        "• ⏰ <b>Daily &amp; Weekly Reset + Event Countdown Reminders</b>\n\n"
        "Use the buttons below or type /help to see all commands."
    )


def format_help_message() -> str:
    return (
        "⚽ <b>FC Mobile Bot Commands</b>\n\n"
        "🖼️ /news — Browse FC Mobile picture news right inside Telegram\n"
        "🎁 /codes — Active FC Mobile redeem codes (tap to copy)\n"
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
    """Format a Telegram photo caption (<= 1024 chars) readable in-app with no external website required."""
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

    footer_hint = "\n\n<i>Tap 📖 Read Full Story below to read everything here.</i>"
    # Reserve budget for header, footer, and HTML escaping expansion
    available_plain = max(120, CAPTION_MAX_CHARS - len(header) - len(footer_hint) - 60)
    preview, has_more = _extract_caption_preview(item, available_plain)

    parts = [header]
    if preview:
        escaped_preview = esc(preview)
        # Double-check rendered HTML length stays strictly within Telegram's 1024-char caption limit
        max_escaped = CAPTION_MAX_CHARS - len(header) - (len(footer_hint) if has_more else 0) - 8
        if len(escaped_preview) > max_escaped:
            # Trim plain text further and re-escape cleanly
            ratio = max_escaped / max(1, len(escaped_preview))
            preview = _truncate_text(preview, max(80, int(len(preview) * ratio) - 10))
            escaped_preview = esc(preview)
        parts.append(escaped_preview)

    caption = "\n\n".join(parts)
    if has_more and item.body and len(caption) + len(footer_hint) <= 1020:
        caption += footer_hint
    return caption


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
            "🖼️ <b>FC Mobile Picture News</b>\n\n"
            "No articles cached yet. Tap <b>Check Now</b> or run /refresh to fetch the latest updates."
        )
    lines = ["📰 <b>Latest FC Mobile News, Patch Notes &amp; Events</b>\n"]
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
            "🎁 <b>Active FC Mobile Redeem Codes</b>\n\n"
            "No active redeem codes found right now. I'll notify you as soon as a new code drops!\n"
            "Tip: If you catch a livestream code first, add it with <code>/addcode CODE Reward</code>.\n\n"
            f'🔗 Official site: <a href="{OFFICIAL_REDEEM_URL}">redeem.fcm.ea.com</a>'
        )
    lines = [
        "🎁 <b>Active FC Mobile Redeem Codes</b>",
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
