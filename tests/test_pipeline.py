import asyncio
from datetime import datetime, timezone
from src.core.config import config
from src.core.database import db
from src.core.summarizer import summarizer
from src.core.rag import rag

def test_database_and_rag():
    print("Testing Database initialization...")
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    
    # Create sample articles
    sample_articles = [
        {
            "id": "test_art_01",
            "title": "Google DeepMind Announces Gemini 3 with Agentic Reasoning",
            "url": "https://deepmind.google/blog/gemini-3",
            "source": "Google DeepMind",
            "category": "Model Release",
            "published_at": datetime.now(timezone.utc).isoformat(),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "summary_short": "DeepMind released Gemini 3, delivering native multi-step planning and 40% speedups.",
            "content_full": "Google DeepMind has officially unveiled Gemini 3. The new model architecture integrates autonomous tool use, dynamic code execution, and extended reasoning loops.",
            "impact_score": 9.5,
            "is_top_story": 1,
            "digest_date": today_str
        },
        {
            "id": "test_art_02",
            "title": "Anthropic Introduces Prompt Caching for Claude 3.5 Sonnet",
            "url": "https://anthropic.com/news/prompt-caching",
            "source": "Anthropic News",
            "category": "Enterprise AI",
            "published_at": datetime.now(timezone.utc).isoformat(),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "summary_short": "Anthropic introduced prompt caching allowing developers to store frequently used context at a 90% discount.",
            "content_full": "Anthropic announced prompt caching for developers using the Anthropic API. This significantly reduces costs for documents and codebases.",
            "impact_score": 8.8,
            "is_top_story": 1,
            "digest_date": today_str
        }
    ]

    print("Saving test articles to SQLite...")
    saved_count = db.save_articles_batch(sample_articles)
    assert saved_count == 2, f"Expected 2 saved articles, got {saved_count}"
    print(f"Successfully saved {saved_count} articles.")

    print("Testing Daily Digest Formatter...")
    digest_result = summarizer.generate_digest(sample_articles, date_str=today_str)
    assert digest_result is not None
    assert "DAILY AI INTELLIGENCE BRIEF" in digest_result["digest_text"]
    assert "Gemini 3" in digest_result["digest_text"]
    print("Digest output verified successfully!")

    print("Testing ChromaDB Indexing...")
    rag.index_articles(sample_articles)
    
    print("Testing ChromaDB Querying...")
    results = rag.query("What did DeepMind release?", n_results=1)
    assert len(results) > 0, "Expected at least 1 RAG search result"
    print(f"RAG retrieved top match: {results[0]['metadata'].get('title')}")

    print("ALL CORE UNIT TESTS PASSED!")

if __name__ == "__main__":
    test_database_and_rag()
