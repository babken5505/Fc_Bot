from __future__ import annotations

import logging
from datetime import datetime, time, timedelta, timezone

import httpx
from telegram import BotCommand, InputMediaPhoto, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, TelegramError, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)
from telegram.request import HTTPXRequest

from fc_bot.config import Settings
from fc_bot.fetchers import CodesFetcher, NewsFetcher, PlayersFetcher, Top10Fetcher, normalize_top10_position
from fc_bot.fetchers.http_client import build_async_client
from fc_bot.health import HealthServer
from fc_bot.formatting import (
    esc,
    format_codes_list,
    format_events_list,
    format_help_message,
    format_new_codes_alert,
    format_news_alert,
    format_news_card_caption,
    format_news_digest,
    format_news_full_article,
    format_player_card_caption,
    format_player_full_stats,
    format_players_shard_list,
    format_reset_status,
    format_top10_card_caption,
    format_top10_grid_caption,
    format_top10_list,
    format_welcome_message,
    main_menu_keyboard,
    news_alert_keyboard,
    news_browser_keyboard,
    player_alert_keyboard,
    players_browser_keyboard,
    redeem_keyboard,
    settings_keyboard,
    top10_card_keyboard,
    top10_list_keyboard,
)
from fc_bot.models import NewsItem, PlayerCard, RedeemCode, TopPlayerEntry
from fc_bot.schedule_utils import WEEKDAY_NAMES, format_timedelta, parse_event_time_utc
from fc_bot.storage import Storage
from fc_bot.top10_image import Top10GridRenderer

logger = logging.getLogger(__name__)


class FCMobileBot:
    """Telegram bot delivering EA Sports FC Mobile news, redeem codes, and reset/event reminders."""

    def __init__(
        self,
        settings: Settings,
        storage: Storage | None = None,
        news_fetcher: NewsFetcher | None = None,
        codes_fetcher: CodesFetcher | None = None,
        players_fetcher: PlayersFetcher | None = None,
        top10_fetcher: Top10Fetcher | None = None,
        top10_renderer: Top10GridRenderer | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage or Storage(settings.db_path)
        prefer_russian = settings.news_language.lower().startswith("ru")
        self.news_fetcher = news_fetcher or NewsFetcher(
            extra_rss_feeds=settings.extra_rss_feeds,
            enrich_limit=max(4, settings.max_picture_news * 2),
            prefer_russian=prefer_russian,
        )
        self.codes_fetcher = codes_fetcher or CodesFetcher()
        self.players_fetcher = players_fetcher or PlayersFetcher()
        self.top10_fetcher = top10_fetcher or Top10Fetcher()
        cache_dir = None if str(settings.db_path) == ":memory:" else (settings.db_path.parent / "top10_cache")
        self.top10_renderer = top10_renderer or Top10GridRenderer(cache_dir=cache_dir)
        self._health_server: HealthServer | None = None

        if settings.default_chat_id is not None:
            self.storage.upsert_subscriber(settings.default_chat_id)

    @staticmethod
    def _build_telegram_request(*, read_timeout: float = 20.0) -> HTTPXRequest:
        """Build an IPv4-forced HTTPXRequest with retries to avoid Railway IPv6 ConnectTimeout issues."""
        transport = httpx.AsyncHTTPTransport(
            local_address="0.0.0.0",
            retries=2,
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=20, keepalive_expiry=30.0),
        )
        return HTTPXRequest(
            connection_pool_size=64,
            connect_timeout=15.0,
            read_timeout=read_timeout,
            write_timeout=20.0,
            pool_timeout=10.0,
            media_write_timeout=30.0,
            httpx_kwargs={"transport": transport},
        )

    def build_application(self) -> Application:
        app = (
            Application.builder()
            .token(self.settings.telegram_bot_token)
            .request(self._build_telegram_request(read_timeout=20.0))
            .get_updates_request(self._build_telegram_request(read_timeout=35.0))
            .post_init(self._post_init)
            .post_shutdown(self._post_shutdown)
            .build()
        )

        # Command handlers
        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler("news", self.cmd_news))
        app.add_handler(CommandHandler("players", self.cmd_players))
        app.add_handler(CommandHandler("top10", self.cmd_top10))
        app.add_handler(CommandHandler("shards", self.cmd_shards))
        app.add_handler(CommandHandler("codes", self.cmd_codes))
        app.add_handler(CommandHandler("refresh", self.cmd_refresh))
        app.add_handler(CommandHandler("reset", self.cmd_reset))
        app.add_handler(CommandHandler("events", self.cmd_events))
        app.add_handler(CommandHandler("addevent", self.cmd_addevent))
        app.add_handler(CommandHandler("delevent", self.cmd_delevent))
        app.add_handler(CommandHandler("addcode", self.cmd_addcode))
        app.add_handler(CommandHandler("expirecode", self.cmd_expirecode))
        app.add_handler(CommandHandler("settings", self.cmd_settings))
        app.add_handler(CommandHandler("id", self.cmd_id))
        app.add_handler(CommandHandler("stop", self.cmd_stop))

        # Inline button callbacks
        app.add_handler(CallbackQueryHandler(self.on_callback))

        # Global error handler so transient Telegram network timeouts are logged cleanly
        app.add_error_handler(self._on_error)

        # Scheduled background jobs
        self._schedule_jobs(app)
        return app

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        err = context.error
        if isinstance(err, (TimedOut, NetworkError)):
            logger.warning("Transient Telegram network error: %s", err)
            return
        logger.error("Unhandled exception while handling update %s", update, exc_info=err)

    async def _post_init(self, app: Application) -> None:
        if self.settings.health_port is not None:
            self._health_server = HealthServer(port=self.settings.health_port)
            await self._health_server.start()

        await app.bot.set_my_commands(
            [
                BotCommand("start", "Subscribe & open main menu"),
                BotCommand("news", "Upcoming players & next-season changes (pictures)"),
                BotCommand("players", "Latest event 122-124 cards, shard costs & stats"),
                BotCommand("top10", "Top 10 Players by position (FC Mobile Forum)"),
                BotCommand("shards", "Full latest event 122-124 shard cost list"),
                BotCommand("codes", "Latest 2 active FC Mobile redeem codes"),
                BotCommand("reset", "Daily & weekly reset countdown timers"),
                BotCommand("events", "View tracked event countdowns"),
                BotCommand("addevent", "Track an event (Name | 3d 5h)"),
                BotCommand("addcode", "Save a new redeem code"),
                BotCommand("refresh", "Check all sources for updates right now"),
                BotCommand("settings", "Customize push alert preferences"),
                BotCommand("id", "Show your Telegram Chat ID (for cloud setup)"),
                BotCommand("help", "Show all commands"),
                BotCommand("stop", "Unsubscribe from push alerts"),
            ]
        )
        logger.info("Bot commands registered with Telegram.")

    async def _post_shutdown(self, app: Application) -> None:
        if self._health_server is not None:
            await self._health_server.stop()
            self._health_server = None

    def _schedule_jobs(self, app: Application) -> None:
        jq = app.job_queue
        if jq is None:
            logger.warning("JobQueue is unavailable; automatic alerts will not run.")
            return

        # Poll news every POLL_INTERVAL_MINUTES (first run after 5s)
        jq.run_repeating(
            self.job_poll_news,
            interval=self.settings.poll_interval_minutes * 60,
            first=5,
            name="poll_news",
        )

        # Poll redeem codes every CODE_POLL_INTERVAL_MINUTES (first run after 10s)
        jq.run_repeating(
            self.job_poll_codes,
            interval=self.settings.code_poll_interval_minutes * 60,
            first=10,
            name="poll_codes",
        )

        # Poll RenderZ new players every PLAYER_POLL_INTERVAL_MINUTES (first run after 15s)
        jq.run_repeating(
            self.job_poll_players,
            interval=self.settings.player_poll_interval_minutes * 60,
            first=15,
            name="poll_players",
        )

        # Refresh FC Mobile Forum Top 10 Players periodically (first run after 25s)
        jq.run_repeating(
            self.job_poll_top10,
            interval=max(30, self.settings.player_poll_interval_minutes) * 60,
            first=25,
            name="poll_top10",
        )

        # Check custom event countdown thresholds every minute
        jq.run_repeating(
            self.job_check_events,
            interval=60,
            first=20,
            name="check_events",
        )

        # Daily / Weekly Reset alert at exact UTC reset time
        reset_time = time(
            hour=self.settings.reset_utc_hour,
            minute=self.settings.reset_utc_minute,
            tzinfo=timezone.utc,
        )
        jq.run_daily(self.job_reset_now, time=reset_time, name="daily_reset_now")

        # Heads-up reminder before reset (if configured > 0)
        if self.settings.reset_reminder_before_minutes > 0:
            dummy_dt = datetime(
                2026, 1, 1, self.settings.reset_utc_hour, self.settings.reset_utc_minute, tzinfo=timezone.utc
            ) - timedelta(minutes=self.settings.reset_reminder_before_minutes)
            pre_reset_time = time(hour=dummy_dt.hour, minute=dummy_dt.minute, tzinfo=timezone.utc)
            jq.run_daily(self.job_pre_reset_reminder, time=pre_reset_time, name="pre_reset_reminder")

        logger.info(
            "Scheduled jobs: news every %dm, codes every %dm, daily reset at %02d:%02d UTC",
            self.settings.poll_interval_minutes,
            self.settings.code_poll_interval_minutes,
            self.settings.reset_utc_hour,
            self.settings.reset_utc_minute,
        )

    # --- Safe send & picture news helpers ---

    async def _download_image_bytes(self, url: str) -> bytes | None:
        if not url:
            return None
        try:
            async with build_async_client(timeout_seconds=12.0) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                content_type = (resp.headers.get("content-type") or "").lower()
                if content_type and not content_type.startswith("image/"):
                    return None
                if resp.content and len(resp.content) <= 10 * 1024 * 1024:
                    return resp.content
        except Exception as exc:
            logger.debug("Image download fallback failed for %s: %s", url, exc)
        return None

    async def _safe_send(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        text: str,
        *,
        reply_markup=None,
        disable_web_page_preview: bool = True,
    ) -> None:
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
        except Forbidden:
            logger.info("Chat %s blocked the bot; removing subscriber.", chat_id)
            self.storage.remove_subscriber(chat_id)
        except TelegramError as exc:
            logger.warning("Failed to send message to chat %s: %s", chat_id, exc)

    async def _safe_send_news_item(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        item: NewsItem,
        *,
        caption: str | None = None,
        reply_markup=None,
    ) -> None:
        text = caption if caption is not None else format_news_alert(item)
        if item.image_url:
            try:
                await context.bot.send_photo(
                    chat_id=chat_id,
                    photo=item.image_url,
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
                return
            except Forbidden:
                logger.info("Chat %s blocked the bot; removing subscriber.", chat_id)
                self.storage.remove_subscriber(chat_id)
                return
            except TelegramError as exc:
                logger.debug("send_photo by URL failed for %s (%s); trying direct upload.", item.image_url, exc)
                img_bytes = await self._download_image_bytes(item.image_url)
                if img_bytes is not None:
                    try:
                        await context.bot.send_photo(
                            chat_id=chat_id,
                            photo=img_bytes,
                            caption=text,
                            parse_mode=ParseMode.HTML,
                            reply_markup=reply_markup,
                        )
                        return
                    except Forbidden:
                        self.storage.remove_subscriber(chat_id)
                        return
                    except TelegramError as upload_exc:
                        logger.warning("send_photo upload failed for chat %s: %s", chat_id, upload_exc)

        await self._safe_send(context, chat_id, text, reply_markup=reply_markup, disable_web_page_preview=True)

    def _select_balanced_picture_news(self, limit: int) -> list[NewsItem]:
        """Return newest picture news across Upcoming Players + Season Changes (at least 1 of each when available)."""
        allowed = ("Upcoming Players", "Season Changes")
        if limit <= 1:
            return self.storage.get_recent_news(limit=limit, with_image_only=True, categories=allowed)

        selected: list[NewsItem] = []
        seen_ids: set[str] = set()
        for cat in allowed:
            top_cat = self.storage.get_recent_news(limit=1, with_image_only=True, category=cat)
            for it in top_cat:
                if it.item_id not in seen_ids:
                    seen_ids.add(it.item_id)
                    selected.append(it)

        if len(selected) < limit:
            more = self.storage.get_recent_news(limit=limit * 2, with_image_only=True, categories=allowed)
            for it in more:
                if it.item_id not in seen_ids:
                    seen_ids.add(it.item_id)
                    selected.append(it)
                    if len(selected) >= limit:
                        break

        selected.sort(key=lambda it: it.published_at or "", reverse=True)
        return selected[:limit]

    async def _load_picture_news(self, limit: int | None = None, *, force_refresh: bool = False) -> list[NewsItem]:
        lim = limit if limit is not None else self.settings.max_picture_news
        items: list[NewsItem] = []
        if not force_refresh:
            items = self._select_balanced_picture_news(lim)
        if force_refresh or not items:
            fetched = await self.news_fetcher.fetch_all()
            if fetched:
                self.storage.record_news(fetched)
                self.storage.set_meta("news_seeded", "1")
            items = self._select_balanced_picture_news(lim)
        return items

    async def _send_news_browser_card(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        items: list[NewsItem],
        index: int = 0,
    ) -> None:
        if not items:
            await self._safe_send(
                context,
                chat_id,
                format_news_digest([]),
                reply_markup=main_menu_keyboard(),
            )
            return
        idx = index % len(items)
        item = items[idx]
        caption = format_news_card_caption(item, index=idx, total=len(items))
        kb = news_browser_keyboard(item, index=idx, total=len(items))
        await self._safe_send_news_item(context, chat_id, item, caption=caption, reply_markup=kb)

    async def _edit_news_browser_card(
        self,
        query,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        items: list[NewsItem],
        index: int = 0,
    ) -> None:
        if not items:
            await self._safe_send(context, chat_id, format_news_digest([]), reply_markup=main_menu_keyboard())
            return
        idx = index % len(items)
        item = items[idx]
        caption = format_news_card_caption(item, index=idx, total=len(items))
        kb = news_browser_keyboard(item, index=idx, total=len(items))

        if item.image_url and query.message and query.message.photo:
            try:
                await query.edit_message_media(
                    media=InputMediaPhoto(media=item.image_url, caption=caption, parse_mode=ParseMode.HTML),
                    reply_markup=kb,
                )
                return
            except BadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return
                logger.debug("edit_message_media URL failed (%s); trying direct bytes.", exc)
                img_bytes = await self._download_image_bytes(item.image_url)
                if img_bytes is not None:
                    try:
                        await query.edit_message_media(
                            media=InputMediaPhoto(media=img_bytes, caption=caption, parse_mode=ParseMode.HTML),
                            reply_markup=kb,
                        )
                        return
                    except TelegramError as upload_exc:
                        logger.warning("edit_message_media upload failed: %s", upload_exc)
            except TelegramError as exc:
                logger.warning("edit_message_media failed: %s", exc)

        await self._send_news_browser_card(context, chat_id, items, index=idx)

    async def _send_extra_photos(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        item: NewsItem,
    ) -> None:
        if not item.extra_images:
            await self._safe_send(context, chat_id, "No extra photos available for this story.")
            return
        urls = list(item.extra_images[:10])
        media_group = [
            InputMediaPhoto(
                media=url,
                caption=f"🖼️ <b>{esc(item.title)}</b> ({len(urls)} photos)" if idx == 0 else None,
                parse_mode=ParseMode.HTML if idx == 0 else None,
            )
            for idx, url in enumerate(urls)
        ]
        try:
            await context.bot.send_media_group(chat_id=chat_id, media=media_group)
            return
        except TelegramError as exc:
            logger.debug("send_media_group URL failed (%s); trying direct upload.", exc)

        uploaded: list[InputMediaPhoto] = []
        for idx, url in enumerate(urls):
            raw = await self._download_image_bytes(url)
            if raw is None:
                continue
            uploaded.append(
                InputMediaPhoto(
                    media=raw,
                    caption=f"🖼️ <b>{esc(item.title)}</b>" if not uploaded else None,
                    parse_mode=ParseMode.HTML if not uploaded else None,
                )
            )
        if uploaded:
            try:
                await context.bot.send_media_group(chat_id=chat_id, media=uploaded)
                return
            except TelegramError as exc:
                logger.warning("send_media_group upload failed: %s", exc)
        await self._safe_send(context, chat_id, "⚠️ Could not load extra photos right now.")

    # --- RenderZ New Players helpers ---

    async def _safe_send_player_card(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        player: PlayerCard,
        *,
        caption: str | None = None,
        reply_markup=None,
    ) -> None:
        text = caption if caption is not None else format_player_card_caption(player)
        if player.image_url:
            try:
                await context.bot.send_photo(
                    chat_id=chat_id,
                    photo=player.image_url,
                    caption=text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
                return
            except Forbidden:
                logger.info("Chat %s blocked the bot; removing subscriber.", chat_id)
                self.storage.remove_subscriber(chat_id)
                return
            except TelegramError as exc:
                logger.debug("Player send_photo by URL failed for %s (%s); trying direct upload.", player.image_url, exc)
                img_bytes = await self._download_image_bytes(player.image_url)
                if img_bytes is not None:
                    try:
                        await context.bot.send_photo(
                            chat_id=chat_id,
                            photo=img_bytes,
                            caption=text,
                            parse_mode=ParseMode.HTML,
                            reply_markup=reply_markup,
                        )
                        return
                    except Forbidden:
                        self.storage.remove_subscriber(chat_id)
                        return
                    except TelegramError as upload_exc:
                        logger.warning("Player send_photo upload failed for chat %s: %s", chat_id, upload_exc)

        await self._safe_send(context, chat_id, text, reply_markup=reply_markup, disable_web_page_preview=True)

    @staticmethod
    def _normalize_player_section(section: str) -> str:
        low = (section or "").strip().lower()
        if low in {"top", "ovr", "best", "promo", "icons"}:
            return "top"
        if low in {"latest", "new", "drops"}:
            return "latest"
        return "event"

    @staticmethod
    def _section_default_limit(section: str) -> int:
        if section == "event":
            return 100
        if section == "top":
            return 60
        return 30

    async def _load_players(
        self,
        section: str = "event",
        limit: int | None = None,
        *,
        force_refresh: bool = False,
    ) -> list[PlayerCard]:
        sec = self._normalize_player_section(section)
        lim = limit if limit is not None else self._section_default_limit(sec)
        players: list[PlayerCard] = []
        if not force_refresh:
            players = self.storage.list_players(section=sec, limit=lim)
        if force_refresh or not players:
            fetched = await self.players_fetcher.fetch_all()
            if fetched:
                self.storage.record_players(fetched)
                self.storage.set_meta("players_seeded", "1")
            players = self.storage.list_players(section=sec, limit=lim)
            if not players:
                for fallback_sec in ("event", "top", "latest"):
                    if fallback_sec == sec:
                        continue
                    players = self.storage.list_players(section=fallback_sec, limit=lim)
                    if players:
                        break
        return players

    async def _send_players_shard_list(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        players: list[PlayerCard],
        *,
        section: str = "event",
    ) -> None:
        chunks = format_players_shard_list(players, section=section)
        for idx, chunk in enumerate(chunks):
            kb = main_menu_keyboard() if idx == len(chunks) - 1 else None
            await self._safe_send(context, chat_id, chunk, reply_markup=kb)

    async def _send_players_browser_card(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        players: list[PlayerCard],
        *,
        section: str = "latest",
        index: int = 0,
    ) -> None:
        if not players:
            await self._safe_send(
                context,
                chat_id,
                "⚽ <b>New Players (RenderZ)</b>\n\nNo players fetched yet. Tap <b>Check Now</b> or run /refresh.",
                reply_markup=main_menu_keyboard(),
            )
            return
        idx = index % len(players)
        player = players[idx]
        caption = format_player_card_caption(player, section=section, index=idx, total=len(players))
        kb = players_browser_keyboard(player, section=section, index=idx, total=len(players))
        await self._safe_send_player_card(context, chat_id, player, caption=caption, reply_markup=kb)

    async def _edit_players_browser_card(
        self,
        query,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        players: list[PlayerCard],
        *,
        section: str = "latest",
        index: int = 0,
    ) -> None:
        if not players:
            await self._send_players_browser_card(context, chat_id, [], section=section)
            return
        idx = index % len(players)
        player = players[idx]
        caption = format_player_card_caption(player, section=section, index=idx, total=len(players))
        kb = players_browser_keyboard(player, section=section, index=idx, total=len(players))

        if player.image_url and query.message and query.message.photo:
            try:
                await query.edit_message_media(
                    media=InputMediaPhoto(media=player.image_url, caption=caption, parse_mode=ParseMode.HTML),
                    reply_markup=kb,
                )
                return
            except BadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return
                logger.debug("Player edit_message_media URL failed (%s); trying direct bytes.", exc)
                img_bytes = await self._download_image_bytes(player.image_url)
                if img_bytes is not None:
                    try:
                        await query.edit_message_media(
                            media=InputMediaPhoto(media=img_bytes, caption=caption, parse_mode=ParseMode.HTML),
                            reply_markup=kb,
                        )
                        return
                    except TelegramError as upload_exc:
                        logger.warning("Player edit_message_media upload failed: %s", upload_exc)
            except TelegramError as exc:
                logger.warning("Player edit_message_media failed: %s", exc)

        await self._send_players_browser_card(context, chat_id, players, section=section, index=idx)

    # --- FC Mobile Forum Top 10 Players helpers ---

    async def _load_top10(
        self,
        position: str = "ST",
        *,
        force_refresh: bool = False,
    ) -> list[TopPlayerEntry]:
        pos = normalize_top10_position(position)
        entries: list[TopPlayerEntry] = []
        if not force_refresh:
            entries = self.storage.list_top10_players(pos, limit=10)
        if force_refresh or not entries:
            fetched = await self.top10_fetcher.fetch_position(pos, limit=10)
            if fetched:
                self.storage.record_top10_players(fetched)
            entries = self.storage.list_top10_players(pos, limit=10)
        return entries

    async def _safe_send_top10_card(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        entry: TopPlayerEntry,
        *,
        caption: str,
        reply_markup=None,
    ) -> None:
        candidate_urls = [u for u in (entry.image_url, entry.render_url) if u]
        for url in candidate_urls:
            try:
                await context.bot.send_photo(
                    chat_id=chat_id,
                    photo=url,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
                return
            except Forbidden:
                logger.info("Chat %s blocked the bot; removing subscriber.", chat_id)
                self.storage.remove_subscriber(chat_id)
                return
            except TelegramError as exc:
                logger.debug("Top10 send_photo by URL failed for %s (%s); trying direct upload.", url, exc)
                img_bytes = await self._download_image_bytes(url)
                if img_bytes is not None:
                    try:
                        await context.bot.send_photo(
                            chat_id=chat_id,
                            photo=img_bytes,
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                            reply_markup=reply_markup,
                        )
                        return
                    except Forbidden:
                        self.storage.remove_subscriber(chat_id)
                        return
                    except TelegramError as upload_exc:
                        logger.warning("Top10 send_photo upload failed for chat %s: %s", chat_id, upload_exc)

        await self._safe_send(context, chat_id, caption, reply_markup=reply_markup, disable_web_page_preview=True)

    async def _send_top10_card(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        position: str,
        entries: list[TopPlayerEntry],
        *,
        index: int = 0,
    ) -> None:
        pos = normalize_top10_position(position)
        if not entries:
            await self._safe_send(
                context,
                chat_id,
                format_top10_list(pos, []),
                reply_markup=top10_list_keyboard(pos),
            )
            return
        idx = index % len(entries)
        entry = entries[idx]
        caption = format_top10_card_caption(entry, index=idx, total=len(entries))
        kb = top10_card_keyboard(entry, index=idx, total=len(entries))
        await self._safe_send_top10_card(context, chat_id, entry, caption=caption, reply_markup=kb)

    async def _edit_top10_card(
        self,
        query,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        position: str,
        entries: list[TopPlayerEntry],
        *,
        index: int = 0,
    ) -> None:
        pos = normalize_top10_position(position)
        if not entries:
            await self._send_top10_card(context, chat_id, pos, [], index=0)
            return
        idx = index % len(entries)
        entry = entries[idx]
        caption = format_top10_card_caption(entry, index=idx, total=len(entries))
        kb = top10_card_keyboard(entry, index=idx, total=len(entries))

        candidate_urls = [u for u in (entry.image_url, entry.render_url) if u]
        if candidate_urls and query.message and query.message.photo:
            for url in candidate_urls:
                try:
                    await query.edit_message_media(
                        media=InputMediaPhoto(media=url, caption=caption, parse_mode=ParseMode.HTML),
                        reply_markup=kb,
                    )
                    return
                except BadRequest as exc:
                    if "message is not modified" in str(exc).lower():
                        return
                    logger.debug("Top10 edit_message_media URL failed (%s); trying direct bytes.", exc)
                    img_bytes = await self._download_image_bytes(url)
                    if img_bytes is not None:
                        try:
                            await query.edit_message_media(
                                media=InputMediaPhoto(media=img_bytes, caption=caption, parse_mode=ParseMode.HTML),
                                reply_markup=kb,
                            )
                            return
                        except TelegramError as upload_exc:
                            logger.warning("Top10 edit_message_media upload failed: %s", upload_exc)
                except TelegramError as exc:
                    logger.warning("Top10 edit_message_media failed: %s", exc)

        await self._send_top10_card(context, chat_id, pos, entries, index=idx)

    async def _send_top10_grid(
        self,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        position: str,
        entries: list[TopPlayerEntry],
        *,
        force_render: bool = False,
    ) -> None:
        pos = normalize_top10_position(position)
        kb = top10_list_keyboard(pos)
        if not entries:
            await self._safe_send(context, chat_id, format_top10_list(pos, []), reply_markup=kb)
            return

        grid_bytes = await self.top10_renderer.render(pos, entries, force_refresh=force_render)
        if grid_bytes:
            caption = format_top10_grid_caption(pos, entries)
            try:
                await context.bot.send_photo(
                    chat_id=chat_id,
                    photo=grid_bytes,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
                return
            except Forbidden:
                logger.info("Chat %s blocked the bot; removing subscriber.", chat_id)
                self.storage.remove_subscriber(chat_id)
                return
            except TelegramError as exc:
                logger.warning("Top10 grid send_photo failed for chat %s: %s", chat_id, exc)

        await self._safe_send(context, chat_id, format_top10_list(pos, entries), reply_markup=kb)

    async def _edit_or_send_top10_grid(
        self,
        query,
        context: ContextTypes.DEFAULT_TYPE,
        chat_id: int,
        position: str,
        entries: list[TopPlayerEntry],
        *,
        force_render: bool = False,
    ) -> None:
        pos = normalize_top10_position(position)
        kb = top10_list_keyboard(pos)
        if not entries:
            await self._safe_send(context, chat_id, format_top10_list(pos, []), reply_markup=kb)
            return

        grid_bytes = await self.top10_renderer.render(pos, entries, force_refresh=force_render)
        if grid_bytes and query.message and query.message.photo:
            caption = format_top10_grid_caption(pos, entries)
            try:
                await query.edit_message_media(
                    media=InputMediaPhoto(media=grid_bytes, caption=caption, parse_mode=ParseMode.HTML),
                    reply_markup=kb,
                )
                return
            except BadRequest as exc:
                if "message is not modified" in str(exc).lower():
                    return
                logger.warning("Top10 grid edit_message_media failed: %s", exc)
            except TelegramError as exc:
                logger.warning("Top10 grid edit_message_media failed: %s", exc)

        if grid_bytes:
            await self._send_top10_grid(context, chat_id, pos, entries, force_render=False)
            return

        await self._safe_send(context, chat_id, format_top10_list(pos, entries), reply_markup=kb)

    # --- Background jobs ---

    async def job_poll_news(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        items = await self.news_fetcher.fetch_all()
        if not items:
            return
        new_items = self.storage.record_news(items)
        seeded = self.storage.get_meta("news_seeded") == "1"
        if not seeded:
            self.storage.set_meta("news_seeded", "1")
            logger.info("Initial news seed stored %d items (no push alerts sent).", len(new_items))
            return
        if not new_items:
            return

        subscribers = self.storage.list_subscribers(news_only=True)
        if not subscribers:
            return

        # Cap burst size to the configured latest picture news limit (default 2)
        for item in new_items[: self.settings.max_picture_news]:
            caption = format_news_alert(item)
            kb = news_alert_keyboard(item)
            for sub in subscribers:
                await self._safe_send_news_item(
                    context,
                    sub.chat_id,
                    item,
                    caption=caption,
                    reply_markup=kb,
                )

    async def job_poll_codes(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        codes = await self.codes_fetcher.fetch_all()
        if not codes:
            return
        new_codes = self.storage.record_codes(codes, refresh_ranks=True)
        seeded = self.storage.get_meta("codes_seeded") == "1"
        if not seeded:
            self.storage.set_meta("codes_seeded", "1")
            logger.info("Initial redeem codes seed stored %d active codes.", len(new_codes))
            return
        if not new_codes:
            return

        max_codes = self.settings.max_redeem_codes
        latest_code_set = {c.code.strip().upper() for c in codes[:max_codes]}
        alert_codes = [c for c in new_codes if c.code in latest_code_set][:max_codes]
        if not alert_codes:
            return

        subscribers = self.storage.list_subscribers(codes_only=True)
        if not subscribers:
            return

        text = format_new_codes_alert(alert_codes)
        kb = redeem_keyboard()
        for sub in subscribers:
            await self._safe_send(context, sub.chat_id, text, reply_markup=kb)

    async def job_poll_players(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        players = await self.players_fetcher.fetch_all()
        if not players:
            return
        new_players = self.storage.record_players(players)
        seeded = self.storage.get_meta("players_seeded") == "1"
        if not seeded:
            self.storage.set_meta("players_seeded", "1")
            logger.info("Initial RenderZ players seed stored %d players (no push alerts sent).", len(new_players))
            return
        if not new_players:
            return

        subscribers = self.storage.list_subscribers(players_only=True)
        if not subscribers:
            return

        # Prioritize highest OVR new drops and cap burst size
        highlighted = sorted(new_players, key=lambda p: p.ovr, reverse=True)[:5]
        for player in highlighted:
            caption = format_player_card_caption(player)
            kb = player_alert_keyboard(player)
            for sub in subscribers:
                await self._safe_send_player_card(
                    context,
                    sub.chat_id,
                    player,
                    caption=caption,
                    reply_markup=kb,
                )

    async def job_poll_top10(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        entries = await self.top10_fetcher.fetch_all()
        if not entries:
            return
        stored = self.storage.record_top10_players(entries)
        logger.info("Cached %d FC Mobile Forum Top 10 player rankings.", stored)

    async def job_pre_reset_reminder(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = datetime.now(timezone.utc)
        mins = self.settings.reset_reminder_before_minutes
        target_reset = now + timedelta(minutes=mins)
        is_weekly = target_reset.weekday() == self.settings.weekly_reset_weekday
        subscribers = self.storage.list_subscribers(resets_only=True)
        if not subscribers:
            return

        if is_weekly:
            text = (
                f"⏳ <b>FC Mobile WEEKLY Reset in {mins} minutes!</b>\n\n"
                "Finish your Daily &amp; Weekly Quests, League points, and any expiring event milestones before "
                f"<b>{self.settings.reset_utc_hour:02d}:{self.settings.reset_utc_minute:02d} UTC</b>!"
            )
        else:
            text = (
                f"⏳ <b>FC Mobile Daily Reset in {mins} minutes!</b>\n\n"
                "Last chance to claim daily login rewards, quests, and free packs before "
                f"<b>{self.settings.reset_utc_hour:02d}:{self.settings.reset_utc_minute:02d} UTC</b>!"
            )

        for sub in subscribers:
            await self._safe_send(context, sub.chat_id, text)

    async def job_reset_now(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = datetime.now(timezone.utc)
        is_weekly = now.weekday() == self.settings.weekly_reset_weekday
        subscribers = self.storage.list_subscribers(resets_only=True)
        if not subscribers:
            return

        if is_weekly:
            weekday = WEEKDAY_NAMES[self.settings.weekly_reset_weekday]
            text = (
                f"🔥 <b>FC Mobile {weekday} WEEKLY Reset is LIVE!</b>\n\n"
                "• New weekly events / chapters / store offers may be live\n"
                "• Daily &amp; Weekly Quests have refreshed\n"
                "• Check /news and /codes for any fresh drops!"
            )
        else:
            text = (
                "🌅 <b>FC Mobile Daily Reset is LIVE!</b>\n\n"
                "Daily quests, login rewards, and daily skill games have refreshed."
            )

        for sub in subscribers:
            await self._safe_send(context, sub.chat_id, text, reply_markup=main_menu_keyboard())

    async def job_check_events(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        now = datetime.now(timezone.utc)
        events = self.storage.list_events(include_ended=False)
        for ev in events:
            sub = self.storage.get_subscriber(ev.chat_id)
            if sub is not None and not sub.resets_enabled:
                continue

            remaining = ev.ends_at_utc - now
            rem_secs = remaining.total_seconds()

            if rem_secs <= 0 and not ev.notified_end:
                self.storage.mark_event_notified(ev.event_id, notified_end=True)
                await self._safe_send(
                    context,
                    ev.chat_id,
                    f"🏁 <b>Event Ended: {esc(ev.name)}</b>\nThe tracked event countdown has finished.",
                )
            elif 0 < rem_secs <= 3600 and not ev.notified_1h:
                self.storage.mark_event_notified(ev.event_id, notified_1h=True, notified_24h=True)
                await self._safe_send(
                    context,
                    ev.chat_id,
                    f"🚨 <b>1 Hour Left — {esc(ev.name)}!</b>\n"
                    f"Ends in <b>{format_timedelta(remaining)}</b>. Spend remaining tokens/shards now!",
                )
            elif 3600 < rem_secs <= 86400 and not ev.notified_24h:
                self.storage.mark_event_notified(ev.event_id, notified_24h=True)
                await self._safe_send(
                    context,
                    ev.chat_id,
                    f"⏰ <b>24 Hours Left — {esc(ev.name)}</b>\n"
                    f"Ends in <b>{format_timedelta(remaining)}</b> ({ev.ends_at_utc.strftime('%Y-%m-%d %H:%M UTC')}).",
                )

    # --- Command handlers ---

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        self.storage.upsert_subscriber(update.effective_chat.id)
        await update.message.reply_text(
            format_welcome_message(),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        await update.message.reply_text(
            format_help_message(),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
        )

    async def cmd_news(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        chat_id = update.effective_chat.id

        max_news = self.settings.max_picture_news
        if context.args:
            try:
                count = max(1, min(max_news, int(context.args[0])))
            except ValueError:
                count = None
            if count is not None:
                items = await self._load_picture_news(limit=count)
                if not items:
                    await update.message.reply_text(
                        format_news_digest([]),
                        parse_mode=ParseMode.HTML,
                        reply_markup=main_menu_keyboard(),
                    )
                    return
                for idx, item in enumerate(items):
                    caption = format_news_card_caption(item, index=idx, total=len(items))
                    await self._safe_send_news_item(
                        context,
                        chat_id,
                        item,
                        caption=caption,
                        reply_markup=news_alert_keyboard(item),
                    )
                return

        items = await self._load_picture_news(limit=max_news)
        await self._send_news_browser_card(context, chat_id, items, index=0)

    async def cmd_players(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        chat_id = update.effective_chat.id
        section = "event"
        count: int | None = None
        show_list = False

        if context.args:
            first = context.args[0].strip().lower()
            if first in {"list", "shards", "shard", "all"}:
                show_list = True
                if len(context.args) > 1:
                    section = self._normalize_player_section(context.args[1])
            elif first in {"event", "ww", "ww27", "latest_event"}:
                section = "event"
            elif first in {"top", "ovr", "best", "promo", "icons"}:
                section = "top"
            elif first in {"latest", "new", "drops"}:
                section = "latest"
            else:
                try:
                    count = max(1, min(10, int(first)))
                except ValueError:
                    pass

        players = await self._load_players(section=section)
        if show_list:
            await self._send_players_shard_list(context, chat_id, players, section=section)
            return

        if count is not None and players:
            subset = players[:count]
            for idx, player in enumerate(subset):
                caption = format_player_card_caption(player, section=section, index=idx, total=len(subset))
                await self._safe_send_player_card(
                    context,
                    chat_id,
                    player,
                    caption=caption,
                    reply_markup=player_alert_keyboard(player),
                )
            return

        await self._send_players_browser_card(context, chat_id, players, section=section, index=0)

    async def cmd_top10(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        chat_id = update.effective_chat.id
        position = "ST"
        show_cards = False
        show_text = False

        for arg in context.args or []:
            tok = arg.strip().lower()
            if tok in {"card", "cards", "photo", "photos"}:
                show_cards = True
            elif tok in {"text", "list"}:
                show_text = True
            else:
                position = normalize_top10_position(tok)

        entries = await self._load_top10(position)
        if show_cards:
            await self._send_top10_card(context, chat_id, position, entries, index=0)
            return
        if show_text:
            await update.message.reply_text(
                format_top10_list(position, entries),
                parse_mode=ParseMode.HTML,
                reply_markup=top10_list_keyboard(position),
            )
            return

        await self._send_top10_grid(context, chat_id, position, entries)

    async def cmd_shards(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        section = "event"
        if context.args:
            section = self._normalize_player_section(context.args[0])
        players = await self._load_players(section=section)
        await self._send_players_shard_list(context, update.effective_chat.id, players, section=section)

    async def cmd_codes(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        max_codes = self.settings.max_redeem_codes
        codes = self.storage.get_active_codes(limit=max_codes)
        if not codes:
            fetched = await self.codes_fetcher.fetch_all()
            if fetched:
                self.storage.record_codes(fetched, refresh_ranks=True)
                self.storage.set_meta("codes_seeded", "1")
                codes = self.storage.get_active_codes(limit=max_codes)

        await update.message.reply_text(
            format_codes_list(codes),
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
            reply_markup=redeem_keyboard(),
        )

    async def cmd_refresh(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        status_msg = await update.message.reply_text(
            "🔄 Checking Upcoming Next-Week Players News, RenderZ Players, Top 10 Rankings &amp; Redeem Code trackers...",
            parse_mode=ParseMode.HTML,
        )

        fetched_news = await self.news_fetcher.fetch_all()
        new_news = self.storage.record_news(fetched_news)
        if fetched_news:
            self.storage.set_meta("news_seeded", "1")

        fetched_players = await self.players_fetcher.fetch_all()
        new_players = self.storage.record_players(fetched_players)
        if fetched_players:
            self.storage.set_meta("players_seeded", "1")

        fetched_top10 = await self.top10_fetcher.fetch_all()
        if fetched_top10:
            self.storage.record_top10_players(fetched_top10)

        fetched_codes = await self.codes_fetcher.fetch_all()
        new_codes = self.storage.record_codes(fetched_codes, refresh_ranks=True)
        if fetched_codes:
            self.storage.set_meta("codes_seeded", "1")

        max_codes = self.settings.max_redeem_codes
        max_news = self.settings.max_picture_news
        latest_code_set = {c.code.strip().upper() for c in fetched_codes[:max_codes]}
        alert_codes = [c for c in new_codes if c.code in latest_code_set][:max_codes]

        summary_lines = [
            "✅ <b>Refresh Complete!</b>",
            f"• Upcoming players news checked: <b>{min(len(fetched_news), max_news)}</b> latest ({len(new_news[:max_news])} new)",
            f"• RenderZ players checked: <b>{len(fetched_players)}</b> found ({len(new_players)} new)",
            f"• Top 10 rankings (FC Mobile Forum): <b>{len(fetched_top10)}</b> players updated",
            f"• Redeem codes checked: <b>{min(len(fetched_codes), max_codes)}</b> latest ({len(alert_codes)} new)",
        ]
        await status_msg.edit_text(
            "\n".join(summary_lines),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
        )

        if alert_codes:
            await update.message.reply_text(
                format_new_codes_alert(alert_codes),
                parse_mode=ParseMode.HTML,
                reply_markup=redeem_keyboard(),
                disable_web_page_preview=True,
            )
        if new_news and update.effective_chat:
            for item in new_news[:max_news]:
                await self._safe_send_news_item(
                    context,
                    update.effective_chat.id,
                    item,
                    caption=format_news_alert(item),
                    reply_markup=news_alert_keyboard(item),
                )

    async def cmd_reset(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        events = self.storage.list_events(chat_id=update.effective_chat.id)
        text = format_reset_status(
            reset_hour=self.settings.reset_utc_hour,
            reset_minute=self.settings.reset_utc_minute,
            weekly_weekday=self.settings.weekly_reset_weekday,
            events=events,
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=main_menu_keyboard())

    async def cmd_events(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        events = self.storage.list_events(chat_id=update.effective_chat.id)
        await update.message.reply_text(
            format_events_list(events),
            parse_mode=ParseMode.HTML,
            reply_markup=main_menu_keyboard(),
        )

    async def cmd_addevent(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        self.storage.upsert_subscriber(update.effective_chat.id)
        raw = " ".join(context.args).strip()
        if "|" not in raw:
            await update.message.reply_text(
                "Usage:\n"
                "<code>/addevent Winter Wonders | 7d</code>\n"
                "or\n"
                "<code>/addevent TOTY Event | 2027-01-15 01:00</code> (UTC)",
                parse_mode=ParseMode.HTML,
            )
            return

        name_part, time_part = [p.strip() for p in raw.split("|", 1)]
        if not name_part or not time_part:
            await update.message.reply_text("Please provide both an event name and an end time separated by `|`.")
            return

        try:
            ends_at = parse_event_time_utc(time_part)
        except ValueError as exc:
            await update.message.reply_text(f"❌ {esc(str(exc))}", parse_mode=ParseMode.HTML)
            return

        now = datetime.now(timezone.utc)
        if ends_at <= now:
            await update.message.reply_text("❌ That time is already in the past. Please enter a future time.")
            return

        ev = self.storage.add_event(update.effective_chat.id, name_part, ends_at)
        await update.message.reply_text(
            f"✅ <b>Tracking Event #{ev.event_id}: {esc(ev.name)}</b>\n"
            f"⏳ Ends in <b>{format_timedelta(ev.ends_at_utc - now)}</b> ({ev.ends_at_utc.strftime('%Y-%m-%d %H:%M UTC')})\n"
            "I'll remind you at <b>24h left</b>, <b>1h left</b>, and when it ends!",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_delevent(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        if not context.args:
            await update.message.reply_text("Usage: <code>/delevent ID</code>", parse_mode=ParseMode.HTML)
            return
        try:
            event_id = int(context.args[0].lstrip("#"))
        except ValueError:
            await update.message.reply_text("❌ Event ID must be a number (e.g. <code>/delevent 1</code>).", parse_mode=ParseMode.HTML)
            return

        removed = self.storage.delete_event(update.effective_chat.id, event_id)
        if removed:
            await update.message.reply_text(f"🗑️ Removed event #{event_id}.")
        else:
            await update.message.reply_text(f"❌ Event #{event_id} not found.")

    async def cmd_addcode(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        if not context.args:
            await update.message.reply_text(
                "Usage: <code>/addcode CODE Reward description</code>\n"
                "Example: <code>/addcode WINTERBREAK Draft Voucher</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        code = context.args[0].strip().upper()
        reward = " ".join(context.args[1:]).strip() or "In-game Reward"
        new_codes = self.storage.record_codes([RedeemCode(code=code, reward=reward, source="Manual")])
        if new_codes:
            await update.message.reply_text(
                f"✅ Saved redeem code <code>{esc(code)}</code> — {esc(reward)}",
                parse_mode=ParseMode.HTML,
                reply_markup=redeem_keyboard(),
            )
        else:
            self.storage.mark_code_status(code, "active")
            await update.message.reply_text(
                f"🔄 Updated redeem code <code>{esc(code)}</code> — {esc(reward)}",
                parse_mode=ParseMode.HTML,
            )

    async def cmd_expirecode(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        if not context.args:
            await update.message.reply_text("Usage: <code>/expirecode CODE</code>", parse_mode=ParseMode.HTML)
            return
        code = context.args[0].strip().upper()
        updated = self.storage.mark_code_status(code, "expired")
        if updated:
            await update.message.reply_text(f"🚫 Marked <code>{esc(code)}</code> as expired.", parse_mode=ParseMode.HTML)
        else:
            await update.message.reply_text(f"❌ Code <code>{esc(code)}</code> not found.", parse_mode=ParseMode.HTML)

    async def cmd_settings(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        sub = self.storage.upsert_subscriber(update.effective_chat.id)
        await update.message.reply_text(
            "⚙️ <b>FC Mobile Push Alert Settings</b>\n"
            f"Your Chat ID: <code>{update.effective_chat.id}</code>\n\n"
            "Tap any option below to turn alerts ON or OFF:",
            parse_mode=ParseMode.HTML,
            reply_markup=settings_keyboard(sub),
        )

    async def cmd_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        await update.message.reply_text(
            f"🆔 Your Telegram Chat ID is: <code>{update.effective_chat.id}</code>\n"
            "<i>Paste this into DEFAULT_CHAT_ID in your cloud host environment variables so you stay subscribed after restarts.</i>",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_stop(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_chat or not update.message:
            return
        self.storage.remove_subscriber(update.effective_chat.id)
        await update.message.reply_text(
            "🔕 You have been unsubscribed from automatic FC Mobile push alerts.\n"
            "You can still use commands like /news, /codes, and /reset anytime, or send /start to re-subscribe."
        )

    # --- Inline button callbacks ---

    async def on_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data or not update.effective_chat:
            return
        try:
            await query.answer()
        except TelegramError as exc:
            logger.debug("query.answer failed (%s); continuing callback handling.", exc)
        chat_id = update.effective_chat.id
        data = query.data

        if data == "menu:home":
            if query.message and query.message.photo:
                await self._safe_send(
                    context,
                    chat_id,
                    format_welcome_message(),
                    reply_markup=main_menu_keyboard(),
                )
            else:
                await query.edit_message_text(
                    format_welcome_message(),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_menu_keyboard(),
                )
            return

        if data == "menu:home_new":
            await self._safe_send(
                context,
                chat_id,
                format_welcome_message(),
                reply_markup=main_menu_keyboard(),
            )
            return

        if data == "menu:news":
            items = await self._load_picture_news(limit=self.settings.max_picture_news)
            await self._send_news_browser_card(context, chat_id, items, index=0)
            return

        if data == "menu:players":
            players = await self._load_players(section="event")
            await self._send_players_browser_card(context, chat_id, players, section="event", index=0)
            return

        if data == "menu:shards":
            players = await self._load_players(section="event")
            await self._send_players_shard_list(context, chat_id, players, section="event")
            return

        if data == "menu:top10":
            pos = "ST"
            entries = await self._load_top10(pos)
            await self._edit_or_send_top10_grid(query, context, chat_id, pos, entries)
            return

        if data == "top10:noop":
            return

        if data.startswith("top10:pos:"):
            pos = normalize_top10_position(data.split(":", 2)[2])
            entries = await self._load_top10(pos)
            await self._edit_or_send_top10_grid(query, context, chat_id, pos, entries)
            return

        if data.startswith("top10:refresh:"):
            pos = normalize_top10_position(data.split(":", 2)[2])
            entries = await self._load_top10(pos, force_refresh=True)
            await self._edit_or_send_top10_grid(query, context, chat_id, pos, entries, force_render=True)
            return

        if data.startswith("top10:cards:"):
            parts = data.split(":")
            pos = normalize_top10_position(parts[2] if len(parts) > 2 else "ST")
            try:
                target_idx = int(parts[3]) if len(parts) > 3 else 0
            except ValueError:
                target_idx = 0
            entries = await self._load_top10(pos)
            await self._edit_top10_card(query, context, chat_id, pos, entries, index=target_idx)
            return

        if data.startswith("top10:refresh_cards:"):
            pos = normalize_top10_position(data.split(":", 2)[2])
            entries = await self._load_top10(pos, force_refresh=True)
            await self._edit_top10_card(query, context, chat_id, pos, entries, index=0)
            return

        if data == "players:noop":
            return

        if data.startswith("players:tab:"):
            sec = self._normalize_player_section(data.split(":", 2)[2])
            players = await self._load_players(section=sec)
            await self._edit_players_browser_card(query, context, chat_id, players, section=sec, index=0)
            return

        if data.startswith("players:page:"):
            parts = data.split(":")
            sec = self._normalize_player_section(parts[2] if len(parts) > 2 else "event")
            try:
                target_idx = int(parts[3]) if len(parts) > 3 else 0
            except ValueError:
                target_idx = 0
            players = await self._load_players(section=sec)
            await self._edit_players_browser_card(query, context, chat_id, players, section=sec, index=target_idx)
            return

        if data.startswith("players:refresh:"):
            sec = self._normalize_player_section(data.split(":", 2)[2])
            players = await self._load_players(section=sec, force_refresh=True)
            await self._edit_players_browser_card(query, context, chat_id, players, section=sec, index=0)
            return

        if data.startswith("players:list:"):
            sec = self._normalize_player_section(data.split(":", 2)[2])
            players = await self._load_players(section=sec)
            await self._send_players_shard_list(context, chat_id, players, section=sec)
            return

        if data.startswith("players:stats:"):
            try:
                asset_id = int(data.split(":", 2)[2])
            except ValueError:
                return
            player = self.storage.get_player_by_id(asset_id)
            if player is None:
                await self._safe_send(context, chat_id, "⚠️ Player not found. Tap 🔄 Refresh to reload RenderZ cards.")
                return
            await self._safe_send(
                context,
                chat_id,
                format_player_full_stats(player),
                reply_markup=main_menu_keyboard(),
            )
            return

        if data == "news:noop":
            return

        if data == "news:refresh":
            items = await self._load_picture_news(limit=self.settings.max_picture_news, force_refresh=True)
            await self._edit_news_browser_card(query, context, chat_id, items, index=0)
            return

        if data.startswith("news:page:"):
            try:
                target_idx = int(data.split(":", 2)[2])
            except ValueError:
                target_idx = 0
            items = await self._load_picture_news(limit=self.settings.max_picture_news)
            await self._edit_news_browser_card(query, context, chat_id, items, index=target_idx)
            return

        if data.startswith("news:full:"):
            item_id = data.split(":", 2)[2]
            item = self.storage.get_news_by_id(item_id)
            if item is None:
                await self._safe_send(context, chat_id, "⚠️ Story not found. Tap 🔄 Refresh to reload news.")
                return
            chunks = format_news_full_article(item)
            for idx, chunk in enumerate(chunks):
                kb = main_menu_keyboard() if idx == len(chunks) - 1 else None
                await self._safe_send(context, chat_id, chunk, reply_markup=kb)
            return

        if data.startswith("news:photos:"):
            item_id = data.split(":", 2)[2]
            item = self.storage.get_news_by_id(item_id)
            if item is None:
                await self._safe_send(context, chat_id, "⚠️ Story not found. Tap 🔄 Refresh to reload news.")
                return
            await self._send_extra_photos(context, chat_id, item)
            return

        if data in {"menu:codes", "menu:refresh_codes"}:
            max_codes = self.settings.max_redeem_codes
            if data == "menu:refresh_codes":
                fetched = await self.codes_fetcher.fetch_all()
                if fetched:
                    self.storage.record_codes(fetched, refresh_ranks=True)
                    self.storage.set_meta("codes_seeded", "1")
            codes = self.storage.get_active_codes(limit=max_codes)
            if not codes and data == "menu:codes":
                fetched = await self.codes_fetcher.fetch_all()
                if fetched:
                    self.storage.record_codes(fetched, refresh_ranks=True)
                    self.storage.set_meta("codes_seeded", "1")
                    codes = self.storage.get_active_codes(limit=max_codes)
            try:
                await query.edit_message_text(
                    format_codes_list(codes),
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                    reply_markup=redeem_keyboard(),
                )
            except BadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    raise
            return

        if data == "menu:reset":
            events = self.storage.list_events(chat_id=chat_id)
            text = format_reset_status(
                reset_hour=self.settings.reset_utc_hour,
                reset_minute=self.settings.reset_utc_minute,
                weekly_weekday=self.settings.weekly_reset_weekday,
                events=events,
            )
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=main_menu_keyboard())
            return

        if data == "menu:events":
            events = self.storage.list_events(chat_id=chat_id)
            await query.edit_message_text(
                format_events_list(events),
                parse_mode=ParseMode.HTML,
                reply_markup=main_menu_keyboard(),
            )
            return

        if data == "menu:refresh":
            await query.edit_message_text("🔄 Checking all FC Mobile sources (Upcoming Players News, RenderZ, Top 10, Codes)...", parse_mode=ParseMode.HTML)
            fetched_news = await self.news_fetcher.fetch_all()
            new_news = self.storage.record_news(fetched_news)
            if fetched_news:
                self.storage.set_meta("news_seeded", "1")

            fetched_players = await self.players_fetcher.fetch_all()
            new_players = self.storage.record_players(fetched_players)
            if fetched_players:
                self.storage.set_meta("players_seeded", "1")

            fetched_top10 = await self.top10_fetcher.fetch_all()
            if fetched_top10:
                self.storage.record_top10_players(fetched_top10)

            fetched_codes = await self.codes_fetcher.fetch_all()
            new_codes = self.storage.record_codes(fetched_codes, refresh_ranks=True)
            if fetched_codes:
                self.storage.set_meta("codes_seeded", "1")

            max_codes = self.settings.max_redeem_codes
            max_news = self.settings.max_picture_news
            latest_code_set = {c.code.strip().upper() for c in fetched_codes[:max_codes]}
            alert_codes = [c for c in new_codes if c.code in latest_code_set][:max_codes]

            await query.edit_message_text(
                "✅ <b>Refresh Complete!</b>\n"
                f"• Upcoming players news checked: <b>{min(len(fetched_news), max_news)}</b> latest ({len(new_news[:max_news])} new)\n"
                f"• RenderZ players checked: <b>{len(fetched_players)}</b> ({len(new_players)} new)\n"
                f"• Top 10 rankings (FC Mobile Forum): <b>{len(fetched_top10)}</b> players updated\n"
                f"• Redeem codes checked: <b>{min(len(fetched_codes), max_codes)}</b> latest ({len(alert_codes)} new)",
                parse_mode=ParseMode.HTML,
                reply_markup=main_menu_keyboard(),
            )
            return

        if data == "menu:settings":
            sub = self.storage.upsert_subscriber(chat_id)
            await query.edit_message_text(
                "⚙️ <b>FC Mobile Push Alert Settings</b>\nTap any option below to turn alerts ON or OFF:",
                parse_mode=ParseMode.HTML,
                reply_markup=settings_keyboard(sub),
            )
            return

        if data.startswith("toggle:"):
            sub = self.storage.upsert_subscriber(chat_id)
            key = data.split(":", 1)[1]
            if key == "news":
                sub = self.storage.update_subscriber_prefs(chat_id, news_enabled=not sub.news_enabled)
            elif key == "players":
                sub = self.storage.update_subscriber_prefs(chat_id, players_enabled=not sub.players_enabled)
            elif key == "codes":
                sub = self.storage.update_subscriber_prefs(chat_id, codes_enabled=not sub.codes_enabled)
            elif key == "resets":
                sub = self.storage.update_subscriber_prefs(chat_id, resets_enabled=not sub.resets_enabled)
            await query.edit_message_text(
                "⚙️ <b>FC Mobile Push Alert Settings</b>\nTap any option below to turn alerts ON or OFF:",
                parse_mode=ParseMode.HTML,
                reply_markup=settings_keyboard(sub),
            )
