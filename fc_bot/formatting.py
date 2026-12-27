from __future__ import annotations

import html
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
OFFICIAL_NEWS_URL = "https://www.ea.com/games/ea-sports-fc/fc-mobile/news"

CATEGORY_EMOJI = {
    "Patch Notes": "🛠️",
    "Live Event": "🏆",
    "Official News": "📰",
    "Community News": "📣",
}


def esc(text: str) -> str:
    return html.escape(text or "")


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📰 Latest News", callback_data="menu:news"),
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


def format_welcome_message() -> str:
    return (
        "⚽ <b>Welcome to FC Mobile Info Bot!</b>\n\n"
        "You are now subscribed to automatic alerts for:\n"
        "• 📰 <b>Official News, Patch Notes &amp; Live Events</b>\n"
        "• 🎁 <b>Active Redeem Codes &amp; Free Rewards</b>\n"
        "• ⏰ <b>Daily &amp; Weekly Reset + Event Countdown Reminders</b>\n\n"
        "Use the buttons below or type /help to see all commands."
    )


def format_help_message() -> str:
    return (
        "⚽ <b>FC Mobile Bot Commands</b>\n\n"
        "📰 /news — Latest official news, patch notes &amp; events\n"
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


def format_news_alert(item: NewsItem) -> str:
    emoji = CATEGORY_EMOJI.get(item.category, "📰")
    lines = [
        f"{emoji} <b>FC Mobile {esc(item.category)}</b>",
        f"<b>{esc(item.title)}</b>",
    ]
    if item.summary:
        trimmed = item.summary.strip()
        if len(trimmed) > 240:
            trimmed = trimmed[:237].rstrip() + "..."
        lines.append(f"\n{esc(trimmed)}")
    meta_parts = [f"Source: {esc(item.source)}"]
    if item.published_at:
        meta_parts.append(esc(item.published_at))
    lines.append(f"\n<i>{' • '.join(meta_parts)}</i>")
    lines.append(f'🔗 <a href="{esc(item.url)}">Read full article</a>')
    return "\n".join(lines)


def format_news_digest(items: list[NewsItem]) -> str:
    if not items:
        return (
            "📰 <b>FC Mobile News &amp; Events</b>\n\n"
            "No articles cached yet. Tap <b>Check Now</b> or run /refresh to fetch the latest updates.\n"
            f'🔗 <a href="{OFFICIAL_NEWS_URL}">Official EA News Hub</a>'
        )
    lines = ["📰 <b>Latest FC Mobile News, Patch Notes &amp; Events</b>\n"]
    for item in items:
        emoji = CATEGORY_EMOJI.get(item.category, "📰")
        date_suffix = f" ({esc(item.published_at)})" if item.published_at else ""
        lines.append(
            f'{emoji} <b>[{esc(item.category)}]</b> <a href="{esc(item.url)}">{esc(item.title)}</a>'
            f"\n    <i>{esc(item.source)}{date_suffix}</i>"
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
