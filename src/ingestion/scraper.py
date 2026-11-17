import logging
import asyncio
from typing import Dict, Any, Optional
import trafilatura
from bs4 import BeautifulSoup
import httpx

logger = logging.getLogger(__name__)

class ArticleScraper:
    def __init__(self, timeout: int = 12):
        self.timeout = timeout
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 WhatsAppNewsAI/1.0"
        }

    async def extract_clean_text(self, url: str) -> Optional[str]:
        """Fetch page and extract main readable content using trafilatura."""
        try:
            async with httpx.AsyncClient(timeout=self.timeout, headers=self.headers, follow_redirects=True) as client:
                resp = await client.get(url)
                if resp.status_code != 200:
                    return None
                
                html_content = resp.text
                # Use trafilatura in-memory extraction
                extracted = trafilatura.extract(
                    html_content,
                    include_comments=False,
                    include_tables=True,
                    no_fallback=False
                )
                
                if extracted and len(extracted.strip()) > 100:
                    # Limit to ~8000 characters for token efficiency
                    return extracted.strip()[:8000]
                
                # Fallback to BeautifulSoup basic extraction
                soup = BeautifulSoup(html_content, "html.parser")
                for tag in soup(["script", "style", "nav", "footer", "header"]):
                    tag.decompose()
                text = " ".join(soup.stripped_strings)
                return text[:5000] if len(text) > 100 else None
                
        except Exception as e:
            logger.debug(f"Could not scrape {url}: {e}")
            return None

    async def enrich_article(self, article: Dict[str, Any]) -> Dict[str, Any]:
        """Enrich an article with scraped full text if needed."""
        # If it already has rich full text (e.g. HuggingFace abstract), check length
        current_text = article.get("content_full", "")
        if current_text and len(current_text) > 400:
            return article
            
        url = article.get("url", "")
        if not url:
            return article
            
        clean_text = await self.extract_clean_text(url)
        if clean_text:
            article["content_full"] = clean_text
            # If summary was empty or too short, populate it from the first 250 chars
            if not article.get("summary_short") or len(article["summary_short"]) < 50:
                article["summary_short"] = clean_text[:250].replace("\n", " ") + "..."
        else:
            # Fallback to summary_short
            article["content_full"] = article.get("summary_short", "")
            
        return article

    async def enrich_batch(self, articles: list[Dict[str, Any]], max_concurrency: int = 5) -> list[Dict[str, Any]]:
        """Enrich a batch of articles concurrently with rate limiting."""
        semaphore = asyncio.Semaphore(max_concurrency)

        async def worker(art):
            async with semaphore:
                return await self.enrich_article(art)

        enriched = await asyncio.gather(*(worker(a) for a in articles), return_exceptions=True)
        results = []
        for i, res in enumerate(enriched):
            if isinstance(res, Exception):
                logger.warning(f"Error enriching article {articles[i].get('title')}: {res}")
                results.append(articles[i])
            else:
                results.append(res)
        return results

scraper = ArticleScraper()
