"""Data fetchers for EA Sports FC Mobile news, events, redeem codes, and RenderZ players."""

from fc_bot.fetchers.codes_fetcher import CodesFetcher, parse_redeem_codes_html
from fc_bot.fetchers.news_fetcher import (
    NewsFetcher,
    is_relevant_news,
    is_season_change_news,
    is_upcoming_players_news,
    parse_ea_news_html,
    parse_mrbeliever_wp_posts,
    parse_rss_feed,
)
from fc_bot.fetchers.players_fetcher import (
    PlayersFetcher,
    parse_renderz_home_latest,
    parse_renderz_player_detail,
    parse_renderz_players_page,
)

__all__ = [
    "CodesFetcher",
    "NewsFetcher",
    "PlayersFetcher",
    "is_relevant_news",
    "is_season_change_news",
    "is_upcoming_players_news",
    "parse_ea_news_html",
    "parse_mrbeliever_wp_posts",
    "parse_redeem_codes_html",
    "parse_renderz_home_latest",
    "parse_renderz_player_detail",
    "parse_renderz_players_page",
    "parse_rss_feed",
]
