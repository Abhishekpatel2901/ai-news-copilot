import sqlite3
import json
import logging
from contextlib import contextmanager
from datetime import datetime
from typing import List, Dict, Any, Optional, Iterator
from src.core.config import config

logger = logging.getLogger(__name__)

class Database:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or config.DATABASE_PATH)
        self.init_db()

    @contextmanager
    def get_connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self):
        """Initialize database schema if it doesn't exist."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            
            # Articles table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS articles (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    url TEXT UNIQUE NOT NULL,
                    source TEXT NOT NULL,
                    category TEXT DEFAULT 'AI',
                    published_at TEXT NOT NULL,
                    fetched_at TEXT NOT NULL,
                    summary_short TEXT,
                    content_full TEXT,
                    impact_score REAL DEFAULT 0.0,
                    is_top_story INTEGER DEFAULT 0,
                    digest_date TEXT
                )
            """)
            
            # Indexes for fast querying
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_articles_digest_date ON articles(digest_date)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_articles_is_top ON articles(is_top_story)")
            
            # Daily Digests table
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS daily_digests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT UNIQUE NOT NULL,
                    digest_text TEXT NOT NULL,
                    deep_dive_link TEXT NOT NULL,
                    top_article_ids TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    sent_to_whatsapp INTEGER DEFAULT 0,
                    whatsapp_message_sid TEXT
                )
            """)
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_digests_date ON daily_digests(date)")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    telegram_username TEXT,
                    telegram_chat_id TEXT UNIQUE,
                    topics TEXT NOT NULL DEFAULT '["AI"]',
                    delivery_time TEXT DEFAULT '08:00',
                    timezone TEXT DEFAULT 'Asia/Kolkata',
                    is_active INTEGER DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT,
                    last_delivered_at TEXT
                )
            """)
            # Safe schema migration for existing DBs missing updated_at
            cursor.execute("PRAGMA table_info(users)")
            user_cols = {row["name"] for row in cursor.fetchall()}
            if "updated_at" not in user_cols:
                cursor.execute("ALTER TABLE users ADD COLUMN updated_at TEXT")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_active ON users(is_active)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_users_chat_id ON users(telegram_chat_id)")

            conn.commit()

    def article_exists(self, url: str) -> bool:
        """Check if article URL already exists in database."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM articles WHERE url = ?", (url,))
            return cursor.fetchone() is not None

    def save_article(self, article: Dict[str, Any]) -> bool:
        """Insert or ignore an article."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute("""
                    INSERT OR REPLACE INTO articles (
                        id, title, url, source, category, published_at, fetched_at,
                        summary_short, content_full, impact_score, is_top_story, digest_date
                    ) VALUES (
                        :id, :title, :url, :source, :category, :published_at, :fetched_at,
                        :summary_short, :content_full, :impact_score, :is_top_story, :digest_date
                    )
                """, article)
                conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    def save_articles_batch(self, articles: List[Dict[str, Any]]) -> int:
        """Save a batch of articles."""
        count = 0
        for article in articles:
            if self.save_article(article):
                count += 1
        return count

    def get_article_by_id(self, article_id: str) -> Optional[Dict[str, Any]]:
        """Fetch article by ID."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM articles WHERE id = ?", (article_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_articles_by_digest_date(self, date_str: str) -> List[Dict[str, Any]]:
        """Fetch all articles categorized under a specific digest date."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM articles 
                WHERE digest_date = ? 
                ORDER BY impact_score DESC, published_at DESC
            """, (date_str,))
            return [dict(row) for row in cursor.fetchall()]

    def get_top_stories_for_date(self, date_str: str) -> List[Dict[str, Any]]:
        """Fetch only the curated top stories for a given digest date."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM articles 
                WHERE digest_date = ? AND is_top_story = 1
                ORDER BY impact_score DESC
            """, (date_str,))
            return [dict(row) for row in cursor.fetchall()]

    def save_daily_digest(
        self,
        date_str: str,
        digest_text: str,
        deep_dive_link: str,
        top_article_ids: List[str],
        sent: bool = False,
        sid: Optional[str] = None
    ) -> bool:
        """Insert or replace a daily digest record."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT OR REPLACE INTO daily_digests (
                    date, digest_text, deep_dive_link, top_article_ids, 
                    created_at, sent_to_whatsapp, whatsapp_message_sid
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                date_str,
                digest_text,
                deep_dive_link,
                json.dumps(top_article_ids),
                datetime.utcnow().isoformat(),
                1 if sent else 0,
                sid
            ))
            conn.commit()
            return True

    def mark_digest_sent(self, date_str: str, sid: str):
        """Mark a digest as successfully sent to WhatsApp."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE daily_digests 
                SET sent_to_whatsapp = 1, whatsapp_message_sid = ? 
                WHERE date = ?
            """, (sid, date_str))
            conn.commit()

    def get_daily_digest(self, date_str: str) -> Optional[Dict[str, Any]]:
        """Fetch the daily digest for a specific date."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM daily_digests WHERE date = ?", (date_str,))
            row = cursor.fetchone()
            if row:
                data = dict(row)
                data["top_article_ids"] = json.loads(data["top_article_ids"])
                return data
            return None

    def get_latest_digest(self) -> Optional[Dict[str, Any]]:
        """Fetch the most recent daily digest."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM daily_digests ORDER BY date DESC LIMIT 1")
            row = cursor.fetchone()
            if row:
                data = dict(row)
                data["top_article_ids"] = json.loads(data["top_article_ids"])
                return data
            return None

    def get_recent_articles(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Fetch most recent articles across all dates."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM articles
                ORDER BY digest_date DESC, impact_score DESC, published_at DESC
                LIMIT ?
            """, (limit,))
            return [dict(row) for row in cursor.fetchall()]

    def search_articles(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """Multi-term relevance-ranked search across titles, summaries, and full text."""
        import re
        stop_words = {
            "the", "and", "for", "with", "about", "what", "when", "where", "how",
            "that", "this", "from", "have", "has", "was", "were", "are", "can",
            "tell", "more", "news", "today", "past", "week", "last", "give", "into",
        }
        tokens = [
            t for t in re.findall(r"[a-zA-Z0-9\.\-]+", query.lower())
            if len(t) >= 2 and t not in stop_words
        ]

        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM articles ORDER BY published_at DESC LIMIT 200")
            rows = [dict(row) for row in cursor.fetchall()]

        if not tokens:
            return rows[:limit]

        scored = []
        for art in rows:
            title_l = (art.get("title") or "").lower()
            summary_l = (art.get("summary_short") or "").lower()
            content_l = (art.get("content_full") or "").lower()
            source_l = (art.get("source") or "").lower()

            score = 0.0
            for tok in tokens:
                if tok in title_l:
                    score += 4.0
                if tok in source_l:
                    score += 2.0
                if tok in summary_l:
                    score += 2.0
                if tok in content_l:
                    score += 1.0
            if score > 0:
                score += float(art.get("impact_score") or 0) * 0.1
                scored.append((score, art))

        scored.sort(key=lambda x: x[0], reverse=True)
        if scored:
            return [art for _, art in scored[:limit]]

        # If no specific keyword hit (e.g. "what happened last week?"), return recent top articles
        return rows[:limit]

    # ==================== User Management ====================

    def add_user(self, user_id: str, name: str, telegram_username: str = "",
                 telegram_chat_id: Optional[str] = None, topics: list = None) -> bool:
        """Register a new user or update an existing one."""
        if topics is None:
            topics = ["AI"]
        clean_username = (telegram_username or "").strip().lstrip("@")
        clean_chat_id = (telegram_chat_id or "").strip() or None
        now_iso = datetime.utcnow().isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute("""
                    INSERT OR REPLACE INTO users (
                        id, name, telegram_username, telegram_chat_id,
                        topics, is_active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
                """, (
                    user_id, name.strip(), clean_username, clean_chat_id,
                    json.dumps(topics), now_iso, now_iso
                ))
                conn.commit()
                return True
            except Exception as e:
                logger.error(f"Error adding user: {e}")
                return False

    def get_user_by_chat_id(self, chat_id: str) -> Optional[Dict[str, Any]]:
        """Find a user by their Telegram chat ID."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE telegram_chat_id = ?", (chat_id,))
            row = cursor.fetchone()
            if row:
                data = dict(row)
                data["topics"] = json.loads(data["topics"])
                return data
            return None

    def get_user_by_username(self, telegram_username: str) -> Optional[Dict[str, Any]]:
        """Find a user by their Telegram username (case-insensitive)."""
        clean_username = (telegram_username or "").strip().lstrip("@")
        if not clean_username:
            return None
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM users WHERE LOWER(telegram_username) = LOWER(?)",
                (clean_username,)
            )
            row = cursor.fetchone()
            if row:
                data = dict(row)
                data["topics"] = json.loads(data["topics"])
                return data
            return None

    def get_active_users(self) -> List[Dict[str, Any]]:
        """Get all active users who should receive digests."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users WHERE is_active = 1 ORDER BY created_at")
            users = []
            for row in cursor.fetchall():
                data = dict(row)
                data["topics"] = json.loads(data["topics"])
                users.append(data)
            return users

    def update_user_chat_id(self, telegram_username: str, chat_id: str) -> bool:
        """Link a user's Telegram chat ID by username (case-insensitive) and mark active."""
        clean_username = (telegram_username or "").strip().lstrip("@")
        now_iso = datetime.utcnow().isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE users SET telegram_chat_id = ?, is_active = 1, updated_at = ? WHERE LOWER(telegram_username) = LOWER(?)",
                (chat_id, now_iso, clean_username)
            )
            conn.commit()
            return cursor.rowcount > 0

    def deactivate_user(self, chat_id: str) -> bool:
        """Mark a user inactive when they send /stop."""
        now_iso = datetime.utcnow().isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE users SET is_active = 0, updated_at = ? WHERE telegram_chat_id = ?",
                (now_iso, chat_id)
            )
            conn.commit()
            return cursor.rowcount > 0

    def reactivate_user(self, chat_id: str) -> bool:
        """Mark a user active again when they send /start."""
        now_iso = datetime.utcnow().isoformat()
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE users SET is_active = 1, updated_at = ? WHERE telegram_chat_id = ?",
                (now_iso, chat_id)
            )
            conn.commit()
            return cursor.rowcount > 0

    def get_all_users(self) -> List[Dict[str, Any]]:
        """Return all users (active and inactive) for sync/export."""
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM users ORDER BY created_at")
            users = []
            for row in cursor.fetchall():
                data = dict(row)
                data["topics"] = json.loads(data["topics"])
                users.append(data)
            return users

    def merge_users(self, remote_users: List[Dict[str, Any]]) -> int:
        """Merge remote user records into local DB, preferring newer updated_at timestamps."""
        merged = 0
        with self.get_connection() as conn:
            cursor = conn.cursor()
            for u in remote_users:
                chat_id = (u.get("telegram_chat_id") or "").strip() or None
                username = (u.get("telegram_username") or "").strip().lstrip("@")
                uid = u.get("id")
                if not uid:
                    continue

                # Match existing local record by chat_id, id, or username
                existing = None
                if chat_id:
                    cursor.execute("SELECT * FROM users WHERE telegram_chat_id = ?", (chat_id,))
                    existing = cursor.fetchone()
                if not existing:
                    cursor.execute("SELECT * FROM users WHERE id = ?", (uid,))
                    existing = cursor.fetchone()
                if not existing and username:
                    cursor.execute("SELECT * FROM users WHERE LOWER(telegram_username) = LOWER(?)", (username,))
                    existing = cursor.fetchone()

                topics_val = u.get("topics")
                topics_json = json.dumps(topics_val if isinstance(topics_val, list) else ["AI"])
                remote_updated = u.get("updated_at") or u.get("created_at") or ""

                if not existing:
                    cursor.execute("""
                        INSERT INTO users (
                            id, name, telegram_username, telegram_chat_id,
                            topics, delivery_time, timezone, is_active,
                            created_at, updated_at, last_delivered_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        uid,
                        (u.get("name") or username or "User").strip(),
                        username,
                        chat_id,
                        topics_json,
                        u.get("delivery_time") or "08:00",
                        u.get("timezone") or "Asia/Kolkata",
                        int(u.get("is_active", 1)),
                        u.get("created_at") or datetime.utcnow().isoformat(),
                        remote_updated,
                        u.get("last_delivered_at"),
                    ))
                    merged += 1
                else:
                    local_updated = existing["updated_at"] or existing["created_at"] or ""
                    if remote_updated >= local_updated:
                        cursor.execute("""
                            UPDATE users SET
                                name = ?,
                                telegram_username = COALESCE(NULLIF(?, ''), telegram_username),
                                telegram_chat_id = COALESCE(?, telegram_chat_id),
                                topics = ?,
                                is_active = ?,
                                updated_at = ?
                            WHERE id = ?
                        """, (
                            (u.get("name") or existing["name"]).strip(),
                            username,
                            chat_id,
                            topics_json,
                            int(u.get("is_active", existing["is_active"])),
                            remote_updated,
                            existing["id"],
                        ))
                        merged += 1
            conn.commit()
        return merged

    def update_user_delivery(self, chat_id: str) -> None:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE users SET last_delivered_at = ? WHERE telegram_chat_id = ?",
                (datetime.utcnow().isoformat(), chat_id)
            )
            conn.commit()

    def get_user_count(self) -> Dict[str, int]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) as total FROM users")
            total = cursor.fetchone()["total"]
            cursor.execute("SELECT COUNT(*) as active FROM users WHERE is_active = 1")
            active = cursor.fetchone()["active"]
            cursor.execute("SELECT COUNT(*) as with_chat FROM users WHERE telegram_chat_id IS NOT NULL AND telegram_chat_id != ''")
            with_chat = cursor.fetchone()["with_chat"]
            return {"total": total, "active": active, "connected": with_chat}

db = Database()
