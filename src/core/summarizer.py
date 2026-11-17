import logging
from datetime import datetime
from typing import List, Dict, Any, Optional
from src.core.config import config
from src.core.llm import get_llm_client
from src.core.database import db

logger = logging.getLogger(__name__)

DIGEST_PROMPT = """
You are an elite AI intelligence editor. 
Your job is to write a punchy, highly engaging daily AI briefing for Telegram based on today's top stories.

FORMATTING RULES (STRICT):
1. Use clean simple styling ONLY:
   - *bold* for headlines and emphasis
   - _italics_ for sources and secondary notes
   - DO NOT use markdown headers (NO #, ##, or ###)
   - DO NOT use html tags
2. Structure:
   - Header with current date:
     🤖 *DAILY AI INTELLIGENCE BRIEF*
     📅 *{date_str}*
     ━━━━━━━━━━━━━━━━━━
   - 3 to 4 numbered items:
     {number}️⃣ {emoji} *[Punchy Headline]*
     [1-2 clear sentences explaining what was released and why it matters to developers/industry].
     _Source: [Source Name]_
   - Footer / CTA:
     ━━━━━━━━━━━━━━━━━━
     💬 *Deep-dive or explore past news:*
     👉 {deep_dive_link}
3. Tone: Professional, high-signal, zero fluff. Total length under 1200 characters.
"""

class DigestSummarizer:
    def __init__(self):
        pass

    def fallback_format(self, top_stories: List[Dict[str, Any]], date_str: str, deep_dive_link: str) -> str:
        """Rule-based fallback message when LLM generation is unavailable."""
        lines = [
            "🤖 *DAILY AI INTELLIGENCE BRIEF*",
            f"📅 *{date_str}*",
            "━━━━━━━━━━━━━━━━━━\n"
        ]
        
        emojis = ["🧠", "⚡", "🔬", "🚀", "🛠️"]
        for i, story in enumerate(top_stories[:4]):
            emoji = emojis[i % len(emojis)]
            title = story.get("title", "").strip()
            summary = story.get("summary_short", "").strip()
            # Clean up summary
            if len(summary) > 160:
                summary = summary[:160] + "..."
            source = story.get("source", "Web")
            
            lines.append(f"{i+1}️⃣ {emoji} *{title}*")
            lines.append(f"{summary}")
            lines.append(f"_Source: {source}_\n")

        lines.append("━━━━━━━━━━━━━━━━━━")
        lines.append("💬 *Deep-dive or explore past news:*")
        lines.append(f"👉 {deep_dive_link}")
        
        return "\n".join(lines)

    def generate_digest(self, top_stories: List[Dict[str, Any]], date_str: Optional[str] = None) -> Dict[str, Any]:
        """Generate formatted WhatsApp digest for the day."""
        if not date_str:
            date_str = datetime.utcnow().strftime("%Y-%m-%d")

        deep_dive_link = f"{config.WEB_BASE_URL}/chat?date={date_str}"
        top_article_ids = [s["id"] for s in top_stories]

        # Prepare stories context for LLM
        context = ""
        for i, s in enumerate(top_stories[:config.TOP_STORIES_COUNT]):
            context += f"Story {i+1}:\n"
            context += f"Title: {s.get('title')}\n"
            context += f"Source: {s.get('source')}\n"
            context += f"Summary: {s.get('summary_short')}\n"
            context += f"Full detail: {s.get('content_full', '')[:500]}\n\n"

        prompt = f"""
Date: {date_str}
Deep dive link: {deep_dive_link}

Stories to summarize:
{context}

Generate the final WhatsApp digest message adhering strictly to the formatting rules.
"""

        try:
            llm = get_llm_client()
            system_prompt = (
                DIGEST_PROMPT
                .replace("{date_str}", date_str)
                .replace("{deep_dive_link}", deep_dive_link)
            )
            digest_text = llm.generate(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=0.2
            )
            # Ensure the deep-dive link is present
            if deep_dive_link not in digest_text:
                digest_text += f"\n\n💬 *Deep-dive or explore past news:*\n👉 {deep_dive_link}"
        except Exception as e:
            logger.warning(f"LLM digest generation failed, using rule-based fallback: {e}")
            digest_text = self.fallback_format(top_stories, date_str, deep_dive_link)

        # Save to database
        db.save_daily_digest(
            date_str=date_str,
            digest_text=digest_text,
            deep_dive_link=deep_dive_link,
            top_article_ids=top_article_ids
        )

        return {
            "date": date_str,
            "digest_text": digest_text,
            "deep_dive_link": deep_dive_link,
            "top_article_ids": top_article_ids
        }

summarizer = DigestSummarizer()
