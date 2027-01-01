from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from fc_bot.models import EventCountdown, NewsItem, PlayerCard, RedeemCode, Subscriber, TopPlayerEntry

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")


def _has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text or ""))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Storage:
    """SQLite persistence for subscribers, seen news, redeem codes, and event countdowns."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS subscribers (
                    chat_id INTEGER PRIMARY KEY,
                    news_enabled INTEGER NOT NULL DEFAULT 1,
                    codes_enabled INTEGER NOT NULL DEFAULT 1,
                    resets_enabled INTEGER NOT NULL DEFAULT 1,
                    players_enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS seen_news (
                    item_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    category TEXT NOT NULL,
                    source TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    extra_images TEXT NOT NULL DEFAULT '[]',
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS redeem_codes (
                    code TEXT PRIMARY KEY,
                    reward TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    source_rank INTEGER NOT NULL DEFAULT 9999,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    ends_at_utc TEXT NOT NULL,
                    notified_24h INTEGER NOT NULL DEFAULT 0,
                    notified_1h INTEGER NOT NULL DEFAULT 0,
                    notified_end INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS seen_players (
                    asset_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    card_name TEXT NOT NULL,
                    ovr INTEGER NOT NULL,
                    position TEXT NOT NULL,
                    program TEXT NOT NULL DEFAULT '',
                    event_tag TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL DEFAULT '',
                    pac INTEGER NOT NULL DEFAULT 0,
                    sho INTEGER NOT NULL DEFAULT 0,
                    pas INTEGER NOT NULL DEFAULT 0,
                    dri INTEGER NOT NULL DEFAULT 0,
                    def_stat INTEGER NOT NULL DEFAULT 0,
                    phy INTEGER NOT NULL DEFAULT 0,
                    skill_moves INTEGER NOT NULL DEFAULT 0,
                    weak_foot INTEGER NOT NULL DEFAULT 0,
                    preferred_foot TEXT NOT NULL DEFAULT '',
                    work_rate TEXT NOT NULL DEFAULT '',
                    height_cm INTEGER NOT NULL DEFAULT 0,
                    meta_rating REAL NOT NULL DEFAULT 0.0,
                    base_price INTEGER NOT NULL DEFAULT 0,
                    shard_cost INTEGER NOT NULL DEFAULT 0,
                    shard_sell INTEGER NOT NULL DEFAULT 0,
                    auctionable INTEGER NOT NULL DEFAULT 1,
                    playstyles TEXT NOT NULL DEFAULT '[]',
                    detailed_stats TEXT NOT NULL DEFAULT '{}',
                    added_at TEXT NOT NULL DEFAULT '',
                    in_event INTEGER NOT NULL DEFAULT 0,
                    in_latest INTEGER NOT NULL DEFAULT 0,
                    in_top INTEGER NOT NULL DEFAULT 0,
                    event_rank INTEGER NOT NULL DEFAULT 9999,
                    latest_rank INTEGER NOT NULL DEFAULT 9999,
                    top_rank INTEGER NOT NULL DEFAULT 9999,
                    fetched_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS top10_players (
                    position TEXT NOT NULL,
                    rank INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    card_id TEXT NOT NULL DEFAULT '',
                    program TEXT NOT NULL DEFAULT '',
                    shard_value INTEGER NOT NULL DEFAULT 0,
                    weak_foot INTEGER NOT NULL DEFAULT 0,
                    skill_moves INTEGER NOT NULL DEFAULT 0,
                    preferred_foot TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL DEFAULT '',
                    render_url TEXT NOT NULL DEFAULT '',
                    updated_date TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'FC Mobile Forum',
                    fetched_at TEXT NOT NULL,
                    PRIMARY KEY (position, rank)
                );

                CREATE TABLE IF NOT EXISTS bot_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._migrate_schema()

    def _migrate_schema(self) -> None:
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(seen_news)").fetchall()
        }
        if "image_url" not in cols:
            self._conn.execute("ALTER TABLE seen_news ADD COLUMN image_url TEXT NOT NULL DEFAULT ''")
        if "body" not in cols:
            self._conn.execute("ALTER TABLE seen_news ADD COLUMN body TEXT NOT NULL DEFAULT ''")
        if "extra_images" not in cols:
            self._conn.execute("ALTER TABLE seen_news ADD COLUMN extra_images TEXT NOT NULL DEFAULT '[]'")
        sub_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(subscribers)").fetchall()
        }
        if "players_enabled" not in sub_cols:
            self._conn.execute("ALTER TABLE subscribers ADD COLUMN players_enabled INTEGER NOT NULL DEFAULT 1")
        player_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(seen_players)").fetchall()
        }
        if "event_tag" not in player_cols:
            self._conn.execute("ALTER TABLE seen_players ADD COLUMN event_tag TEXT NOT NULL DEFAULT ''")
        if "shard_cost" not in player_cols:
            self._conn.execute("ALTER TABLE seen_players ADD COLUMN shard_cost INTEGER NOT NULL DEFAULT 0")
        if "shard_sell" not in player_cols:
            self._conn.execute("ALTER TABLE seen_players ADD COLUMN shard_sell INTEGER NOT NULL DEFAULT 0")
        if "in_event" not in player_cols:
            self._conn.execute("ALTER TABLE seen_players ADD COLUMN in_event INTEGER NOT NULL DEFAULT 0")
        if "event_rank" not in player_cols:
            self._conn.execute("ALTER TABLE seen_players ADD COLUMN event_rank INTEGER NOT NULL DEFAULT 9999")
        code_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(redeem_codes)").fetchall()
        }
        if "source_rank" not in code_cols:
            self._conn.execute("ALTER TABLE redeem_codes ADD COLUMN source_rank INTEGER NOT NULL DEFAULT 9999")

    # --- Bot metadata ---

    def get_meta(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM bot_meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                "INSERT INTO bot_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # --- Subscribers ---

    def upsert_subscriber(
        self,
        chat_id: int,
        *,
        news_enabled: bool = True,
        codes_enabled: bool = True,
        resets_enabled: bool = True,
        players_enabled: bool = True,
    ) -> Subscriber:
        existing = self.get_subscriber(chat_id)
        if existing is not None:
            return existing
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO subscribers
                (chat_id, news_enabled, codes_enabled, resets_enabled, players_enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    int(news_enabled),
                    int(codes_enabled),
                    int(resets_enabled),
                    int(players_enabled),
                    now,
                ),
            )
        return Subscriber(
            chat_id=chat_id,
            news_enabled=news_enabled,
            codes_enabled=codes_enabled,
            resets_enabled=resets_enabled,
            players_enabled=players_enabled,
            created_at=now,
        )

    def get_subscriber(self, chat_id: int) -> Subscriber | None:
        row = self._conn.execute(
            "SELECT chat_id, news_enabled, codes_enabled, resets_enabled, players_enabled, created_at "
            "FROM subscribers WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        if not row:
            return None
        return Subscriber(
            chat_id=row["chat_id"],
            news_enabled=bool(row["news_enabled"]),
            codes_enabled=bool(row["codes_enabled"]),
            resets_enabled=bool(row["resets_enabled"]),
            players_enabled=bool(row["players_enabled"]),
            created_at=row["created_at"],
        )

    def update_subscriber_prefs(
        self,
        chat_id: int,
        *,
        news_enabled: bool | None = None,
        codes_enabled: bool | None = None,
        resets_enabled: bool | None = None,
        players_enabled: bool | None = None,
    ) -> Subscriber:
        sub = self.upsert_subscriber(chat_id)
        new_news = sub.news_enabled if news_enabled is None else news_enabled
        new_codes = sub.codes_enabled if codes_enabled is None else codes_enabled
        new_resets = sub.resets_enabled if resets_enabled is None else resets_enabled
        new_players = sub.players_enabled if players_enabled is None else players_enabled
        with self._conn:
            self._conn.execute(
                """
                UPDATE subscribers
                SET news_enabled = ?, codes_enabled = ?, resets_enabled = ?, players_enabled = ?
                WHERE chat_id = ?
                """,
                (int(new_news), int(new_codes), int(new_resets), int(new_players), chat_id),
            )
        return Subscriber(
            chat_id=chat_id,
            news_enabled=new_news,
            codes_enabled=new_codes,
            resets_enabled=new_resets,
            players_enabled=new_players,
            created_at=sub.created_at,
        )

    def remove_subscriber(self, chat_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM subscribers WHERE chat_id = ?", (chat_id,))
        return cur.rowcount > 0

    def list_subscribers(
        self,
        *,
        news_only: bool = False,
        codes_only: bool = False,
        resets_only: bool = False,
        players_only: bool = False,
    ) -> list[Subscriber]:
        clauses: list[str] = []
        if news_only:
            clauses.append("news_enabled = 1")
        if codes_only:
            clauses.append("codes_enabled = 1")
        if resets_only:
            clauses.append("resets_enabled = 1")
        if players_only:
            clauses.append("players_enabled = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT chat_id, news_enabled, codes_enabled, resets_enabled, players_enabled, created_at "
            f"FROM subscribers {where}"
        ).fetchall()
        return [
            Subscriber(
                chat_id=r["chat_id"],
                news_enabled=bool(r["news_enabled"]),
                codes_enabled=bool(r["codes_enabled"]),
                resets_enabled=bool(r["resets_enabled"]),
                players_enabled=bool(r["players_enabled"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    # --- News ---

    @staticmethod
    def _row_to_news_item(row: sqlite3.Row) -> NewsItem:
        raw_extra = row["extra_images"] or "[]"
        try:
            parsed_extra = json.loads(raw_extra)
            extra_images = tuple(str(u) for u in parsed_extra if isinstance(u, str) and u)
        except (json.JSONDecodeError, TypeError):
            extra_images = ()
        return NewsItem(
            item_id=row["item_id"],
            title=row["title"],
            url=row["url"],
            category=row["category"],
            source=row["source"],
            summary=row["summary"],
            published_at=row["published_at"],
            image_url=row["image_url"],
            body=row["body"],
            extra_images=extra_images,
        )

    def record_news(self, items: Iterable[NewsItem]) -> list[NewsItem]:
        """Insert news items, backfill missing media/content on existing rows, and return newly seen items."""
        now = _utc_now_iso()
        new_items: list[NewsItem] = []
        with self._conn:
            for item in items:
                extra_json = json.dumps(list(item.extra_images))
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO seen_news
                    (item_id, title, url, category, source, summary, published_at, image_url, body, extra_images, fetched_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.item_id,
                        item.title,
                        item.url,
                        item.category,
                        item.source,
                        item.summary,
                        item.published_at,
                        item.image_url,
                        item.body,
                        extra_json,
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    new_items.append(item)
                else:
                    existing = self._conn.execute(
                        """
                        SELECT title, url, category, summary, published_at, image_url, body, extra_images
                        FROM seen_news WHERE item_id = ?
                        """,
                        (item.item_id,),
                    ).fetchone()
                    if existing is not None:
                        upgrade_title = bool(
                            item.title and _has_cyrillic(item.title) and not _has_cyrillic(existing["title"])
                        )
                        new_title = item.title if upgrade_title else existing["title"]
                        new_url = (
                            item.url
                            if (upgrade_title or ("/ru/" in item.url and "/ru/" not in existing["url"]))
                            else existing["url"]
                        )
                        is_concise_curated = item.category in {"Upcoming Players", "Season Changes"}
                        new_category = item.category if (upgrade_title or is_concise_curated) else existing["category"]
                        new_summary = (
                            item.summary
                            if (
                                is_concise_curated
                                or (
                                    item.summary
                                    and (
                                        not existing["summary"]
                                        or (_has_cyrillic(item.summary) and not _has_cyrillic(existing["summary"]))
                                    )
                                )
                            )
                            else existing["summary"]
                        )
                        new_pub = (
                            item.published_at
                            if (item.published_at and not existing["published_at"])
                            else existing["published_at"]
                        )
                        new_img = (
                            item.image_url
                            if (item.image_url and not existing["image_url"])
                            else existing["image_url"]
                        )
                        new_body = (
                            item.body
                            if (
                                item.body
                                and (
                                    is_concise_curated
                                    or not existing["body"]
                                    or (_has_cyrillic(item.body) and not _has_cyrillic(existing["body"]))
                                )
                            )
                            else existing["body"]
                        )
                        new_extra = (
                            extra_json
                            if (item.extra_images and (not existing["extra_images"] or existing["extra_images"] == "[]"))
                            else existing["extra_images"]
                        )
                        if (
                            new_title != existing["title"]
                            or new_url != existing["url"]
                            or new_category != existing["category"]
                            or new_summary != existing["summary"]
                            or new_pub != existing["published_at"]
                            or new_img != existing["image_url"]
                            or new_body != existing["body"]
                            or new_extra != existing["extra_images"]
                        ):
                            self._conn.execute(
                                """
                                UPDATE seen_news
                                SET title = ?, url = ?, category = ?, summary = ?, published_at = ?, image_url = ?, body = ?, extra_images = ?
                                WHERE item_id = ?
                                """,
                                (
                                    new_title,
                                    new_url,
                                    new_category,
                                    new_summary,
                                    new_pub,
                                    new_img,
                                    new_body,
                                    new_extra,
                                    item.item_id,
                                ),
                            )
        return new_items

    def get_recent_news(
        self,
        limit: int = 8,
        *,
        with_image_only: bool = False,
        category: str | None = None,
        categories: Iterable[str] | None = None,
    ) -> list[NewsItem]:
        clauses: list[str] = []
        params: list[object] = []
        if with_image_only:
            clauses.append("image_url != ''")
        cat_list = [c for c in (categories or []) if c]
        if category:
            cat_list.append(category)
        if cat_list:
            placeholders = ", ".join("?" for _ in cat_list)
            clauses.append(f"category IN ({placeholders})")
            params.extend(cat_list)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"""
            SELECT item_id, title, url, category, source, summary, published_at, image_url, body, extra_images
            FROM seen_news
            {where}
            ORDER BY
                CASE WHEN image_url != '' THEN 0 ELSE 1 END ASC,
                published_at DESC,
                fetched_at DESC,
                rowid ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [self._row_to_news_item(r) for r in rows]

    def get_news_by_id(self, item_id: str) -> NewsItem | None:
        row = self._conn.execute(
            """
            SELECT item_id, title, url, category, source, summary, published_at, image_url, body, extra_images
            FROM seen_news
            WHERE item_id = ?
            """,
            (item_id,),
        ).fetchone()
        return self._row_to_news_item(row) if row else None

    # --- Redeem codes ---

    def record_codes(self, codes: Iterable[RedeemCode], *, refresh_ranks: bool = False) -> list[RedeemCode]:
        """Upsert active redeem codes, maintain newest-first source ranking, and return newly discovered active codes."""
        code_list = list(codes)
        now = _utc_now_iso()
        new_codes: list[RedeemCode] = []
        with self._conn:
            if refresh_ranks and code_list:
                self._conn.execute("UPDATE redeem_codes SET source_rank = 9999 WHERE source != 'Manual'")
            for idx, item in enumerate(code_list):
                norm_code = item.code.strip().upper()
                if not norm_code:
                    continue
                existing = self._conn.execute(
                    "SELECT code, status, reward, source FROM redeem_codes WHERE code = ?",
                    (norm_code,),
                ).fetchone()
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO redeem_codes
                        (code, reward, source, status, source_rank, first_seen_at, last_seen_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (norm_code, item.reward, item.source, item.status, idx, now, now),
                    )
                    if item.status == "active":
                        new_codes.append(
                            RedeemCode(
                                code=norm_code,
                                reward=item.reward,
                                source=item.source,
                                status="active",
                                first_seen_at=now,
                                last_seen_at=now,
                            )
                        )
                else:
                    # Update reward if previously generic, and refresh rank & last_seen_at.
                    better_reward = (
                        item.reward
                        if item.reward and item.reward.lower() not in {"reward", "in-game reward", "free reward"}
                        else existing["reward"]
                    )
                    if item.source == "Manual":
                        self._conn.execute(
                            """
                            UPDATE redeem_codes
                            SET reward = ?, status = 'active', source = 'Manual', source_rank = 0,
                                first_seen_at = ?, last_seen_at = ?
                            WHERE code = ?
                            """,
                            (better_reward, now, now, norm_code),
                        )
                    else:
                        self._conn.execute(
                            """
                            UPDATE redeem_codes
                            SET reward = ?, source_rank = ?, last_seen_at = ?
                            WHERE code = ?
                            """,
                            (better_reward, idx, now, norm_code),
                        )
        return new_codes

    def mark_code_status(self, code: str, status: str) -> bool:
        norm_code = code.strip().upper()
        with self._conn:
            cur = self._conn.execute(
                "UPDATE redeem_codes SET status = ?, last_seen_at = ? WHERE code = ?",
                (status, _utc_now_iso(), norm_code),
            )
        return cur.rowcount > 0

    def get_active_codes(self, limit: int = 2) -> list[RedeemCode]:
        rows = self._conn.execute(
            """
            SELECT code, reward, source, status, first_seen_at, last_seen_at
            FROM redeem_codes
            WHERE status = 'active'
            ORDER BY source_rank ASC, first_seen_at DESC, rowid ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            RedeemCode(
                code=r["code"],
                reward=r["reward"],
                source=r["source"],
                status=r["status"],
                first_seen_at=r["first_seen_at"],
                last_seen_at=r["last_seen_at"],
            )
            for r in rows
        ]

    # --- Players (RenderZ) ---

    @staticmethod
    def _row_to_player(row: sqlite3.Row, *, section: str | None = None) -> PlayerCard:
        try:
            ps = tuple(str(x) for x in json.loads(row["playstyles"] or "[]") if x)
        except (json.JSONDecodeError, TypeError):
            ps = ()
        try:
            raw_stats = json.loads(row["detailed_stats"] or "{}")
            ds = tuple((str(k), int(v)) for k, v in raw_stats.items()) if isinstance(raw_stats, dict) else ()
        except (json.JSONDecodeError, TypeError, ValueError):
            ds = ()
        resolved_section = section or (
            "event" if row["in_event"] else ("latest" if row["in_latest"] else "top")
        )
        return PlayerCard(
            asset_id=int(row["asset_id"]),
            name=row["name"],
            card_name=row["card_name"],
            ovr=int(row["ovr"]),
            position=row["position"],
            program=row["program"],
            event_tag=row["event_tag"],
            section=resolved_section,
            image_url=row["image_url"],
            pac=int(row["pac"]),
            sho=int(row["sho"]),
            pas=int(row["pas"]),
            dri=int(row["dri"]),
            def_stat=int(row["def_stat"]),
            phy=int(row["phy"]),
            skill_moves=int(row["skill_moves"]),
            weak_foot=int(row["weak_foot"]),
            preferred_foot=row["preferred_foot"],
            work_rate=row["work_rate"],
            height_cm=int(row["height_cm"]),
            meta_rating=float(row["meta_rating"]),
            base_price=int(row["base_price"]),
            shard_cost=int(row["shard_cost"]),
            shard_sell=int(row["shard_sell"]),
            auctionable=bool(row["auctionable"]),
            playstyles=ps,
            detailed_stats=ds,
            added_at=row["added_at"],
        )

    def record_players(self, players: Iterable[PlayerCard]) -> list[PlayerCard]:
        """Upsert RenderZ players, refresh current event/latest/top memberships, and return newly seen players."""
        player_list = list(players)
        if not player_list:
            return []
        now = _utc_now_iso()
        new_players: list[PlayerCard] = []
        seen_new_ids: set[int] = set()

        has_event = any(p.section == "event" for p in player_list)
        has_latest = any(p.section == "latest" for p in player_list)
        has_top = any(p.section == "top" for p in player_list)

        event_rank = 0
        latest_rank = 0
        top_rank = 0
        with self._conn:
            if has_event:
                self._conn.execute("UPDATE seen_players SET in_event = 0, event_rank = 9999")
            if has_latest:
                self._conn.execute("UPDATE seen_players SET in_latest = 0, latest_rank = 9999")
            if has_top:
                self._conn.execute("UPDATE seen_players SET in_top = 0, top_rank = 9999")

            for p in player_list:
                is_event = p.section == "event"
                is_latest = p.section == "latest"
                is_top = p.section == "top"
                if is_event:
                    event_rank += 1
                    cur_event_rank = event_rank
                else:
                    cur_event_rank = 9999
                if is_latest:
                    latest_rank += 1
                    cur_latest_rank = latest_rank
                else:
                    cur_latest_rank = 9999
                if is_top:
                    top_rank += 1
                    cur_top_rank = top_rank
                else:
                    cur_top_rank = 9999

                ps_json = json.dumps(list(p.playstyles))
                ds_json = json.dumps(dict(p.detailed_stats))
                existing = self._conn.execute(
                    "SELECT asset_id, name, program, event_tag, image_url, pac, sho, pas, dri, def_stat, phy, "
                    "skill_moves, weak_foot, preferred_foot, work_rate, height_cm, meta_rating, "
                    "base_price, shard_cost, shard_sell, playstyles, detailed_stats, added_at, "
                    "in_event, in_latest, in_top, event_rank, latest_rank, top_rank "
                    "FROM seen_players WHERE asset_id = ?",
                    (p.asset_id,),
                ).fetchone()

                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO seen_players (
                            asset_id, name, card_name, ovr, position, program, event_tag, image_url,
                            pac, sho, pas, dri, def_stat, phy,
                            skill_moves, weak_foot, preferred_foot, work_rate, height_cm,
                            meta_rating, base_price, shard_cost, shard_sell, auctionable,
                            playstyles, detailed_stats, added_at,
                            in_event, in_latest, in_top, event_rank, latest_rank, top_rank, fetched_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            p.asset_id,
                            p.name,
                            p.card_name,
                            p.ovr,
                            p.position,
                            p.program,
                            p.event_tag,
                            p.image_url,
                            p.pac,
                            p.sho,
                            p.pas,
                            p.dri,
                            p.def_stat,
                            p.phy,
                            p.skill_moves,
                            p.weak_foot,
                            p.preferred_foot,
                            p.work_rate,
                            p.height_cm,
                            p.meta_rating,
                            p.base_price,
                            p.shard_cost,
                            p.shard_sell,
                            int(p.auctionable),
                            ps_json,
                            ds_json,
                            p.added_at,
                            int(is_event),
                            int(is_latest),
                            int(is_top),
                            cur_event_rank,
                            cur_latest_rank,
                            cur_top_rank,
                            now,
                        ),
                    )
                    if p.asset_id not in seen_new_ids:
                        seen_new_ids.add(p.asset_id)
                        new_players.append(p)
                else:
                    new_in_event = 1 if (is_event or existing["in_event"]) else 0
                    new_in_latest = 1 if (is_latest or existing["in_latest"]) else 0
                    new_in_top = 1 if (is_top or existing["in_top"]) else 0
                    new_e_rank = cur_event_rank if is_event else existing["event_rank"]
                    new_l_rank = cur_latest_rank if is_latest else existing["latest_rank"]
                    new_t_rank = cur_top_rank if is_top else existing["top_rank"]
                    self._conn.execute(
                        """
                        UPDATE seen_players SET
                            name = ?,
                            program = ?,
                            event_tag = ?,
                            image_url = ?,
                            pac = ?, sho = ?, pas = ?, dri = ?, def_stat = ?, phy = ?,
                            skill_moves = ?, weak_foot = ?, preferred_foot = ?, work_rate = ?, height_cm = ?,
                            meta_rating = ?, base_price = ?, shard_cost = ?, shard_sell = ?, auctionable = ?,
                            playstyles = ?, detailed_stats = ?, added_at = ?,
                            in_event = ?, in_latest = ?, in_top = ?,
                            event_rank = ?, latest_rank = ?, top_rank = ?, fetched_at = ?
                        WHERE asset_id = ?
                        """,
                        (
                            p.name if len(p.name) >= len(existing["name"]) else existing["name"],
                            p.program or existing["program"],
                            p.event_tag or existing["event_tag"],
                            p.image_url or existing["image_url"],
                            p.pac or existing["pac"],
                            p.sho or existing["sho"],
                            p.pas or existing["pas"],
                            p.dri or existing["dri"],
                            p.def_stat or existing["def_stat"],
                            p.phy or existing["phy"],
                            p.skill_moves or existing["skill_moves"],
                            p.weak_foot or existing["weak_foot"],
                            p.preferred_foot or existing["preferred_foot"],
                            p.work_rate or existing["work_rate"],
                            p.height_cm or existing["height_cm"],
                            p.meta_rating or existing["meta_rating"],
                            p.base_price or existing["base_price"],
                            p.shard_cost or existing["shard_cost"],
                            p.shard_sell or existing["shard_sell"],
                            int(p.auctionable),
                            ps_json if p.playstyles else existing["playstyles"],
                            ds_json if p.detailed_stats else existing["detailed_stats"],
                            p.added_at or existing["added_at"],
                            new_in_event,
                            new_in_latest,
                            new_in_top,
                            new_e_rank,
                            new_l_rank,
                            new_t_rank,
                            now,
                            p.asset_id,
                        ),
                    )
        return new_players

    def list_players(self, *, section: str = "event", limit: int = 100) -> list[PlayerCard]:
        if section == "event":
            rows = self._conn.execute(
                """
                SELECT * FROM seen_players
                WHERE in_event = 1
                ORDER BY event_rank ASC, ovr DESC, shard_cost DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        elif section == "top":
            rows = self._conn.execute(
                """
                SELECT * FROM seen_players
                WHERE in_top = 1
                ORDER BY top_rank ASC, ovr DESC, shard_cost DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT * FROM seen_players
                WHERE in_latest = 1
                ORDER BY latest_rank ASC, ovr DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_player(r, section=section) for r in rows]

    def get_player_by_id(self, asset_id: int) -> PlayerCard | None:
        row = self._conn.execute(
            "SELECT * FROM seen_players WHERE asset_id = ?",
            (asset_id,),
        ).fetchone()
        return self._row_to_player(row) if row else None

    # --- Top 10 Players (FC Mobile Forum) ---

    @staticmethod
    def _row_to_top10_player(row: sqlite3.Row) -> TopPlayerEntry:
        return TopPlayerEntry(
            position=row["position"],
            rank=int(row["rank"]),
            name=row["name"],
            card_id=row["card_id"],
            program=row["program"],
            shard_value=int(row["shard_value"]),
            weak_foot=int(row["weak_foot"]),
            skill_moves=int(row["skill_moves"]),
            preferred_foot=row["preferred_foot"],
            image_url=row["image_url"],
            render_url=row["render_url"],
            updated_date=row["updated_date"],
            source=row["source"],
        )

    def record_top10_players(self, entries: Iterable[TopPlayerEntry]) -> int:
        """Replace cached Top 10 players for each position present in `entries`."""
        items = list(entries)
        if not items:
            return 0
        now = _utc_now_iso()
        by_pos: dict[str, list[TopPlayerEntry]] = {}
        for item in items:
            pos = item.position.strip().upper()
            if not pos:
                continue
            by_pos.setdefault(pos, []).append(item)

        count = 0
        with self._conn:
            for pos, pos_items in by_pos.items():
                self._conn.execute("DELETE FROM top10_players WHERE position = ?", (pos,))
                for item in sorted(pos_items, key=lambda e: e.rank):
                    self._conn.execute(
                        """
                        INSERT INTO top10_players (
                            position, rank, name, card_id, program, shard_value,
                            weak_foot, skill_moves, preferred_foot,
                            image_url, render_url, updated_date, source, fetched_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pos,
                            int(item.rank),
                            item.name,
                            item.card_id,
                            item.program,
                            int(item.shard_value),
                            int(item.weak_foot),
                            int(item.skill_moves),
                            item.preferred_foot,
                            item.image_url,
                            item.render_url,
                            item.updated_date,
                            item.source or "FC Mobile Forum",
                            now,
                        ),
                    )
                    count += 1
        return count

    def list_top10_players(self, position: str, *, limit: int = 10) -> list[TopPlayerEntry]:
        pos = (position or "ST").strip().upper()
        rows = self._conn.execute(
            """
            SELECT position, rank, name, card_id, program, shard_value,
                   weak_foot, skill_moves, preferred_foot,
                   image_url, render_url, updated_date, source
            FROM top10_players
            WHERE position = ?
            ORDER BY rank ASC
            LIMIT ?
            """,
            (pos, limit),
        ).fetchall()
        return [self._row_to_top10_player(r) for r in rows]

    # --- Event countdowns ---

    def add_event(self, chat_id: int, name: str, ends_at_utc: datetime) -> EventCountdown:
        utc_dt = ends_at_utc.astimezone(timezone.utc)
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO events (chat_id, name, ends_at_utc) VALUES (?, ?, ?)",
                (chat_id, name.strip(), utc_dt.isoformat()),
            )
            event_id = int(cur.lastrowid)
        return EventCountdown(event_id=event_id, chat_id=chat_id, name=name.strip(), ends_at_utc=utc_dt)

    def delete_event(self, chat_id: int, event_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "DELETE FROM events WHERE id = ? AND chat_id = ?",
                (event_id, chat_id),
            )
        return cur.rowcount > 0

    def list_events(self, chat_id: int | None = None, include_ended: bool = False) -> list[EventCountdown]:
        params: list[object] = []
        clauses: list[str] = []
        if chat_id is not None:
            clauses.append("chat_id = ?")
            params.append(chat_id)
        if not include_ended:
            clauses.append("notified_end = 0")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"""
            SELECT id, chat_id, name, ends_at_utc, notified_24h, notified_1h, notified_end
            FROM events {where}
            ORDER BY ends_at_utc ASC
            """,
            params,
        ).fetchall()
        return [
            EventCountdown(
                event_id=r["id"],
                chat_id=r["chat_id"],
                name=r["name"],
                ends_at_utc=datetime.fromisoformat(r["ends_at_utc"]),
                notified_24h=bool(r["notified_24h"]),
                notified_1h=bool(r["notified_1h"]),
                notified_end=bool(r["notified_end"]),
            )
            for r in rows
        ]

    def mark_event_notified(
        self,
        event_id: int,
        *,
        notified_24h: bool | None = None,
        notified_1h: bool | None = None,
        notified_end: bool | None = None,
    ) -> None:
        updates: list[str] = []
        params: list[object] = []
        if notified_24h is not None:
            updates.append("notified_24h = ?")
            params.append(int(notified_24h))
        if notified_1h is not None:
            updates.append("notified_1h = ?")
            params.append(int(notified_1h))
        if notified_end is not None:
            updates.append("notified_end = ?")
            params.append(int(notified_end))
        if not updates:
            return
        params.append(event_id)
        with self._conn:
            self._conn.execute(f"UPDATE events SET {', '.join(updates)} WHERE id = ?", params)
