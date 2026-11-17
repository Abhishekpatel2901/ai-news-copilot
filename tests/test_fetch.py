import asyncio
from src.ingestion.sources import NewsFetcher

async def test_sources():
    print("Testing Live News Fetcher across all configured sources...")
    fetcher = NewsFetcher(hours_lookback=48)  # 48h to ensure plenty of hits over the weekend
    articles = await fetcher.fetch_all()
    print(f"Total articles gathered: {len(articles)}")
    
    # Print sample of 5 articles
    for i, a in enumerate(articles[:5]):
        print(f"\n[{i+1}] {a['title']}")
        print(f"    Source: {a['source']} | Date: {a['published_at']}")
        print(f"    URL: {a['url']}")

    assert len(articles) > 0, "Expected at least 1 article from live sources"
    print("\nLIVE SOURCE FETCHING SUCCEEDED!")

if __name__ == "__main__":
    asyncio.run(test_sources())
