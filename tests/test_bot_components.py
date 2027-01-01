from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fc_bot.bot import FCMobileBot
from fc_bot.config import Settings
from fc_bot.fetchers.codes_fetcher import is_valid_code_token, parse_redeem_codes_html
from fc_bot.fetchers.news_fetcher import (
    has_cyrillic,
    is_relevant_news,
    is_season_change_news,
    is_upcoming_players_news,
    make_item_id,
    normalize_date_str,
    normalize_image_url,
    parse_article_html,
    parse_ea_news_html,
    parse_mrbeliever_wp_posts,
    parse_rss_feed,
    translate_text_to_russian,
)
from fc_bot.fetchers.players_fetcher import (
    parse_renderz_home_latest,
    parse_renderz_player_detail,
    parse_renderz_players_data_json,
    parse_renderz_players_page,
    select_latest_event_players,
)
from fc_bot.fetchers.top10_fetcher import (
    humanize_fcmf_program_from_image,
    parse_fcmobileforum_top10_html,
)
from fc_bot.formatting import (
    format_codes_list,
    format_coins,
    format_news_alert,
    format_news_card_caption,
    format_news_full_article,
    format_player_card_caption,
    format_player_full_stats,
    format_players_shard_list,
    format_reset_status,
    format_shards,
    format_top10_card_caption,
    format_top10_list,
    main_menu_keyboard,
    news_browser_keyboard,
    top10_list_keyboard,
)
from fc_bot.health import HealthServer
from fc_bot.models import NewsItem, PlayerCard, RedeemCode, TopPlayerEntry
from fc_bot.schedule_utils import (
    format_timedelta,
    get_next_daily_reset,
    get_next_weekly_reset,
    parse_event_time_utc,
)
from fc_bot.storage import Storage
from fc_bot.top10_image import render_top10_grid_image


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
        assert {"poll_news", "poll_codes", "poll_players", "check_events", "daily_reset_now", "pre_reset_reminder"} <= job_names
    finally:
        bot.storage.close()


def test_renderz_parsers_and_player_formatting(tmp_path):
    players_html = (
        '<script>data:{players:['
        '{cardMetaPosition:"CB",assetId:30925144,playerId:201535,firstName:"Raphaël",lastName:"Varane",'
        'cardName:"Varane",position:"CB",rating:124,weakFoot:4,foot:1,source:"PROGRAM_ICONS",'
        'workRateAtt:0,workRateDef:2,height:191,bindingXml:"PlayerCardUI_WinterWonders27_Icon_H",'
        'playStyles:[{name:"PLAYSTYLE_ACCELERATOR"},{name:"PLAYSTYLE_STAND_TACKLE_MASTER"}],'
        'avgStats:{avg1:151,avg2:101,avg3:133,avg4:145,avg5:161,avg6:154},'
        'stats:{acc:153,spd:150,stt:163,mrk:162,total:3778},'
        'priceData:{"0":{basePrice:2140000000}},auctionable:false,added:"2026-12-16T14:55:18Z",cardMeta:96.1},'
        # Duplicate variant of Varane 124 CB should be deduplicated
        '{cardMetaPosition:"CB",assetId:30925145,playerId:201535,firstName:"Raphaël",lastName:"Varane",'
        'cardName:"Varane",position:"CB",rating:124,weakFoot:4,foot:1,source:"PROGRAM_ICONS"},'
        '{cardMetaPosition:"GK",assetId:30925104,playerId:1625,firstName:"Petr",lastName:"Čech",'
        'cardName:"Čech",position:"GK",rating:124,weakFoot:3,foot:2,source:"PROGRAM_ICONS",'
        'avgGkStats:{avg1:158,avg2:155,avg3:152,avg4:160,avg5:142,avg6:149},'
        'stats:{gkd:158,gkp:155,han:152,ref:160,gkk:142},auctionable:true,priceData:{"0":{basePrice:1850000000}},cardMeta:95.4}'
        ']}</script>'
    )
    top_players = parse_renderz_players_page(players_html, section="top")
    assert len(top_players) == 2
    varane, cech = top_players[0], top_players[1]
    assert varane.name == "Raphaël Varane"
    assert varane.ovr == 124 and varane.position == "CB"
    assert varane.pac == 151 and varane.def_stat == 161
    assert varane.work_rate == "Med/High"
    assert varane.preferred_foot == "Right"
    assert varane.playstyles == ("Accelerator", "Stand Tackle Master")
    assert varane.image_url == "https://renderz.app/og/players/30925144.jpg"
    assert cech.position == "GK" and cech.pac == 158 and cech.preferred_foot == "Left"

    home_html = (
        'id:24056959,cardName:"Gakpo",rating:119,position:"LM",rank:0,cardUiStyle:"totw27_live",'
        'auctionable:true,cardMeta:88.4,priceData:{"0":{basePrice:20300000}}'
    )
    latest_raw = parse_renderz_home_latest(home_html)
    assert len(latest_raw) == 1
    detail_html = (
        '<html><head>'
        '<meta property="og:title" content="Cody Gakpo 119 OVR LM - Team of the Week | FC Mobile" />'
        '<meta property="og:description" content="Cody Gakpo 119 OVR LM (Team of the Week) in FC Mobile: PAC 148, SHO 135, PAS 138, DRI 145, DEF 95, PHY 119. 4-star skill moves, 4-star weak foot." />'
        '<meta property="og:image" content="https://renderz.app/og/players/24056959.jpg" />'
        '</head><body><script>id:24056959,firstName:"Cody",lastName:"Gakpo",foot:"Common_Right",'
        'workRates:"Medium/Medium",height:"6\'4\\" (193 cm)",'
        'avgStats:{avg1:148,avg2:135,avg3:138,avg4:145,avg5:95,avg6:119},'
        'stats:{acc:150,spd:146,fin:135,dri:151,total:3400}</script></body></html>'
    )
    gakpo = parse_renderz_player_detail(detail_html, latest_raw[0])
    assert gakpo.name == "Cody Gakpo"
    assert gakpo.program == "Team of the Week"
    assert gakpo.pac == 148 and gakpo.skill_moves == 4 and gakpo.weak_foot == 4 and gakpo.height_cm == 193

    # Storage & formatting checks
    db = Storage(tmp_path / "players.db")
    try:
        new_added = db.record_players([gakpo, varane, cech])
        assert len(new_added) == 3
        assert len(db.record_players([gakpo, varane, cech])) == 0
        assert [p.asset_id for p in db.list_players(section="latest")] == [24056959]
        assert [p.asset_id for p in db.list_players(section="top")] == [30925144, 30925104]
        assert db.get_player_by_id(30925144).name == "Raphaël Varane"
    finally:
        db.close()

    cap_v = format_player_card_caption(varane, section="top", index=0, total=2)
    assert len(cap_v) <= 1024
    assert "Raphaël Varane — 124 OVR (CB)" in cap_v
    assert "http://" not in cap_v and "https://" not in cap_v
    assert "Untradeable" in cap_v

    cap_gk = format_player_card_caption(cech, section="top", index=1, total=2)
    assert "DIV <b>158</b>" in cap_gk
    assert format_coins(20300000) == "20.3M"
    assert format_coins(2140000000) == "2.14B"

    full_stats = format_player_full_stats(gakpo)
    assert "Acceleration: <b>150</b>" in full_stats
    assert "Total Stats:" in full_stats


@pytest.mark.asyncio
async def test_bot_players_polling_and_callbacks(tmp_path):
    settings = Settings(telegram_bot_token="123456:TESTTOKEN", db_path=tmp_path / "players_bot.db")
    storage = Storage(settings.db_path)
    storage.upsert_subscriber(777)

    p1 = PlayerCard(
        asset_id=24056959,
        name="Cody Gakpo",
        card_name="Gakpo",
        ovr=119,
        position="LM",
        program="Team of the Week",
        section="latest",
        image_url="https://renderz.app/og/players/24056959.jpg",
        pac=148,
        sho=135,
        pas=138,
        dri=145,
        def_stat=95,
        phy=119,
        detailed_stats=(("acc", 150), ("spd", 146)),
    )
    p2 = PlayerCard(
        asset_id=30925144,
        name="Raphaël Varane",
        card_name="Varane",
        ovr=124,
        position="CB",
        program="Winter Wonders 27 Icon",
        section="top",
        image_url="https://renderz.app/og/players/30925144.jpg",
        pac=151,
        sho=101,
        pas=133,
        dri=145,
        def_stat=161,
        phy=154,
        detailed_stats=(("stt", 163), ("mrk", 162)),
    )
    fake_players_fetcher = SimpleNamespace(fetch_all=AsyncMock(side_effect=[[p1], [p1, p2]]))
    bot = FCMobileBot(settings, storage=storage, players_fetcher=fake_players_fetcher)
    fake_context = SimpleNamespace(
        bot=SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
    )

    try:
        # First poll seeds silently
        await bot.job_poll_players(fake_context)
        assert fake_context.bot.send_photo.call_count == 0

        # Second poll pushes new Varane card photo alert
        await bot.job_poll_players(fake_context)
        assert fake_context.bot.send_photo.call_count == 1
        kwargs = fake_context.bot.send_photo.call_args_list[0].kwargs
        assert kwargs["photo"] == "https://renderz.app/og/players/30925144.jpg"
        assert "Raphaël Varane — 124 OVR (CB)" in kwargs["caption"]

        # Callback: players:stats:30925144 sends full stats in Telegram
        query_stats = SimpleNamespace(
            data="players:stats:30925144",
            answer=AsyncMock(),
            message=SimpleNamespace(photo=[object()]),
        )
        upd = SimpleNamespace(callback_query=query_stats, effective_chat=SimpleNamespace(id=777))
        await bot.on_callback(upd, fake_context)
        assert "Stand Tackle: <b>163</b>" in fake_context.bot.send_message.call_args_list[-1].kwargs["text"]
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_latest_event_122_124_shard_cost_parsing_storage_and_list(tmp_path):
    # 1. Verify SvelteKit __data.json decoding & latest event 122-124 selection
    sk_payload = {
        "nodes": [
            None,
            None,
            None,
            {
                "type": "data",
                "data": [
                    {"players": 1, "hasMore": 2},
                    [3, 14, 25, 36],
                    False,
                    # Player 1: 124 LB Theo Hernández (WW27, untradeable)
                    {
                        "assetId": 4,
                        "rating": 5,
                        "cardName": 6,
                        "firstName": 7,
                        "lastName": 8,
                        "position": 9,
                        "source": 10,
                        "tags": 11,
                        "auctionable": 12,
                        "added": 13,
                    },
                    24056306,
                    124,
                    "Hernández",
                    "Theo",
                    "Hernández",
                    "LB",
                    "PROGRAM_WW27",
                    "WW27,PHASE_3,BASEOVR_124",
                    False,
                    "2026-12-23T11:40:34Z",
                    # Player 2: 123 CM Frenkie de Jong (WW27, untradeable)
                    {
                        "assetId": 15,
                        "rating": 16,
                        "cardName": 17,
                        "firstName": 18,
                        "lastName": 19,
                        "position": 20,
                        "source": 21,
                        "tags": 22,
                        "auctionable": 23,
                        "added": 24,
                    },
                    24056318,
                    123,
                    "de Jong",
                    "Frenkie",
                    "de Jong",
                    "CM",
                    "PROGRAM_WW27",
                    "WW27,PHASE_3,BASEOVR_123",
                    False,
                    "2026-12-23T11:40:34Z",
                    # Player 3: 122 GK David de Gea (WW27, untradeable)
                    {
                        "assetId": 26,
                        "rating": 27,
                        "cardName": 28,
                        "firstName": 29,
                        "lastName": 30,
                        "position": 31,
                        "source": 32,
                        "tags": 33,
                        "auctionable": 34,
                        "added": 35,
                    },
                    24056308,
                    122,
                    "De Gea",
                    "David",
                    "De Gea",
                    "GK",
                    "PROGRAM_WW27",
                    "WW27,PHASE_3,BASEOVR_122",
                    False,
                    "2026-12-23T11:40:34Z",
                    # Player 4: Older event 124 CB (RV27)
                    {
                        "assetId": 37,
                        "rating": 38,
                        "cardName": 39,
                        "firstName": 40,
                        "lastName": 41,
                        "position": 42,
                        "source": 43,
                        "tags": 44,
                        "auctionable": 45,
                        "added": 46,
                    },
                    30924122,
                    124,
                    "Torres",
                    "Fernando",
                    "Torres",
                    "ST",
                    "PROGRAM_ICONS",
                    "RV27,ICONS10",
                    False,
                    "2026-12-09T14:02:38Z",
                ],
            },
        ]
    }
    parsed, has_more = parse_renderz_players_data_json(sk_payload)
    assert has_more is False
    assert len(parsed) == 4
    tag, event_cards = select_latest_event_players(parsed, preferred_program_tags=["WW27"], min_ovr=122, max_ovr=124)
    assert tag == "WW27"
    assert [p.ovr for p in event_cards] == [124, 123, 122]

    # 2. Enrich with Star Signings shard price from player detail HTML
    theo_detail = (
        '<html><head><meta property="og:title" content="Theo Hernández 124 OVR LB - Winter Wonders 27 | FC Mobile" /></head>'
        '<body><script>id:24056306,firstName:"Theo",lastName:"Hernández",auctionable:false,'
        'auction:{purchasePrice:68885,sellPrice:10000,canPurchase:true,'
        'purchaseCurrencyImage:"https://images-v2-unsigned.renderz.app/common_STAR_SHARD_S",'
        'sellCurrencyImage:"https://images-v2-unsigned.renderz.app/common_STAR_SHARD_S"}</script></body></html>'
    )
    theo_enriched = parse_renderz_player_detail(theo_detail, event_cards[0])
    assert theo_enriched.shard_cost == 68885
    assert theo_enriched.shard_sell == 10000
    assert format_shards(theo_enriched.shard_cost) == "68,885"

    dejong_enriched = PlayerCard(**{**event_cards[1].__dict__, "shard_cost": 28290, "shard_sell": 5000})
    degea_enriched = PlayerCard(**{**event_cards[2].__dict__, "shard_cost": 17595, "shard_sell": 3500})

    # 3. Caption & full grouped shard list formatting
    cap = format_player_card_caption(theo_enriched, section="event", index=0, total=3)
    assert "68,885 Star Shards" in cap
    assert "Release: 10,000" in cap
    assert "Winter Wonders 27" in cap

    chunks = format_players_shard_list([theo_enriched, dejong_enriched, degea_enriched], section="event")
    assert len(chunks) == 1
    body = chunks[0]
    assert "Winter Wonders 27 — 122–124 OVR Players &amp; Shard Costs" in body
    assert "⭐ 124 OVR (1)" in body and "68,885" in body
    assert "⭐ 123 OVR (1)" in body and "28,290" in body
    assert "⭐ 122 OVR (1)" in body and "17,595" in body

    # 4. Storage persistence & bot callback for full shard list
    settings = Settings(telegram_bot_token="123456:TESTTOKEN", db_path=tmp_path / "shards.db")
    storage = Storage(settings.db_path)
    try:
        storage.record_players([theo_enriched, dejong_enriched, degea_enriched])
        stored_event = storage.list_players(section="event", limit=100)
        assert len(stored_event) == 3
        assert stored_event[0].shard_cost == 68885
        assert stored_event[2].shard_cost == 17595

        bot = FCMobileBot(settings, storage=storage)
        fake_context = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock()))
        query_list = SimpleNamespace(
            data="players:list:event",
            answer=AsyncMock(),
            message=SimpleNamespace(photo=[object()]),
        )
        upd = SimpleNamespace(callback_query=query_list, effective_chat=SimpleNamespace(id=555))
        await bot.on_callback(upd, fake_context)
        sent_text = fake_context.bot.send_message.call_args_list[-1].kwargs["text"]
        assert "68,885" in sent_text and "28,290" in sent_text and "17,595" in sent_text
    finally:
        storage.close()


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


def test_latest_two_redeem_codes_and_russian_news_parsing(tmp_path):
    # 1. Canonical EA item_id ignores /ru/ locale prefix and Russian dates parse cleanly
    en_id = make_item_id("https://www.ea.com/games/ea-sports-fc/fc-mobile/news/fcm27-winter-wonders")
    ru_id = make_item_id("https://www.ea.com/ru/games/ea-sports-fc/fc-mobile/news/fcm27-winter-wonders")
    assert en_id == ru_id
    assert normalize_date_str("17 декабря 2026 г.") == "2026-12-17"
    assert normalize_date_str("4 января 2027 г.") == "2027-01-04"
    assert has_cyrillic("Зимние чудеса") is True
    assert has_cyrillic("Winter Wonders") is False

    # 2. Russian EA news cards parse dates, strip Russian prefixes, and classify categories
    ru_html = """
    <html><body>
      <article>
        <a href="/ru/games/ea-sports-fc/fc-mobile/news/fcm27-barclaysmen">
          <img src="https://drop-assets.ea.com/images/1/barclays.jpg" />
          <span>Новостная статья</span>
          <span>4 декабря 2026 г.</span>
          Эпоха «Barclaysmen» Премьер-лиги возвращается в EA SPORTS FC™ Mobile
        </a>
      </article>
      <article>
        <a href="/ru/games/ea-sports-fc/fc-mobile/news/fcm27-patch">
          <img src="https://drop-assets.ea.com/images/2/patch.jpg" />
          <span>Обновления игры</span>
          <span>3 декабря 2026 г.</span>
          <h3>Полевые заметки: обновление геймплея</h3>
        </a>
      </article>
    </body></html>
    """
    ru_items = parse_ea_news_html(ru_html, base_url="https://www.ea.com/ru/games/ea-sports-fc/fc-mobile/news")
    assert len(ru_items) == 2
    assert ru_items[0].published_at == "2026-12-04"
    assert ru_items[0].title.startswith("Эпоха «Barclaysmen»")
    assert ru_items[1].published_at == "2026-12-03"
    assert ru_items[1].category == "Patch Notes"

    # 3. Storage upgrades cached English news to Russian in-place and returns only latest 2 codes
    db = Storage(tmp_path / "limits.db")
    try:
        en_item = NewsItem(
            item_id=en_id,
            title="Celebrate Winter Wonders",
            url="https://www.ea.com/games/ea-sports-fc/fc-mobile/news/fcm27-winter-wonders",
            category="Live Event",
            source="EA Official",
            summary="Holiday event guide",
            published_at="2026-12-17",
            image_url="https://drop-assets.ea.com/images/1/ww.jpg",
            body="English body text.",
        )
        assert len(db.record_news([en_item])) == 1

        ru_upgraded = NewsItem(
            item_id=ru_id,
            title="Отпразднуйте Зимние чудеса",
            url="https://www.ea.com/ru/games/ea-sports-fc/fc-mobile/news/fcm27-winter-wonders",
            category="Live Event",
            source="EA Official",
            summary="Руководство по праздничному событию",
            published_at="2026-12-17",
            image_url="https://drop-assets.ea.com/images/1/ww.jpg",
            body="Русский текст статьи.",
        )
        # Same item_id -> no duplicate alert, upgraded in-place to Russian
        assert len(db.record_news([ru_upgraded])) == 0
        stored = db.get_news_by_id(en_id)
        assert stored is not None
        assert stored.title == "Отпразднуйте Зимние чудеса"
        assert stored.summary == "Руководство по праздничному событию"
        assert stored.body == "Русский текст статьи."

        # Store 5 active codes in newest-first order -> default get_active_codes returns ONLY latest 2
        codes_batch_1 = [
            RedeemCode("FOOTBALLDAY", "300x Star Shards", "MrBelieverHub"),
            RedeemCode("UNDERTHETREE", "118-120 Player", "MrBelieverHub"),
            RedeemCode("WINTERBREAK", "Draft Voucher", "MrBelieverHub"),
            RedeemCode("CHILLMATCH", "300x Star Shards", "MrBelieverHub"),
            RedeemCode("OLDCODE99", "Old Pack", "Beebom"),
        ]
        db.record_codes(codes_batch_1, refresh_ranks=True)
        latest_two = db.get_active_codes()
        assert [c.code for c in latest_two] == ["FOOTBALLDAY", "UNDERTHETREE"]

        # When a new code drops at the top, latest 2 updates cleanly
        codes_batch_2 = [
            RedeemCode("NEWYEAR27", "500x Star Shards", "MrBelieverHub"),
            *codes_batch_1,
        ]
        db.record_codes(codes_batch_2, refresh_ranks=True)
        latest_two_after = db.get_active_codes()
        assert [c.code for c in latest_two_after] == ["NEWYEAR27", "FOOTBALLDAY"]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_bot_enforces_latest_two_codes_and_picture_news_and_translation(tmp_path):
    # Verify Russian translation helper (skips Cyrillic, translates English, falls back cleanly on error)
    fake_client = SimpleNamespace(
        post=AsyncMock(
            return_value=SimpleNamespace(
                raise_for_status=lambda: None,
                json=lambda: [[["Зимние чудеса в FC Mobile", "Winter Wonders in FC Mobile"]]],
            )
        )
    )
    assert await translate_text_to_russian(fake_client, "Уже на русском") == "Уже на русском"
    assert fake_client.post.call_count == 0
    translated = await translate_text_to_russian(fake_client, "Winter Wonders in FC Mobile")
    assert translated == "Зимние чудеса в FC Mobile"

    failing_client = SimpleNamespace(post=AsyncMock(side_effect=RuntimeError("offline")))
    assert await translate_text_to_russian(failing_client, "Fallback English") == "Fallback English"

    # Verify bot limits cmd_codes, menu:news, and poll bursts to latest 2
    settings = Settings(
        telegram_bot_token="123456:TESTTOKEN",
        db_path=tmp_path / "bot_limits.db",
        max_redeem_codes=2,
        max_picture_news=2,
        news_language="ru",
    )
    storage = Storage(settings.db_path)
    storage.upsert_subscriber(101)

    five_codes = [
        RedeemCode("CODE1", "Reward 1", "MrBelieverHub"),
        RedeemCode("CODE2", "Reward 2", "MrBelieverHub"),
        RedeemCode("CODE3", "Reward 3", "MrBelieverHub"),
        RedeemCode("CODE4", "Reward 4", "Beebom"),
        RedeemCode("CODE5", "Reward 5", "Beebom"),
    ]
    four_news = [
        NewsItem(
            f"n{i}",
            f"Прогнозы {i}-й недели Winter Wonders",
            f"https://mrbelieverhub.com/fc-mobile-news/winter-wonders-week-{i}",
            "Upcoming Players",
            "MrBelieverHub",
            published_at=f"2026-12-2{i}",
            image_url=f"https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/w{i}.jpg",
            summary=f"Предстоящие игроки {i}-й недели",
        )
        for i in range(1, 5)
    ]

    bot = FCMobileBot(
        settings,
        storage=storage,
        news_fetcher=SimpleNamespace(fetch_all=AsyncMock(return_value=four_news)),
        codes_fetcher=SimpleNamespace(fetch_all=AsyncMock(return_value=five_codes)),
    )
    fake_context = SimpleNamespace(
        args=[],
        bot=SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock()),
    )

    try:
        # /codes sends only the latest 2 codes (CODE1 & CODE2), not CODE3..CODE5
        reply_mock = AsyncMock()
        upd_codes = SimpleNamespace(message=SimpleNamespace(reply_text=reply_mock))
        await bot.cmd_codes(upd_codes, fake_context)
        codes_text = reply_mock.call_args.args[0]
        assert "CODE1" in codes_text and "CODE2" in codes_text
        assert "CODE3" not in codes_text and "CODE5" not in codes_text

        # /news loads only 2 picture news items (counter shows 1/2, not 1/4)
        upd_news = SimpleNamespace(
            effective_chat=SimpleNamespace(id=101),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        await bot.cmd_news(upd_news, fake_context)
        photo_caption = fake_context.bot.send_photo.call_args.kwargs["caption"]
        assert "1/2" in photo_caption
        assert "Прогнозы 4-й недели Winter Wonders" in photo_caption

        # Polling a newly added old code at bottom of Beebom (index 5) does NOT spam an alert
        bot.codes_fetcher = SimpleNamespace(
            fetch_all=AsyncMock(return_value=[*five_codes, RedeemCode("OLD_BOTTOM", "Old", "Beebom")])
        )
        await bot.job_poll_codes(fake_context)
        assert fake_context.bot.send_message.call_count == 0

        # Polling a brand-new code at the top (index 0) DOES alert
        bot.codes_fetcher = SimpleNamespace(
            fetch_all=AsyncMock(return_value=[RedeemCode("FRESH_TOP", "500 Shards", "MrBelieverHub"), *five_codes])
        )
        await bot.job_poll_codes(fake_context)
        assert fake_context.bot.send_message.call_count == 1
        assert "FRESH_TOP" in fake_context.bot.send_message.call_args.kwargs["text"]
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_upcoming_next_week_players_news_filter_parser_and_storage(tmp_path):
    # 1. Keeps upcoming next-week players AND next-season/gameplay changes; rejects guides, trivia, sales & votes
    assert is_upcoming_players_news("Winter Wonders Week 3 Predictions – FC Mobile 27") is True
    assert is_upcoming_players_news("Winter Wonders Draft E/F, Week 4 Box & New Year Leaks – FC Mobile 27") is True
    assert is_upcoming_players_news("Winter Wonders Confirmed Week 2 Players, Draft E & New Leaks – FC Mobile 27") is True
    assert is_upcoming_players_news("FC Mobile Shapeshifters Week 2 Leaks, Rewards and Draft Players") is True
    assert is_upcoming_players_news("Rivals Week 3 Confirmed Icons & Live Players – FC Mobile 27") is True
    assert is_upcoming_players_news("TOTY Week 1 Upcoming Players Revealed – FC Mobile 27") is True

    assert is_season_change_news("New Beta, PlayStyles, Heroes & New Year 2027 Leaks – FC Mobile 27") is True
    assert is_season_change_news("FC Mobile PlayStyle Edit & PlayStyles Draft Leaks – FC Mobile 27") is True
    assert is_season_change_news("EA SPORTS FC™ Mobile - FC Mobile 27 Update - Patch Notes") is True
    assert is_season_change_news("EA SPORTS FC Mobile - Limited Beta") is True

    assert is_relevant_news("Winter Sale Box B (20× 124 OVR), Draft B, Christmas Codes & TOTY Concept – FC Mobile 27") is False
    assert is_relevant_news("Rank Up Points Guide In Winter Wonders – FC Mobile 27") is False
    assert is_relevant_news("FC Mobile 27 Shapeshifters Trivia Answers (Days 1–14)") is False
    assert is_relevant_news("Rivals Event Pros & Cons – FC Mobile 27") is False
    assert is_relevant_news("Vote Now for the EA SPORTS FC™ Team of the Year") is False

    # 2. WP REST API parser extracts concise short bullets (no long prose) & pictures for both categories
    wp_posts = [
        {
            "slug": "winter-wonders-week-3-predictions",
            "date": "2026-12-29T10:00:00",
            "link": "https://backup.mrbelieverhub.com/winter-wonders-week-3-predictions/",
            "title": {"rendered": "Winter Wonders Week 3 Predictions – FC Mobile 27"},
            "excerpt": {
                "rendered": "<p>Long intro text that should not bloat the caption when bullets exist.</p>"
            },
            "_embedded": {
                "wp:featuredmedia": [
                    {"source_url": "https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/w3_banner.jpg"}
                ]
            },
            "content": {
                "rendered": (
                    "<p>WHAT IS UP Believers! Very long narrative paragraph that must NOT appear.</p>"
                    "<h2>❄️ Winter Wonders Week 3 Teaser &amp; Predicted Trio</h2>"
                    "<img src='https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/w3_trio.jpg' />"
                    "<table>"
                    "<tr><th>Player</th><th>OVR / Pos</th><th>Expected Release</th></tr>"
                    "<tr><td>Petr Čech</td><td>124 GK</td><td>Draft E (Dec 31) — 62,200 Shards</td></tr>"
                    "<tr><td>Marek Hamšík</td><td>124 CM</td><td>Week 3 Box Card</td></tr>"
                    "<tr><td>Kolo Touré</td><td>123 CB</td><td>Draft F (Jan 3) — 21,160 Shards</td></tr>"
                    "</table>"
                    "<h2>🎟️ Draft E &amp; F</h2>"
                    "<table>"
                    "<tr><th>Draft</th><th>Player</th><th>OVR</th></tr>"
                    "<tr><td>Draft E (Dec 31)</td><td>Petr Čech</td><td>124 GK</td></tr>"
                    "<tr><td>Draft E (Dec 31)</td><td>Frenkie de Jong</td><td>123 CM</td></tr>"
                    "</table>"
                    "<h2>🎆 New Year Countdown &amp; Extra Time</h2>"
                    "<p>Day 1 login bonus: 500 Rank Up Points.</p>"
                    "<img src='https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/ny_countdown.jpg' />"
                    "<h2>📌 Related Guides &amp; Latest Video</h2>"
                    "<ul><li>Check our Rank Up Points Guide!</li></ul>"
                )
            },
        },
        {
            "slug": "beta-playstyles-heroes-new-year-leaks",
            "date": "2026-12-21T10:00:00",
            "title": {"rendered": "New Beta, PlayStyles, Heroes &amp; New Year 2027 Leaks – FC Mobile 27"},
            "excerpt": {"rendered": "<p>Beta changes.</p>"},
            "_embedded": {
                "wp:featuredmedia": [
                    {"source_url": "https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/beta_banner.jpg"}
                ]
            },
            "content": {
                "rendered": (
                    "<h2>🧪 New FC Mobile Beta Features Leak</h2>"
                    "<img src='https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/beta_screen.jpg' />"
                    "<ul>"
                    "<li>Spectator Mode with Room: Create a room and watch live matches</li>"
                    "<li>New PlayStyles: Technical &amp; Cross Claimer</li>"
                    "</ul>"
                )
            },
        },
        {
            "slug": "fc-mobile-rank-up-points-guide-2026",
            "date": "2026-12-24T10:00:00",
            "title": {"rendered": "Rank Up Points Guide In Winter Wonders – FC Mobile 27"},
            "excerpt": {"rendered": "<p>How to farm Rank Up Points.</p>"},
            "content": {"rendered": "<p>Guide content.</p>"},
        },
    ]

    parsed = parse_mrbeliever_wp_posts(wp_posts, upcoming_only=True)
    assert len(parsed) == 2
    item, season_item = parsed[0], parsed[1]

    assert item.category == "Upcoming Players"
    assert item.url == "https://mrbelieverhub.com/fc-mobile-news/winter-wonders-week-3-predictions"
    assert item.image_url == "https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/w3_banner.jpg"
    assert item.extra_images == ("https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/w3_trio.jpg",)
    assert "Petr Čech" in item.body and item.body.count("Petr Čech") == 1  # deduplicated across tables
    assert "Frenkie de Jong" in item.body
    assert "WHAT IS UP Believers" not in item.body
    assert "Very long narrative paragraph" not in item.body
    assert "New Year Countdown" not in item.body
    assert "Rank Up Points Guide" not in item.body
    assert item.summary == ""  # no duplicate prose summary when bullets exist

    assert season_item.category == "Season Changes"
    assert "Spectator Mode with Room" in season_item.body
    assert season_item.extra_images == ("https://backup.mrbelieverhub.com/wp-content/uploads/2026/12/beta_screen.jpg",)

    # Keyboard has NO 'Read Full Story' long-text button, only Photos & navigation
    kb = news_browser_keyboard(item, index=0, total=2)
    button_texts = [btn.text for row in kb.inline_keyboard for btn in row]
    assert not any("Read Full Story" in txt for txt in button_texts)
    assert any("All Photos (1)" in txt for txt in button_texts)

    # Caption is concise and has no 'Read Full Story' hint
    cap = format_news_card_caption(item, index=0, total=2)
    assert "Read Full Story" not in cap
    assert "• Petr Čech" in cap

    # 3. /news ignores old non-relevant EA Official articles and displays Upcoming Players + Season Changes with pictures
    settings = Settings(telegram_bot_token="123456:TESTTOKEN", db_path=tmp_path / "upcoming_only.db")
    storage = Storage(settings.db_path)
    try:
        old_ea_article = NewsItem(
            item_id="old_ea",
            title="Vote Now for the EA SPORTS FC Team of the Year",
            url="https://www.ea.com/games/ea-sports-fc/fc-mobile/news/toty-vote",
            category="Official News",
            source="EA Official",
            published_at="2026-12-30",
            image_url="https://drop-assets.ea.com/images/toty.jpg",
            summary="Vote now.",
        )
        storage.record_news([old_ea_article])

        bot = FCMobileBot(
            settings,
            storage=storage,
            news_fetcher=SimpleNamespace(fetch_all=AsyncMock(return_value=[item, season_item])),
        )
        fake_context = SimpleNamespace(
            args=[],
            bot=SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock()),
        )
        upd_news = SimpleNamespace(
            effective_chat=SimpleNamespace(id=303),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        await bot.cmd_news(upd_news, fake_context)
        assert fake_context.bot.send_photo.call_count == 1
        sent_caption = fake_context.bot.send_photo.call_args.kwargs["caption"]
        assert "Upcoming Players" in sent_caption
        assert "Winter Wonders Week 3 Predictions" in sent_caption
        assert "Petr Čech" in sent_caption
        assert "Vote Now" not in sent_caption
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_fcmobileforum_top10_parser_storage_formatting_and_bot(tmp_path):
    # 1. Verify Next.js RSC split-chunk parsing (including UTF-8 accents & top-10 slicing)
    chunk_a = (
        '28:["$","$L31",null,{"categoryValue":"top-10","position":"ST","basePath":"/top-20","initialPlayers":['
        '{"id":"ST-top-10-1","name":"Dembélé","image":"https://cdn.fcmobileforum.com/players/231443_UTOTS26_LIVE_f3119ecf.png",'
        '"position":"ST","rank":1,"marketValue":"150000","weakFoot":5,"skillMoves":5,"updatedDate":"25 December 2026","cardId":"24044726","preferredFoot":"Left"},'
        '{"id":"ST-top-10-2","name":"Ronaldo","image":"https://cdn.fcmobileforum.com/players/237064_BD27_ICON_2_fea01ca0.png",'
    )
    chunk_b = (
        '"position":"ST","rank":2,"marketValue":"67505","weakFoot":5,"skillMoves":5,"updatedDate":"25 December 2026","cardId":"30922856","preferredFoot":"Right"},'
        '{"id":"ST-top-10-3","name":"Pelé","image":"https://cdn.fcmobileforum.com/players/237068_RV27_ICON_4726c88a.png",'
        '"position":"ST","rank":3,"marketValue":"62445","weakFoot":4,"skillMoves":5,"updatedDate":"25 December 2026","cardId":"30924048","preferredFoot":"Right"}'
        ']}]'
    )
    import json

    sample_html = (
        "<html><body>"
        f"<script>self.__next_f.push([1,{json.dumps(chunk_a)}])</script>"
        f"<script>self.__next_f.push([1,{json.dumps(chunk_b)}])</script>"
        "</body></html>"
    )
    parsed = parse_fcmobileforum_top10_html(sample_html, "st", limit=10)
    assert len(parsed) == 3
    assert parsed[0].rank == 1 and parsed[0].name == "Dembélé"
    assert parsed[0].program == "UTOTS 26"
    assert parsed[0].shard_value == 150000
    assert parsed[0].image_url == "https://fcmobileforum.com/api/og/player/24044726"
    assert parsed[1].name == "Ronaldo" and parsed[1].program == "Ballon d'Or 27 Icon"
    assert parsed[2].name == "Pelé" and parsed[2].program == "Rivals 27 Icon"
    assert humanize_fcmf_program_from_image("https://cdn.fcmobileforum.com/players/4000_WW27_ICON_31f30b93.png") == "Winter Wonders 27 Icon"

    # 2. Verify main menu includes "Top 10 Players" and does not include "Event Shards"
    menu_kb = main_menu_keyboard()
    menu_buttons = [(btn.text, btn.callback_data) for row in menu_kb.inline_keyboard for btn in row]
    assert any("Top 10 Players" in text and cb == "menu:top10" for text, cb in menu_buttons)
    assert not any("Event Shards" in text or cb == "menu:shards" for text, cb in menu_buttons)

    # 3. Verify formatting & keyboards
    list_text = format_top10_list("ST", parsed)
    assert "Top 10 Strikers (ST)" in list_text
    assert "FC Mobile Forum" in list_text
    assert "Dembélé" in list_text and "150,000" in list_text
    assert "Ronaldo" in list_text and "Ballon d&#x27;Or 27 Icon" in list_text

    pos_kb = top10_list_keyboard("ST")
    pos_labels = [btn.text for row in pos_kb.inline_keyboard for btn in row]
    assert "✅ ST" in pos_labels and "CB" in pos_labels and "GK" in pos_labels

    card_cap = format_top10_card_caption(parsed[0], index=0, total=3)
    assert "#1 — Dembélé" in card_cap
    assert "150,000 Star Shards" in card_cap
    assert len(card_cap) <= 1024

    # 4. Verify FC Mobile Forum style grid JPEG image renderer produces a valid high-res JPEG
    grid_jpeg = render_top10_grid_image("ST", parsed)
    assert grid_jpeg[:2] == b"\xff\xd8" and len(grid_jpeg) > 5000

    # 5. Storage persistence & bot handlers (/top10, menu:top10, top10:pos:CB, top10:cards:ST:0)
    cb_entry = TopPlayerEntry(
        position="CB",
        rank=1,
        name="Cannavaro",
        card_id="30922826",
        program="Ballon d'Or 27 Icon",
        shard_value=58500,
        weak_foot=3,
        skill_moves=2,
        preferred_foot="Right",
        image_url="https://fcmobileforum.com/api/og/player/30922826",
        render_url="https://cdn.fcmobileforum.com/players/239064_BD27_ICON_ab3cdb39.png",
        updated_date="28 December 2026",
    )

    settings = Settings(telegram_bot_token="123456:TESTTOKEN", db_path=tmp_path / "top10.db")
    storage = Storage(settings.db_path)
    fake_top10_fetcher = SimpleNamespace(
        fetch_position=AsyncMock(side_effect=lambda pos, limit=10: parsed if pos == "ST" else [cb_entry]),
        fetch_all=AsyncMock(return_value=[*parsed, cb_entry]),
    )
    fake_top10_renderer = SimpleNamespace(
        render=AsyncMock(side_effect=lambda pos, items, force_refresh=False: render_top10_grid_image(pos, items)),
    )
    bot = FCMobileBot(
        settings,
        storage=storage,
        top10_fetcher=fake_top10_fetcher,
        top10_renderer=fake_top10_renderer,
    )
    fake_context = SimpleNamespace(
        args=[],
        bot=SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock()),
    )

    try:
        # /top10 sends the FC Mobile Forum picture grid via send_photo & caches ST in SQLite
        upd_cmd = SimpleNamespace(
            effective_chat=SimpleNamespace(id=404),
            message=SimpleNamespace(reply_text=AsyncMock()),
        )
        await bot.cmd_top10(upd_cmd, fake_context)
        assert fake_context.bot.send_photo.call_count == 1
        cmd_photo_kwargs = fake_context.bot.send_photo.call_args.kwargs
        assert isinstance(cmd_photo_kwargs["photo"], bytes) and cmd_photo_kwargs["photo"][:2] == b"\xff\xd8"
        assert "Top 10 Strikers (ST)" in cmd_photo_kwargs["caption"]
        assert len(storage.list_top10_players("ST")) == 3

        # Callback menu:top10 from text menu sends the picture grid
        query_menu = SimpleNamespace(
            data="menu:top10",
            answer=AsyncMock(),
            edit_message_media=AsyncMock(),
            message=SimpleNamespace(photo=[]),
        )
        await bot.on_callback(
            SimpleNamespace(callback_query=query_menu, effective_chat=SimpleNamespace(id=404)),
            fake_context,
        )
        assert fake_context.bot.send_photo.call_count == 2

        # Callback top10:pos:CB from an existing photo grid edits the photo in-place with CB grid
        edit_media_cb = AsyncMock()
        query_cb = SimpleNamespace(
            data="top10:pos:CB",
            answer=AsyncMock(),
            edit_message_media=edit_media_cb,
            message=SimpleNamespace(photo=[object()]),
        )
        await bot.on_callback(
            SimpleNamespace(callback_query=query_cb, effective_chat=SimpleNamespace(id=404)),
            fake_context,
        )
        assert edit_media_cb.call_count == 1
        media_arg = edit_media_cb.call_args.kwargs["media"]
        assert "Top 10 Center Backs (CB)" in media_arg.caption

        # Callback top10:cards:ST:0 edits media in-place to individual OG full-stat card
        edit_media_card = AsyncMock()
        query_cards = SimpleNamespace(
            data="top10:cards:ST:0",
            answer=AsyncMock(),
            edit_message_media=edit_media_card,
            message=SimpleNamespace(photo=[object()]),
        )
        await bot.on_callback(
            SimpleNamespace(callback_query=query_cards, effective_chat=SimpleNamespace(id=404)),
            fake_context,
        )
        assert edit_media_card.call_count == 1
        card_media = edit_media_card.call_args.kwargs["media"]
        assert card_media.media == "https://fcmobileforum.com/api/og/player/24044726"
        assert "#1 — Dembélé" in card_media.caption
    finally:
        storage.close()



