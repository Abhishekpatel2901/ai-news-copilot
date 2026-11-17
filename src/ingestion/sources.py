import hashlib
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Any, Optional
import httpx
import feedparser
from dateutil import parser as date_parser

logger = logging.getLogger(__name__)

# Curated High-Signal RSS Feeds for AI
RSS_FEEDS = [
    {
        "name": "TechCrunch AI",
        "url": "https://techcrunch.com/category/artificial-intelligence/feed/",
        "category": "Tech News"
    },
    {
        "name": "VentureBeat AI",
        "url": "https://venturebeat.com/category/ai/feed/",
        "category": "Enterprise AI"
    },
    {
        "name": "Ars Technica",
        "url": "https://feeds.arstechnica.com/arstechnica/technology-lab",
        "category": "Tech News"
    },
    {
        "name": "The Verge AI",
        "url": "https://www.theverge.com/rss/ai/index.xml",
        "category": "Tech News"
    },
    {
        "name": "MIT Technology Review AI",
        "url": "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "category": "Deep Tech"
    },
    {
        "name": "OpenAI News",
        "url": "https://openai.com/news/rss.xml",
        "category": "Lab Announcement"
    },
    {
        "name": "Google DeepMind",
        "url": "https://deepmind.google/blog/rss.xml",
        "category": "Lab Announcement"
    },
    {
        "name": "arXiv cs.AI",
        "url": "https://export.arxiv.org/rss/cs.AI",
        "category": "Research"
    }
]

def generate_article_id(url: str) -> str:
    """Generate deterministic ID from URL."""
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()[:16]

def parse_datetime(date_str_or_struct: Any) -> datetime:
    """Convert various date representations to UTC datetime."""
    now = datetime.now(timezone.utc)
    if not date_str_or_struct:
        return now
    try:
        if isinstance(date_str_or_struct, str):
            dt = date_parser.parse(date_str_or_struct)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        elif hasattr(date_str_or_struct, 'tm_year'):  # time.struct_time
            import time
            timestamp = time.mktime(date_str_or_struct)
            return datetime.fromtimestamp(timestamp, tz=timezone.utc)
    except Exception as e:
        logger.warning(f"Could not parse date {date_str_or_struct}: {e}")
    return now

class NewsFetcher:
    def __init__(self, hours_lookback: int = 36):
        self.hours_lookback = hours_lookback
        self.cutoff_time = datetime.now(timezone.utc) - timedelta(hours=hours_lookback)
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 WhatsAppNewsAI/1.0"
        }
        self.reddit_headers = {
            "User-Agent": "web:whatsapp-ai-news:v1.0 (by /u/developer)"
        }

    async def fetch_rss_feeds(self) -> List[Dict[str, Any]]:
        """Fetch and parse all configured RSS feeds asynchronously."""
        articles = []
        async with httpx.AsyncClient(timeout=15.0, headers=self.headers, follow_redirects=True) as client:
            for feed_info in RSS_FEEDS:
                try:
                    resp = await client.get(feed_info["url"])
                    if resp.status_code != 200:
                        logger.warning(f"Failed to fetch {feed_info['name']} (status {resp.status_code})")
                        continue
                    
                    parsed = feedparser.parse(resp.text)
                    for entry in parsed.entries:
                        published = parse_datetime(entry.get("published_parsed") or entry.get("updated_parsed") or entry.get("published"))
                        
                        # Filter to lookback window
                        if published < self.cutoff_time:
                            continue
                        
                        url = entry.get("link", "").strip()
                        title = entry.get("title", "").strip()
                        summary = entry.get("summary", "").strip()
                        
                        if not url or not title:
                            continue
                            
                        articles.append({
                            "id": generate_article_id(url),
                            "title": title,
                            "url": url,
                            "source": feed_info["name"],
                            "category": feed_info["category"],
                            "published_at": published.isoformat(),
                            "summary_short": summary,
                            "content_full": summary,  # Will be enriched by scraper if needed
                        })
                except Exception as e:
                    logger.error(f"Error fetching RSS feed {feed_info['name']}: {e}")
        return articles

    async def fetch_hacker_news(self) -> List[Dict[str, Any]]:
        """Fetch high-scoring AI articles from Hacker News via Algolia API."""
        articles = []
        cutoff_timestamp = int(self.cutoff_time.timestamp())
        query_url = (
            f"https://hn.algolia.com/api/v1/search_by_date?"
            f"tags=story&query=AI%20OR%20LLM%20OR%20GPT%20OR%20Claude%20OR%20DeepSeek%20OR%20Gemini"
            f"&numericFilters=points>30,created_at_i>{cutoff_timestamp}&hitsPerPage=20"
        )
        
        try:
            async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
                resp = await client.get(query_url)
                if resp.status_code == 200:
                    data = resp.json()
                    for hit in data.get("hits", []):
                        url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
                        title = hit.get("title", "").strip()
                        points = hit.get("points", 0)
                        created_at = datetime.fromtimestamp(hit.get("created_at_i", 0), tz=timezone.utc).isoformat()
                        
                        if not title:
                            continue
                            
                        articles.append({
                            "id": generate_article_id(url),
                            "title": f"{title} ({points} pts on HN)",
                            "url": url,
                            "source": "Hacker News",
                            "category": "Developer Buzz",
                            "published_at": created_at,
                            "summary_short": f"Trending developer discussion on Hacker News with {points} points and {hit.get('num_comments', 0)} comments.",
                            "content_full": "",
                        })
        except Exception as e:
            logger.error(f"Error fetching Hacker News: {e}")
        return articles

    async def fetch_huggingface_papers(self) -> List[Dict[str, Any]]:
        """Fetch trending AI papers from Hugging Face Daily Papers API."""
        articles = []
        api_url = "https://huggingface.co/api/daily_papers"
        try:
            async with httpx.AsyncClient(timeout=10.0, headers=self.headers) as client:
                resp = await client.get(api_url)
                if resp.status_code == 200:
                    papers = resp.json()
                    for item in papers[:10]:
                        paper = item.get("paper", {})
                        title = paper.get("title", "").strip()
                        summary = paper.get("summary", "").strip()
                        arxiv_id = paper.get("id", "")
                        upvotes = item.get("upvotes", 0)
                        published = item.get("publishedAt")
                        
                        dt = parse_datetime(published)
                        if dt < self.cutoff_time:
                            continue
                            
                        url = f"https://huggingface.co/papers/{arxiv_id}" if arxiv_id else f"https://arxiv.org/abs/{arxiv_id}"
                        
                        if not title:
                            continue
                            
                        articles.append({
                            "id": generate_article_id(url),
                            "title": f"{title} (HF: {upvotes} upvotes)",
                            "url": url,
                            "source": "Hugging Face Daily Papers",
                            "category": "Research Paper",
                            "published_at": dt.isoformat(),
                            "summary_short": summary[:400] + ("..." if len(summary) > 400 else ""),
                            "content_full": summary,
                        })
        except Exception as e:
            logger.error(f"Error fetching Hugging Face Papers: {e}")
        return articles

    async def fetch_reddit_top(self) -> List[Dict[str, Any]]:
        """Fetch top posts from r/LocalLLaMA and r/MachineLearning in the last 24h."""
        articles = []
        subreddits = ["LocalLLaMA", "MachineLearning"]
        async with httpx.AsyncClient(timeout=10.0, headers=self.reddit_headers) as client:
            for sub in subreddits:
                try:
                    url = f"https://www.reddit.com/r/{sub}/top.json?t=day&limit=8"
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        data = resp.json()
                        posts = data.get("data", {}).get("children", [])
                        for post in posts:
                            pdata = post.get("data", {})
                            score = pdata.get("score", 0)
                            if score < 25:
                                continue
                            
                            title = pdata.get("title", "").strip()
                            post_url = f"https://reddit.com{pdata.get('permalink')}"
                            selftext = pdata.get("selftext", "")[:400]
                            created_utc = datetime.fromtimestamp(pdata.get("created_utc", 0), tz=timezone.utc)
                            
                            if created_utc < self.cutoff_time:
                                continue
                                
                            articles.append({
                                "id": generate_article_id(post_url),
                                "title": f"[{sub}] {title}",
                                "url": post_url,
                                "source": f"Reddit r/{sub}",
                                "category": "Community Insights",
                                "published_at": created_utc.isoformat(),
                                "summary_short": selftext if selftext else f"Trending discussion on r/{sub} with {score} upvotes.",
                                "content_full": selftext,
                            })
                except Exception as e:
                    logger.warning(f"Error fetching r/{sub}: {e}")
        return articles

    async def fetch_all(self) -> List[Dict[str, Any]]:
        """Fetch from all sources, combine and deduplicate by URL/ID."""
        rss_articles = await self.fetch_rss_feeds()
        hn_articles = await self.fetch_hacker_news()
        hf_articles = await self.fetch_huggingface_papers()
        reddit_articles = await self.fetch_reddit_top()

        combined = rss_articles + hn_articles + hf_articles + reddit_articles
        
        # Deduplicate by ID
        unique_articles = {}
        for a in combined:
            if a["id"] not in unique_articles:
                unique_articles[a["id"]] = a

        logger.info(f"Fetched {len(combined)} total articles, {len(unique_articles)} unique.")
        return list(unique_articles.values())
