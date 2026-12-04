# 🤖 Daily AI News Telegram Bot + Deep-Dive Chat

An automated system that fetches the last 24 hours of AI news, generates a concise daily intelligence brief, delivers it to your **Telegram** (100% free forever) with a deep-dive link/button, and hosts a mobile-friendly web chat interface powered by RAG to explore today's stories and past news archives.

---

## 🌟 Key Features

1. **Multi-Source News Aggregation**: Collects breaking AI news from:
   - Official Lab Blogs (OpenAI, Google DeepMind)
   - Tech News RSS (TechCrunch AI, VentureBeat, Ars Technica, The Verge, MIT Tech Review)
   - Community & Research (Hacker News, Hugging Face Daily Papers, arXiv, Reddit)
2. **AI Impact Scoring & Summarization**: Ranks candidate stories (1–10) and writes a punchy daily digest.
3. **Free Telegram Delivery (Single & Multi-User)**: Sends formatted digests directly to your Telegram with zero per-message fees, zero template approvals, an automatic clickable deep-dive button on HTTPS, and multi-user broadcast delivery.
4. **Self-Service User Onboarding (`/signup` + `/start`)**: Share a single `/signup` link where new users enter their name and Telegram username, then open your bot and tap `/start` to auto-register (and `/stop` anytime to unsubscribe).
5. **Interactive Web Chat Window (RAG)**:
   - Opens via `/chat?date=YYYY-MM-DD` with today's digest preloaded.
   - One-click suggestion chips for fast deep dives.
   - Persistent SQLite + ChromaDB vector store for querying past AI news with source citations.
6. **Pluggable Free LLM Providers + Quota Protection & Auto-Failover**:
   - Supports **Google Gemini**, **Groq**, and **OpenRouter**, switchable from the `/chat` UI dropdown or via `python main.py --action=setup`.
   - Tracks daily usage per provider (`GEMINI_DAILY_LIMIT`, `GROQ_DAILY_LIMIT`, `OPENROUTER_DAILY_LIMIT` + upstream `x-ratelimit-remaining-requests` headers when available) and displays a live remaining quota badge in `/chat`.
   - When the selected model hits its limit, prompts the user with 1-click buttons to switch to another available model; if a model fails or exhausts mid-request, automatically fails over to another configured provider and notifies the user with a brief reason and expandable error details.
7. **\$0 Daily Automation**: Automated morning cron via **GitHub Actions** (`--action=daily_brief` processes new `/start`/`/stop` registrations, ingests news, generates the brief, and delivers to all active users).

---

## 🔄 Chat Architecture & Communication Flow

```mermaid
flowchart TD
    UI["Browser UI (/chat)"] -->|"POST /api/chat (message, date, model, history)"| API["FastAPI Server (src/web/app.py)"]
    API --> QCheck{"Selected Model<br/>Quota Left?"}
    QCheck -->|"Exhausted (429)"| Switch["Prompt User to Switch Model<br/>(1-Click Retry)"]
    QCheck -->|"Available"| RAG["RAG Service (src/core/rag.py)<br/>Fetch Digest + Top 5 Archive Matches"]
    RAG -->|"Prompt + Context + Last 6 Turns"| LLM["LLM Failover Harness (src/core/llm.py)<br/>Gemini / Groq / OpenRouter"]
    LLM -->|"Success"| DB["Update provider_usage in SQLite<br/>(requests_used + rate-limit headers)"]
    LLM -->|"Error or 429 Mid-Request"| Failover["Auto-Switch to Next<br/>Configured Provider"]
    Failover -->|"Success"| DB
    DB -->|"Reply + Sources + Remaining Quota + Failover Notice"| UI
```

---

## 🚀 Quick Setup

### 1. Create Your Free Telegram Bot (1 Minute)
1. Open Telegram and search for **`@BotFather`**.
2. Send `/newbot`, choose a name and username (must end in `bot`).
3. Copy the **Bot Token** BotFather gives you.
4. Open your new bot's chat link and tap **Start** (send `/start`).

### 2. Configure `.env`
Copy `.env.example` to `.env`:
```powershell
copy .env.example .env
```
Add your keys in `.env`:
```ini
LLM_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash

TELEGRAM_BOT_TOKEN=paste_botfather_token_here
```
Then auto-discover your Telegram Chat ID:
```powershell
python main.py --action=telegram_id
```
Paste the printed `TELEGRAM_CHAT_ID=...` line into `.env`.

### 3. Available CLI Commands
* **Find your Telegram Chat ID:**
  ```powershell
  python main.py --action=telegram_id
  ```
* **Fetch & score latest AI news:**
  ```powershell
  python main.py --action=ingest
  ```
* **Generate today's brief:**
  ```powershell
  python main.py --action=digest
  ```
* **Send brief to Telegram:**
  ```powershell
  python main.py --action=send
  ```
* **Process Telegram `/start` & `/stop` user registrations:**
  ```powershell
  python main.py --action=register
  ```
* **Run full daily pipeline (Register → Ingest → Digest → Multi-User Send):**
  ```powershell
  python main.py --action=daily_brief
  ```
* **Start the Web Chat & Signup Server:**
  ```powershell
  python main.py --action=serve
  ```
  Open [http://localhost:8000/chat](http://localhost:8000/chat) for chat or [http://localhost:8000/signup](http://localhost:8000/signup) for user onboarding.

---

## 👥 Multi-User Onboarding Flow

Share the simple user guide with anyone you want to subscribe: **[USER_ONBOARDING.md](USER_ONBOARDING.md)**.

1. Share your hosted signup link: `https://<your-app-domain>/signup` (e.g. `https://ai-news-copilot.onrender.com/signup`).
2. Users enter their **Name** and **Telegram Username** (`POST /api/signup`).
3. On the confirmation screen, they click **Open `@YourBot` on Telegram** and send `/start`.
4. On Render (`https://...`), the app automatically registers a Telegram webhook (`/api/telegram/webhook`), so `/start` replies **immediately** with a welcome message and a **"💬 Open AI News Chat"** button (`/chat`). Users can also send `/latest`, `/chat`, or `/stop` anytime.
5. Before each daily brief in GitHub Actions, `main.py` syncs live Render users via `/api/users/sync` (and falls back to `getUpdates` locally) so everyone stays persisted across deployments.
6. Check subscriber counts anytime via `GET /api/users/stats`.

---

## ☁️ Free Cloud Deployment (Render + GitHub Actions)

1. Push this repository to a GitHub repo (`.gitignore` protects `.env` and recovery files automatically).
2. Deploy the web chat app for free on **Render**:
   - Go to [https://dashboard.render.com/](https://dashboard.render.com/) → **New +** → **Blueprint** → select your GitHub repo (`render.yaml` configures everything automatically on the Free plan!).
   - Fill in your secret env vars (`GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) and optional daily chat caps (`GEMINI_DAILY_LIMIT=200`, `GROQ_DAILY_LIMIT=200`, `OPENROUTER_DAILY_LIMIT=150`), then copy your live Render URL (e.g., `https://ai-news-copilot.onrender.com`).
3. Turn on the **8:00 AM Daily Telegram Schedule** in GitHub:
   - In GitHub: **Settings → Secrets and variables → Actions**, add:
     - `GEMINI_API_KEY` (and optionally `GROQ_API_KEY`, `OPENROUTER_API_KEY`)
     - `TELEGRAM_BOT_TOKEN`
     - `TELEGRAM_CHAT_ID`
     - `WEB_BASE_URL` = your live Render URL (e.g., `https://ai-news-copilot.onrender.com`)
   - Every morning at 8:00 AM IST, GitHub Actions fetches the latest 24h AI news, sends your Telegram brief with a **clickable `[💬 Deep-Dive & Ask Past News]` button**, and commits the updated `data/news_archive.db` so Render auto-syncs with the new archive!
4. **Guarantee Exact 8:00 AM IST Delivery (Recommended)**:
   - GitHub Actions' built-in `schedule` cron can be delayed by 1–10+ hours during peak UTC load.
   - To trigger delivery at **exact** 8:00 AM IST every day for free using [cron-job.org](https://cron-job.org/):
     - **Option A (Recommended — triggers GitHub Actions immediately & persists DB):**
       Create a daily `08:00 Asia/Kolkata` `POST` job to:
       `https://api.github.com/repos/<owner>/<repo>/actions/workflows/daily_brief.yml/dispatches`
       with headers `Authorization: Bearer <GITHUB_PAT>` and `Accept: application/vnd.github+json`, and JSON body `{"ref":"main"}`.
     - **Option B (Triggers Render directly):**
       Create a daily `08:00 Asia/Kolkata` `POST` job to:
       `https://ai-news-copilot.onrender.com/api/jobs/daily-brief`
       with header `X-Cron-Secret: <your CRON_SECRET>` (returns `202 Accepted` immediately so it never times out).
   - GitHub's scheduled cron passes `--skip-if-sent`, so it acts as a backup without sending duplicate messages.
