import logging
from typing import List, Dict, Any, Optional
from src.core.config import config
from src.core.llm import generate_with_fallback
from src.core.database import db

logger = logging.getLogger(__name__)

RAG_SYSTEM_PROMPT = """
You are "AI News Copilot", an expert AI researcher and assistant.
Your job is to help users deep-dive into AI news and answer questions based on the provided context.

Instructions:
1. Ground your answers firmly in the provided retrieved context.
2. If the user asks about today's news, reference today's stories and offer actionable technical takeaways.
3. If the user asks about past news or historical trends, compare the retrieved developments chronologically.
4. Always cite your sources with their publication name and link (e.g. "[OpenAI News](url)").
5. If the provided context doesn't contain the answer, be honest and state what information is available.
6. Provide clear, well-structured markdown with bullet points, bold key concepts, and code examples when relevant.
"""


class RAGService:
    def __init__(self):
        self.use_chromadb = config.USE_CHROMADB
        self.chroma_client = None
        self.collection = None
        self._chroma_initialized = False

    def _ensure_chroma(self):
        """Lazily initialize ChromaDB only when enabled and available."""
        if not self.use_chromadb or self._chroma_initialized:
            return
        self._chroma_initialized = True
        try:
            import chromadb
            from chromadb.config import Settings

            self.chroma_client = chromadb.PersistentClient(
                path=str(config.CHROMA_PATH),
                settings=Settings(anonymized_telemetry=False),
            )
            self.collection = self.chroma_client.get_or_create_collection(
                name="ai_news_archive",
                metadata={"description": "Historical AI news articles and daily briefs"},
            )
            # If ChromaDB is empty (fresh environment), hydrate from SQLite archive
            if self.collection.count() == 0:
                existing = db.get_recent_articles(limit=50)
                if existing:
                    logger.info(f"Hydrating ChromaDB from SQLite with {len(existing)} archived articles...")
                    self.index_articles(existing)
        except Exception as e:
            logger.warning(f"ChromaDB unavailable ({e}). Using lightweight SQLite ranked search.")
            self.collection = None

    def index_articles(self, articles: List[Dict[str, Any]]):
        """Index articles into ChromaDB when enabled."""
        if not articles or not self.use_chromadb:
            return
        self._ensure_chroma()
        if not self.collection:
            return

        ids = []
        documents = []
        metadatas = []

        for art in articles:
            art_id = str(art["id"])
            title = art.get("title", "")
            summary = art.get("summary_short", "")
            content = art.get("content_full", "")

            doc_text = (
                f"Title: {title}\n"
                f"Source: {art.get('source')}\n"
                f"Date: {art.get('published_at')}\n"
                f"Summary: {summary}\n"
                f"Content: {content[:3000]}"
            )

            ids.append(art_id)
            documents.append(doc_text)
            metadatas.append({
                "article_id": art_id,
                "title": title[:200],
                "source": art.get("source", "Unknown"),
                "url": art.get("url", ""),
                "published_at": art.get("published_at", ""),
                "digest_date": art.get("digest_date", "") or "",
                "category": art.get("category", "AI"),
            })

        try:
            self.collection.upsert(ids=ids, documents=documents, metadatas=metadatas)
            logger.info(f"Successfully indexed {len(ids)} articles into ChromaDB.")
        except Exception as e:
            logger.error(f"Error indexing articles into ChromaDB: {e}")

    def query(self, query_text: str, n_results: int = 5, digest_date: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieve most relevant news chunks using ChromaDB (when enabled) + SQLite ranked search."""
        retrieved = []

        if self.use_chromadb:
            self._ensure_chroma()
            if self.collection:
                where_filter = {"digest_date": digest_date} if digest_date else None
                try:
                    results = self.collection.query(
                        query_texts=[query_text],
                        n_results=n_results,
                        where=where_filter,
                    )
                    if results and results.get("documents"):
                        docs = results["documents"][0]
                        metas = results["metadatas"][0] if results.get("metadatas") else [{}] * len(docs)
                        dists = results["distances"][0] if results.get("distances") else [0.0] * len(docs)
                        for doc, meta, dist in zip(docs, metas, dists):
                            retrieved.append({
                                "content": doc,
                                "metadata": meta,
                                "distance": dist,
                            })
                except Exception as e:
                    logger.warning(f"ChromaDB query warning: {e}. Falling back to SQLite search.")

        # Always use SQLite ranked multi-term search if ChromaDB is disabled or returned empty
        if not retrieved:
            fallback_articles = db.search_articles(query_text, limit=n_results)
            for art in fallback_articles:
                content_snippet = (art.get("content_full") or art.get("summary_short") or "")[:900]
                doc_text = (
                    f"Title: {art['title']}\n"
                    f"Source: {art['source']}\n"
                    f"Date: {art.get('digest_date') or art.get('published_at')}\n"
                    f"Summary: {art.get('summary_short', '')}\n"
                    f"Content: {content_snippet}"
                )
                retrieved.append({
                    "content": doc_text,
                    "metadata": {
                        "article_id": art["id"],
                        "title": art["title"],
                        "url": art["url"],
                        "source": art["source"],
                        "published_at": art["published_at"],
                    },
                    "distance": 0.5,
                })

        return retrieved

    def answer_question(
        self,
        question: str,
        digest_date: Optional[str] = None,
        chat_history: Optional[List[Dict[str, str]]] = None,
        provider: Optional[str] = None,
        database=None,
    ) -> Dict[str, Any]:
        """Generate a grounded answer to a user question using retrieved context."""
        target_db = database or db
        retrieved_docs = self.query(question, n_results=5, digest_date=None)

        top_stories_context = ""
        sources = []
        if digest_date:
            today_articles = target_db.get_articles_by_digest_date(digest_date)
            if today_articles:
                top_stories_context = f"--- ARTICLES FROM {digest_date} DIGEST ---\n"
                for art in today_articles[:6]:
                    top_stories_context += (
                        f"• Title: {art['title']}\n"
                        f"  Source: {art['source']} ({art['url']})\n"
                        f"  Summary: {art['summary_short']}\n\n"
                    )
                    sources.append({"title": art["title"], "url": art["url"], "source": art["source"]})

        rag_context = "--- HISTORICAL & SEARCH RETRIEVED CONTEXT ---\n"
        for item in retrieved_docs:
            meta = item.get("metadata", {})
            rag_context += f"• {item['content'][:900]}\n  Source URL: {meta.get('url')}\n\n"
            if meta.get("url") and meta.get("title"):
                sources.append({"title": meta.get("title"), "url": meta.get("url"), "source": meta.get("source")})

        unique_sources = []
        seen_urls = set()
        for s in sources:
            if s["url"] and s["url"] not in seen_urls:
                seen_urls.add(s["url"])
                unique_sources.append(s)

        history_text = ""
        if chat_history:
            for msg in chat_history[-6:]:
                role = "User" if msg.get("role") == "user" else "Assistant"
                history_text += f"{role}: {msg.get('content')}\n"

        prompt = f"""
{top_stories_context}
{rag_context}

{"--- CONVERSATION HISTORY ---" if history_text else ""}
{history_text}

--- USER QUESTION ---
{question}

Please answer the question accurately and informatively based on the context above.
"""

        chosen_provider = (provider or config.LLM_PROVIDER or "gemini").lower()
        llm_res = generate_with_fallback(
            prompt=prompt,
            system_prompt=RAG_SYSTEM_PROMPT,
            temperature=0.3,
            preferred_provider=chosen_provider,
            database=target_db,
        )

        return {
            "answer": llm_res["text"],
            "sources": unique_sources[:6],
            "provider": llm_res["provider"],
            "provider_name": llm_res["provider_name"],
            "requested_provider": llm_res["requested_provider"],
            "requested_provider_name": llm_res["requested_provider_name"],
            "fallback_used": llm_res["fallback_used"],
            "fallback_reason_brief": llm_res.get("fallback_reason_brief"),
            "fallback_error_detail": llm_res.get("fallback_error_detail"),
        }


rag = RAGService()
