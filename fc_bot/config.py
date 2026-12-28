from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


def _optional_int_env(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


def _list_env(name: str) -> list[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    poll_interval_minutes: int = 15
    code_poll_interval_minutes: int = 10
    player_poll_interval_minutes: int = 30
    reset_utc_hour: int = 1
    reset_utc_minute: int = 0
    weekly_reset_weekday: int = 3  # 0=Mon .. 3=Thu .. 6=Sun
    reset_reminder_before_minutes: int = 30
    db_path: Path = Path("data/fc_bot.db")
    extra_rss_feeds: list[str] = field(default_factory=list)
    default_chat_id: int | None = None
    health_port: int | None = None
    max_redeem_codes: int = 2
    max_picture_news: int = 2
    news_language: str = "ru"

    @classmethod
    def from_env(cls, env_file: str | Path | None = None) -> "Settings":
        if env_file is not None:
            load_dotenv(env_file)
        else:
            load_dotenv()

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token or token == "your_bot_token_here":
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is not configured. Copy .env.example to .env and add your BotFather token."
            )

        poll_minutes = max(1, _int_env("POLL_INTERVAL_MINUTES", 15))
        code_poll_minutes = max(1, _int_env("CODE_POLL_INTERVAL_MINUTES", 10))
        player_poll_minutes = max(1, _int_env("PLAYER_POLL_INTERVAL_MINUTES", 30))
        reset_hour = _int_env("RESET_UTC_HOUR", 1)
        reset_minute = _int_env("RESET_UTC_MINUTE", 0)
        weekly_weekday = _int_env("WEEKLY_RESET_WEEKDAY", 3)
        reminder_before = max(0, _int_env("RESET_REMINDER_BEFORE_MINUTES", 30))
        max_redeem_codes = max(1, _int_env("MAX_REDEEM_CODES", 2))
        max_picture_news = max(1, _int_env("MAX_PICTURE_NEWS", 2))
        news_language = (os.getenv("NEWS_LANGUAGE", "ru").strip().lower() or "ru")

        if not (0 <= reset_hour <= 23):
            raise ValueError(f"RESET_UTC_HOUR must be 0-23, got {reset_hour}")
        if not (0 <= reset_minute <= 59):
            raise ValueError(f"RESET_UTC_MINUTE must be 0-59, got {reset_minute}")
        if not (0 <= weekly_weekday <= 6):
            raise ValueError(f"WEEKLY_RESET_WEEKDAY must be 0-6 (0=Mon), got {weekly_weekday}")

        return cls(
            telegram_bot_token=token,
            poll_interval_minutes=poll_minutes,
            code_poll_interval_minutes=code_poll_minutes,
            player_poll_interval_minutes=player_poll_minutes,
            reset_utc_hour=reset_hour,
            reset_utc_minute=reset_minute,
            weekly_reset_weekday=weekly_weekday,
            reset_reminder_before_minutes=reminder_before,
            db_path=Path(os.getenv("DB_PATH", "data/fc_bot.db")),
            extra_rss_feeds=_list_env("EXTRA_RSS_FEEDS"),
            default_chat_id=_optional_int_env("DEFAULT_CHAT_ID"),
            health_port=_optional_int_env("PORT") or _optional_int_env("HEALTH_PORT"),
            max_redeem_codes=max_redeem_codes,
            max_picture_news=max_picture_news,
            news_language=news_language,
        )
