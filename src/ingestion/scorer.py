import json
import logging
from typing import List, Dict, Any
from src.core.llm import get_llm_client
from src.core.config import config

logger = logging.getLogger(__name__)

SCORING_SYSTEM_PROMPT = """
You are an expert AI news editor and technical evaluator.
Your goal is to evaluate raw AI news items and assign an "impact_score" from 1.0 to 10.0.

Scoring Criteria:
- 9.0 - 10.0: Historic breakthroughs (e.g., major frontier model release like GPT-5/Gemini 3, state-of-the-art open weights, landmark AI legislation).
- 7.5 - 8.9: Major developer releases, significant framework launches, critical benchmark records, leading lab research.
- 5.0 - 7.4: Standard tech news, startup funding rounds, incremental feature additions, niche papers.
- 1.0 - 4.9: Marketing hype, speculative opinions, sponsor posts, non-technical fluff.

Return STRICT JSON format:
{
  "scores": [
    {"index": 0, "impact_score": 8.5, "category": "Model Release", "reason": "Major open-source release"},
    ...
  ]
}
"""

class NewsScorer:
    def __init__(self):
        self.top_count = config.TOP_STORIES_COUNT

    def heuristic_score(self, article: Dict[str, Any]) -> float:
        """Fallback scoring using keyword heuristics, engagement metrics, and source weighting."""
        score = 5.0
        title = article.get("title", "").lower()
        source = article.get("source", "").lower()

        # Lab announcements are high signal
        if "deepmind" in source or "openai" in source or "anthropic" in source:
            score += 2.5
        elif "hugging face" in source:
            score += 1.8
        elif "hacker news" in source:
            score += 1.2

        # Keywords in title
        high_signal_words = [
            "release", "launch", "breakthrough", "benchmark", "open-source", 
            "weights", "agent", "reasoning", "architecture", "frontier", "state-of-the-art", "sota"
        ]
        for word in high_signal_words:
            if word in title:
                score += 0.5

        # Check engagement if in title (e.g., "(120 pts on HN)")
        if "pts on hn" in title:
            try:
                pts_str = title.split("pts on hn")[0].split("(")[-1].strip()
                pts = int(pts_str)
                if pts > 200:
                    score += 1.5
                elif pts > 100:
                    score += 1.0
            except Exception:
                pass

        return min(round(score, 1), 10.0)

    def score_articles(self, articles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Score articles using LLM with heuristic fallback."""
        if not articles:
            return []

        # Prepare summary list for LLM
        prompt_articles = []
        for i, art in enumerate(articles[:30]):  # Batch up to 30 candidates
            prompt_articles.append({
                "index": i,
                "title": art.get("title"),
                "source": art.get("source"),
                "summary": art.get("summary_short", "")[:200]
            })

        user_prompt = f"Please score these {len(prompt_articles)} AI news articles:\n" + json.dumps(prompt_articles, indent=2)

        scored_map = {}
        try:
            llm = get_llm_client()
            response_text = llm.generate(
                prompt=user_prompt,
                system_prompt=SCORING_SYSTEM_PROMPT,
                temperature=0.1
            )
            
            # Clean markdown codeblocks if returned
            clean_json = response_text.strip()
            if clean_json.startswith("```json"):
                clean_json = clean_json[7:]
            if clean_json.startswith("```"):
                clean_json = clean_json[3:]
            if clean_json.endswith("```"):
                clean_json = clean_json[:-3]
            clean_json = clean_json.strip()

            parsed = json.loads(clean_json)
            for item in parsed.get("scores", []):
                idx = item.get("index")
                score = float(item.get("impact_score", 5.0))
                category = item.get("category")
                scored_map[idx] = (score, category)
        except Exception as e:
            logger.warning(f"LLM scoring failed or not configured, using heuristic scoring: {e}")

        # Apply scores
        for i, art in enumerate(articles):
            if i in scored_map:
                art["impact_score"], cat = scored_map[i]
                if cat:
                    art["category"] = cat
            else:
                art["impact_score"] = self.heuristic_score(art)

        # Sort by impact score descending
        articles.sort(key=lambda x: x["impact_score"], reverse=True)

        # Mark top stories
        for i, art in enumerate(articles):
            art["is_top_story"] = 1 if i < self.top_count else 0

        return articles

scorer = NewsScorer()
