from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fc_bot.bot import FCMobileBot
from fc_bot.config import Settings
from fc_bot.fetchers.codes_fetcher import is_valid_code_token, parse_redeem_codes_html
from fc_bot.fetchers.news_fetcher import (
    normalize_date_str,
    normalize_image_url,
    parse_article_html,
    parse_ea_news_html,
    parse_rss_feed,
)
from fc_bot.formatting import (
    format_codes_list,
    format_news_alert,
    format_news_card_caption,
    format_news_full_article,
    format_reset_status,
)
from fc_bot.health import HealthServer
from fc_bot.models import NewsItem, RedeemCode
from fc_bot.schedule_utils import (
    format_timedelta,
    get_next_daily_reset,
    get_next_weekly_reset,
    parse_event_time_utc,
)
from fc_bot.storage import Storage


def test_storage_subscribers_news_codes_and_events(tmp_path):
    db = Storage(tmp_path / "test.db")
    try:
        sub = db.upsert_subscriber(12345)
        assert sub.chat_id == 12345
        assert sub.news_enabled and sub.codes_enabled and sub.resets_enabled

        updated = db.update_subscriber_prefs(12345, codes_enabled=False)
        assert updated.news_enabled is True
        assert updated.codes_enabled is False
        assert len(db.list_subscribers(news_only=True)) == 1
        assert len(db.list_subscribers(codes_only=True)) == 0

        # News deduplication + backfill of missing picture/body fields
        item = NewsItem(
            item_id="abc123",
            title="FC Mobile Gameplay Update Pitch Notes",
            url="https://www.ea.com/games/ea-sports-fc/fc-mobile/news/gameplay-update",
            category="Patch Notes",
            source="EA Official",
        )
        assert len(db.record_news([item])) == 1
        assert len(db.record_news([item])) == 0
        enriched = NewsItem(
            item_id="abc123",
            title="FC Mobile Gameplay Update Pitch Notes",
            url="https://www.ea.com/games/ea-sports-fc/fc-mobile/news/gameplay-update",
            category="Patch Notes",
            source="EA Official",
            summary="Passing & shooting tuning.",
            published_at="2026-12-20",
            image_url="https://drop-assets.ea.com/images/test/banner.jpg",
            body="Full pitch notes content inside Telegram.",
            extra_images=("https://drop-assets.ea.com/images/test/shot1.jpg",),
        )
        assert len(db.record_news([enriched])) == 0
        stored = db.get_news_by_id("abc123")
        assert stored is not None
        assert stored.image_url == enriched.image_url
        assert stored.body == enriched.body
        assert stored.extra_images == enriched.extra_images
        assert db.get_recent_news(with_image_only=True)[0].title == item.title

        # Redeem code tracking
        code1 = RedeemCode(code="winterbreak", reward="Draft Voucher", source="Pocket Gamer")
        new_codes = db.record_codes([code1])
        assert len(new_codes) == 1
        assert new_codes[0].code == "WINTERBREAK"
        assert len(db.record_codes([code1])) == 0
        assert len(db.get_active_codes()) == 1

        assert db.mark_code_status("WINTERBREAK", "expired") is True
        assert len(db.get_active_codes()) == 0

        # Events
        end_dt = datetime(2027, 1, 10, 1, 0, tzinfo=timezone.utc)
        ev = db.add_event(12345, "Winter Wonders", end_dt)
        assert ev.name == "Winter Wonders"
        assert len(db.list_events(chat_id=12345)) == 1
        db.mark_event_notified(ev.event_id, notified_24h=True)
        assert db.list_events(chat_id=12345)[0].notified_24h is True
        assert db.delete_event(12345, ev.event_id) is True
        assert len(db.list_events(chat_id=12345)) == 0
    finally:
        db.close()


def test_parse_ea_news_html_extracts_components_and_links():
    sample_html = """
    <html>
      <body>
        <ea-tile
          title-text="FC Mobile 26 Pitch Notes: Gameplay Update"
          cta-href="/games/ea-sports-fc/fc-mobile/news/pitch-notes-gameplay"
          copy-text="Passing and shooting balance improvements."
          eyebrow-secondary-text="2026-12-20"
        ></ea-tile>
        <article>
          <a href="/games/ea-sports-fc/fc-mobile/news/winter-wonders-event">
            <img src="https://drop-assets.ea.com/images/abc/winter.jpg?im=AspectCrop=(16,9)" />
            <span>December 17, 2026</span>
            <h3>Winter Wonders Live Event Guide</h3>
          </a>
          <p>Earn 120 OVR players and shards.</p>
        </article>
        <a href="/games/ea-sports-fc/fc-mobile/news">All News</a>
      </body>
    </html>
    """
    items = parse_ea_news_html(sample_html)
    assert len(items) == 2
    assert items[0].category == "Patch Notes"
    assert items[0].url == "https://www.ea.com/games/ea-sports-fc/fc-mobile/news/pitch-notes-gameplay"
    assert items[1].category == "Live Event"
    assert items[1].title == "Winter Wonders Live Event Guide"
    assert items[1].image_url == "https://drop-assets.ea.com/images/abc/winter.jpg"
    assert items[1].published_at == "2026-12-17"


def test_parse_article_html_extracts_images_and_clean_body():
    article_html = """
    <html>
      <head>
        <meta property="og:title" content="Winter Wonders Guide" />
        <meta property="og:description" content="Celebrate Winter Wonders with a free 120 OVR player." />
        <meta property="og:image" content="https://drop-assets.ea.com/images/1/hero.jpg?im=AspectCrop=(16,9)" />
        <meta property="article:published_time" content="2026-12-17T20:00:00.000Z" />
      </head>
      <body>
        <nav><p>Download on the App Store</p></nav>
        <main>
          <img src="https://drop-assets.ea.com/images/1/hero.jpg?im=AspectCrop=(16,9)" />
          <h2>Event Rewards</h2>
          <p>Log in daily to claim guaranteed holiday gifts from the Winter Wonders Calendar.</p>
          <ul>
            <li>Earn Gems, Star Shards, and Rank Up Points every day.</li>
          </ul>
          <img src="https://drop-assets.ea.com/images/2/screenshot1.jpg" />
          <img src="https://drop-assets.ea.com/images/3/nav-logo.png" />
          <p>Review our Privacy &amp; Cookie Policy for details.</p>
        </main>
      </body>
    </html>
    """
    parsed = parse_article_html(article_html)
    assert parsed["image_url"] == "https://drop-assets.ea.com/images/1/hero.jpg"
    assert parsed["published_at"] == "2026-12-17"
    assert "free 120 OVR player" in parsed["summary"]
    assert "## Event Rewards" in parsed["body"]
    assert "• Earn Gems, Star Shards" in parsed["body"]
    assert "Privacy & Cookie Policy" not in parsed["body"]
    assert parsed["extra_images"] == ("https://drop-assets.ea.com/images/2/screenshot1.jpg",)
    assert normalize_date_str("December 5, 2026") == "2026-12-05"
    assert normalize_image_url("https://drop-assets.ea.com/images/a/b.png?im=1") == "https://drop-assets.ea.com/images/a/b.png"


def test_parse_rss_feed_filters_and_classifies():
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Test Feed</title>
      <item>
        <title>EA Sports FC Mobile Winter Event Patch Notes</title>
        <link>https://www.ea.com/games/ea-sports-fc/fc-mobile/news/winter-patch</link>
        <description>Major gameplay tuning for FC Mobile.</description>
        <pubDate>Sun, 27 Dec 2026 10:00:00 GMT</pubDate>
      </item>
      <item>
        <title>Unrelated Console Game Review</title>
        <link>https://example.com/other</link>
        <description>Something else entirely.</description>
      </item>
    </channel></rss>
    """
    items = parse_rss_feed(xml, source_name="Test RSS", require_fc_mobile_keyword=True)
    assert len(items) == 1
    assert items[0].category == "Patch Notes"
    assert items[0].published_at == "2026-12-27"


def test_parse_redeem_codes_html_only_active_section():
    html = """
    <html><body><article>
      <h1>EA Sports FC Mobile Redeem Codes</h1>
      <h2>Active FC Mobile Codes</h2>
      <ul>
        <li><strong>WINTERBREAK</strong> – Draft Voucher</li>
        <li><code>UNDERTHETREE</code> - 118-120 OVR Winter Wonders Pack (NEW!)</li>
      </ul>
      <table>
        <tr><th>Code</th><th>Reward</th></tr>
        <tr><td>FOOTBALLDAY</td><td>300 Shards</td></tr>
      </table>
      <h2>Expired FC Mobile Codes</h2>
      <ul>
        <li><strong>OLDCODE123</strong> – Expired Pack</li>
      </ul>
      <h2>How to Redeem Codes</h2>
      <ol>
        <li><strong>LOGIN</strong> - Sign in to EA account</li>
      </ol>
    </article></body></html>
    """
    codes = parse_redeem_codes_html(html, "Pocket Gamer")
    code_map = {c.code: c.reward for c in codes}
    assert set(code_map.keys()) == {"WINTERBREAK", "UNDERTHETREE", "FOOTBALLDAY"}
    assert "OLDCODE123" not in code_map
    assert "LOGIN" not in code_map
    assert code_map["WINTERBREAK"] == "Draft Voucher"
    assert code_map["FOOTBALLDAY"] == "300 Shards"
    assert is_valid_code_token("ACTIVE") is False
    assert is_valid_code_token("2026") is False
    assert is_valid_code_token("TOTY2027") is True


def test_parse_redeem_codes_html_semantic_cards():
    html = """
    <html><body>
      <article data-redeem-card="active">
        <h3>FOOTBALLDAY</h3>
        <p>Released Dec 26, 2026</p>
        <p>300x Star Shards</p>
        <p>Tap anywhere on this card to copy</p>
      </article>
      <article data-redeem-card="expired">
        <h3>OLDCODE99</h3>
        <p>Old Reward</p>
      </article>
    </body></html>
    """
    codes = parse_redeem_codes_html(html, "MrBelieverHub")
    assert len(codes) == 1
    assert codes[0].code == "FOOTBALLDAY"
    assert codes[0].reward == "300x Star Shards"


def test_schedule_utils_resets_and_event_parsing():
    # Sunday 2026-12-27 20:00 UTC -> Daily reset is Monday 01:00 UTC, Weekly reset is Thursday 01:00 UTC
    now = datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc)
    daily = get_next_daily_reset(now, reset_hour=1, reset_minute=0)
    weekly = get_next_weekly_reset(now, reset_hour=1, reset_minute=0, weekly_weekday=3)
    assert daily == datetime(2026, 12, 28, 1, 0, tzinfo=timezone.utc)
    assert weekly == datetime(2026, 12, 31, 1, 0, tzinfo=timezone.utc)
    assert format_timedelta(daily - now) == "5h 0m"
    assert format_timedelta(weekly - now) == "3d 5h 0m"

    rel = parse_event_time_utc("2d 4h 30m", now_utc=now)
    assert rel == now + timedelta(days=2, hours=4, minutes=30)

    abs_dt = parse_event_time_utc("2027-01-15 01:00 UTC", now_utc=now)
    assert abs_dt == datetime(2027, 1, 15, 1, 0, tzinfo=timezone.utc)


def test_formatting_escapes_html_and_builds_messages():
    item = NewsItem(
        item_id="1",
        title="TOTY <2027> & More",
        url="https://www.ea.com/games/ea-sports-fc/fc-mobile/news/toty",
        category="Live Event",
        source="EA Official",
        summary="Claim <b>free</b> packs",
        published_at="2026-12-27",
        image_url="https://drop-assets.ea.com/images/1/toty.jpg",
        body="## Highlights\n\n" + ("Vote for your favorite Team of the Year players. " * 25),
    )
    alert = format_news_alert(item)
    assert "TOTY &lt;2027&gt; &amp; More" in alert
    assert "&lt;b&gt;free&lt;/b&gt;" in alert
    assert "https://www.ea.com" not in alert
    assert len(alert) <= 1024

    caption = format_news_card_caption(item, index=0, total=5)
    assert "1/5" in caption
    assert len(caption) <= 1024

    chunks = format_news_full_article(item)
    assert len(chunks) >= 1
    assert "<b>▸ Highlights</b>" in chunks[0]
    assert "https://www.ea.com" not in chunks[0]

    codes_msg = format_codes_list([RedeemCode("WINTERBREAK", "Draft Voucher", "Pocket Gamer")])
    assert "<code>WINTERBREAK</code>" in codes_msg
    assert "redeem.fcm.ea.com" in codes_msg

    reset_msg = format_reset_status(
        reset_hour=1,
        reset_minute=0,
        weekly_weekday=3,
        events=[],
        now_utc=datetime(2026, 12, 27, 20, 0, tzinfo=timezone.utc),
    )
    assert "5h 0m" in reset_msg
    assert "Thursday 01:00 UTC" in reset_msg


@pytest.mark.asyncio
async def test_bot_polling_jobs_seed_then_push(tmp_path):
    settings = Settings(telegram_bot_token="123456:TESTTOKEN", db_path=tmp_path / "bot.db")
    storage = Storage(settings.db_path)
    storage.upsert_subscriber(999)

    sample_news_1 = [
        NewsItem(
            "id1",
            "Old News",
            "https://www.ea.com/games/ea-sports-fc/fc-mobile/news/old",
            "Official News",
            "EA Official",
            image_url="https://drop-assets.ea.com/images/1/old.jpg",
            summary="Old summary",
            body="Old full body text.",
        )
    ]
    sample_news_2 = [
        *sample_news_1,
        NewsItem(
            "id2",
            "New Patch Notes",
            "https://www.ea.com/games/ea-sports-fc/fc-mobile/news/new",
            "Patch Notes",
            "EA Official",
            image_url="https://drop-assets.ea.com/images/2/new.jpg",
            summary="Passing & dribbling balance update.",
            body="## Gameplay\n\nDetailed gameplay tuning notes.",
            extra_images=("https://drop-assets.ea.com/images/2/extra1.jpg",),
        ),
    ]
    sample_codes_1 = [RedeemCode("FIRSTCODE", "100 Gems", "Test")]
    sample_codes_2 = [*sample_codes_1, RedeemCode("SECONDCODE", "300 Shards", "Test")]

    fake_news_fetcher = SimpleNamespace(fetch_all=AsyncMock(side_effect=[sample_news_1, sample_news_2]))
    fake_codes_fetcher = SimpleNamespace(fetch_all=AsyncMock(side_effect=[sample_codes_1, sample_codes_2]))

    bot = FCMobileBot(
        settings,
        storage=storage,
        news_fetcher=fake_news_fetcher,
        codes_fetcher=fake_codes_fetcher,
    )
    fake_context = SimpleNamespace(
        bot=SimpleNamespace(
            send_message=AsyncMock(),
            send_photo=AsyncMock(),
            send_media_group=AsyncMock(),
        )
    )

    try:
        # First poll seeds without spamming
        await bot.job_poll_news(fake_context)
        await bot.job_poll_codes(fake_context)
        assert fake_context.bot.send_message.call_count == 0
        assert fake_context.bot.send_photo.call_count == 0

        # Second poll pushes newly discovered picture news via send_photo & code via send_message
        await bot.job_poll_news(fake_context)
        await bot.job_poll_codes(fake_context)
        assert fake_context.bot.send_photo.call_count == 1
        assert fake_context.bot.send_message.call_count == 1
        photo_call = fake_context.bot.send_photo.call_args_list[0].kwargs
        assert photo_call["photo"] == "https://drop-assets.ea.com/images/2/new.jpg"
        assert "New Patch Notes" in photo_call["caption"]
        assert "https://www.ea.com" not in photo_call["caption"]
        code_sent = fake_context.bot.send_message.call_args_list[0].kwargs["text"]
        assert "SECONDCODE" in code_sent

        # Test in-Telegram full story reader & extra photos callbacks
        query_full = SimpleNamespace(
            data="news:full:id2",
            answer=AsyncMock(),
            message=SimpleNamespace(photo=[object()]),
        )
        upd_full = SimpleNamespace(callback_query=query_full, effective_chat=SimpleNamespace(id=999))
        await bot.on_callback(upd_full, fake_context)
        assert "Detailed gameplay tuning notes." in fake_context.bot.send_message.call_args_list[-1].kwargs["text"]

        query_photos = SimpleNamespace(
            data="news:photos:id2",
            answer=AsyncMock(),
            message=SimpleNamespace(photo=[object()]),
        )
        upd_photos = SimpleNamespace(callback_query=query_photos, effective_chat=SimpleNamespace(id=999))
        await bot.on_callback(upd_photos, fake_context)
        assert fake_context.bot.send_media_group.call_count == 1
    finally:
        storage.close()


def test_bot_application_and_jobs_build_cleanly(tmp_path):
    settings = Settings(telegram_bot_token="123456:TESTTOKEN", db_path=tmp_path / "app.db")
    bot = FCMobileBot(settings)
    try:
        app = bot.build_application()
        assert app.job_queue is not None
        job_names = {job.name for job in app.job_queue.jobs()}
        assert {"poll_news", "poll_codes", "check_events", "daily_reset_now", "pre_reset_reminder"} <= job_names
    finally:
        bot.storage.close()


@pytest.mark.asyncio
async def test_health_server_returns_200_ok():
    import httpx

    server = HealthServer(host="127.0.0.1", port=0)
    port = await server.start()
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"http://127.0.0.1:{port}/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    finally:
        await server.stop()


