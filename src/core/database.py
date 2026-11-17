import sqlite3
import json
import logging
from datetime import datetime
from typing import List, Dict, Any, Optional
from src.core.config import config

logger = logging.getLogger(__name__)

class Database:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or config.DATABASE_PATH)
        self.init_db()

    def get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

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

db = Database()
