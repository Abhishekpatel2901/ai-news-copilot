# Daily AI News Bot (Telegram) + Deep-Dive Chat: Implementation Plan

## Project Overview
An automated system that fetches the last 24 hours of AI news, generates a concise daily intelligence brief, delivers it to Telegram (100% free official Bot API) with a deep-dive link/button, and hosts a mobile-friendly web chat interface powered by RAG to query today's stories and past news archives.

---

## Architecture & Technology Stack
- **Language**: Python 3.12
- **Default LLM**: Google Gemini (`gemini-3.5-flash` with multi-model failover + pluggable Groq & OpenRouter support)
- **News Ingestion**: RSS feeds (TechCrunch AI, VentureBeat, Ars Technica, The Verge, MIT Tech Review, OpenAI, DeepMind), Hugging Face Daily Papers API, Hacker News Algolia API, arXiv
- **Scraper / Cleaner**: `trafilatura` + `beautifulsoup4` + `feedparser`
- **Database**: SQLite (`data/news_archive.db`) + ChromaDB (`data/chroma_db`) for RAG
- **Messaging Layer**: Official Telegram Bot API (`src/delivery/telegram_sender.py`)
- **Web Chat Application**: FastAPI + HTML/Tailwind CSS + JavaScript
- **Daily Automation**: GitHub Actions (`.github/workflows/daily_brief.yml`)

---

## Implementation Progress Tracker

### Phase 1: Ingestion Pipeline & Core Foundation
- [x] Project scaffolding, `.gitignore`, `.env.example`, `requirements.txt`, `src/core/config.py`
- [x] SQLite storage (`src/core/database.py`)
- [x] Multi-source news fetchers (`src/ingestion/sources.py`)
- [x] Full-text cleaner (`src/ingestion/scraper.py`)
- [x] Pluggable LLM interface with multi-model 503/429 failover (`src/core/llm.py`)
- [x] Impact scoring with heuristic fallback (`src/ingestion/scorer.py`)

### Phase 2: Vector Knowledge Base (RAG) & Daily Summarizer
- [x] ChromaDB vector store with SQLite fallback (`src/core/rag.py`)
- [x] Clean daily brief formatter (`src/core/summarizer.py`)

### Phase 3: Interactive Web Chat Interface
- [x] FastAPI web server (`src/web/app.py`)
- [x] Mobile-responsive chat UI with fixed scrolling & dynamic story chips (`src/web/templates/index.html`)
- [x] Grounded RAG chat with clickable source citations
- [x] **Step 2 Done:** Added 3-model switcher dropdown (`Gemini`, `Groq`, `OpenRouter`), past-digest date selector, `/api/models`, and interactive `--action=setup` wizard

### Phase 4: Telegram Delivery & Automation
- [x] Removed obsolete Twilio / CallMeBot / GREEN-API files and dependencies
- [x] Implemented Official Telegram Bot sender (`src/delivery/telegram_sender.py`) with HTML formatting, clickable inline button (on HTTPS), and `--action=telegram_id` helper
- [x] Master CLI runner (`main.py`)
- [x] GitHub Actions daily cron workflow (`.github/workflows/daily_brief.yml`)

### Phase 5: Verification & Deployment
- [x] Verified live news ingestion, SQLite storage, ChromaDB RAG, and `/api/chat` endpoint
- [x] Sent and verified live daily AI brief delivery on Telegram
- [x] Verified Step 2 upgrades (3-model switcher, past date switcher, dynamic story chips)
- [x] Verified all 3 free LLM providers live (Gemini, Groq `openai/gpt-oss-120b`, OpenRouter `:free` with auto-failover)
- [x] **Step 3 Deployed:** Live on Render (`https://ai-news-copilot.onrender.com`) with `200 OK`, all 3 free AI models active, and ready for GitHub Actions daily 8:00 AM IST Telegram cron!

### Phase 6: Multi-User Scaling (Phase 1 MVP)
- [x] Added `users` table and user CRUD/status methods in `src/core/database.py` (with `NULL`-safe `telegram_chat_id` uniqueness and case-insensitive username matching)
- [x] Added `/start` and `/stop` polling, welcome messages, and unsubscribe confirmations in `src/delivery/telegram_sender.py`
- [x] Added `/signup` web form (`src/web/templates/signup.html`), `POST /api/signup`, and `GET /api/users/stats` in `src/web/app.py`
- [x] Updated `main.py` (`--action=register`, `run_process_registrations`, and multi-recipient `run_send_telegram` with `.env` fallback) and `.github/workflows/daily_brief.yml`
- [x] Added and verified multi-user unit tests in `tests/test_multiuser.py`
