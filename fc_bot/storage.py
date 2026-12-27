from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from fc_bot.models import EventCountdown, NewsItem, RedeemCode, Subscriber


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
    ) -> Subscriber:
        existing = self.get_subscriber(chat_id)
        if existing is not None:
            return existing
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO subscribers (chat_id, news_enabled, codes_enabled, resets_enabled, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chat_id, int(news_enabled), int(codes_enabled), int(resets_enabled), now),
            )
        return Subscriber(
            chat_id=chat_id,
            news_enabled=news_enabled,
            codes_enabled=codes_enabled,
            resets_enabled=resets_enabled,
            created_at=now,
        )

    def get_subscriber(self, chat_id: int) -> Subscriber | None:
        row = self._conn.execute(
            "SELECT chat_id, news_enabled, codes_enabled, resets_enabled, created_at "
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
            created_at=row["created_at"],
        )

    def update_subscriber_prefs(
        self,
        chat_id: int,
        *,
        news_enabled: bool | None = None,
        codes_enabled: bool | None = None,
        resets_enabled: bool | None = None,
    ) -> Subscriber:
        sub = self.upsert_subscriber(chat_id)
        new_news = sub.news_enabled if news_enabled is None else news_enabled
        new_codes = sub.codes_enabled if codes_enabled is None else codes_enabled
        new_resets = sub.resets_enabled if resets_enabled is None else resets_enabled
        with self._conn:
            self._conn.execute(
                """
                UPDATE subscribers
                SET news_enabled = ?, codes_enabled = ?, resets_enabled = ?
                WHERE chat_id = ?
                """,
                (int(new_news), int(new_codes), int(new_resets), chat_id),
            )
        return Subscriber(
            chat_id=chat_id,
            news_enabled=new_news,
            codes_enabled=new_codes,
            resets_enabled=new_resets,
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
    ) -> list[Subscriber]:
        clauses: list[str] = []
        if news_only:
            clauses.append("news_enabled = 1")
        if codes_only:
            clauses.append("codes_enabled = 1")
        if resets_only:
            clauses.append("resets_enabled = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT chat_id, news_enabled, codes_enabled, resets_enabled, created_at "
            f"FROM subscribers {where}"
        ).fetchall()
        return [
            Subscriber(
                chat_id=r["chat_id"],
                news_enabled=bool(r["news_enabled"]),
                codes_enabled=bool(r["codes_enabled"]),
                resets_enabled=bool(r["resets_enabled"]),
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
                        SELECT summary, published_at, image_url, body, extra_images
                        FROM seen_news WHERE item_id = ?
                        """,
                        (item.item_id,),
                    ).fetchone()
                    if existing is not None:
                        new_summary = item.summary if (item.summary and not existing["summary"]) else existing["summary"]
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
                        new_body = item.body if (item.body and not existing["body"]) else existing["body"]
                        new_extra = (
                            extra_json
                            if (item.extra_images and (not existing["extra_images"] or existing["extra_images"] == "[]"))
                            else existing["extra_images"]
                        )
                        if (
                            new_summary != existing["summary"]
                            or new_pub != existing["published_at"]
                            or new_img != existing["image_url"]
                            or new_body != existing["body"]
                            or new_extra != existing["extra_images"]
                        ):
                            self._conn.execute(
                                """
                                UPDATE seen_news
                                SET summary = ?, published_at = ?, image_url = ?, body = ?, extra_images = ?
                                WHERE item_id = ?
                                """,
                                (new_summary, new_pub, new_img, new_body, new_extra, item.item_id),
                            )
        return new_items

    def get_recent_news(self, limit: int = 8, *, with_image_only: bool = False) -> list[NewsItem]:
        where = "WHERE image_url != ''" if with_image_only else ""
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
            (limit,),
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

    def record_codes(self, codes: Iterable[RedeemCode]) -> list[RedeemCode]:
        """Upsert active redeem codes and return newly discovered active codes."""
        now = _utc_now_iso()
        new_codes: list[RedeemCode] = []
        with self._conn:
            for item in codes:
                norm_code = item.code.strip().upper()
                if not norm_code:
                    continue
                existing = self._conn.execute(
                    "SELECT code, status, reward FROM redeem_codes WHERE code = ?",
                    (norm_code,),
                ).fetchone()
                if existing is None:
                    self._conn.execute(
                        """
                        INSERT INTO redeem_codes
                        (code, reward, source, status, first_seen_at, last_seen_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (norm_code, item.reward, item.source, item.status, now, now),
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
                    # Update reward if previously generic, and refresh last_seen_at.
                    better_reward = (
                        item.reward
                        if item.reward and item.reward.lower() not in {"reward", "in-game reward", "free reward"}
                        else existing["reward"]
                    )
                    self._conn.execute(
                        """
                        UPDATE redeem_codes
                        SET reward = ?, last_seen_at = ?
                        WHERE code = ?
                        """,
                        (better_reward, now, norm_code),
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

    def get_active_codes(self, limit: int = 20) -> list[RedeemCode]:
        rows = self._conn.execute(
            """
            SELECT code, reward, source, status, first_seen_at, last_seen_at
            FROM redeem_codes
            WHERE status = 'active'
            ORDER BY first_seen_at DESC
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
