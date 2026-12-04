import asyncio
import hmac
import logging
import threading
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, List
import httpx
from fastapi import FastAPI, Request, Query, Header, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from src.core.config import config
from src.core.database import db
from src.core.llm import get_available_models, AllProvidersFailedError
from src.core.rag import rag
from src.core.registration import handle_telegram_command
from src.delivery.telegram_sender import telegram_sender

logger = logging.getLogger(__name__)
_daily_brief_lock = threading.Lock()
_recent_update_ids: deque = deque(maxlen=500)
_update_ids_lock = threading.Lock()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Auto-register Telegram webhook on public HTTPS deployments for instant /start replies."""
    base_url = config.WEB_BASE_URL
    if (
        base_url.startswith("https://")
        and "localhost" not in base_url
        and "127.0.0.1" not in base_url
        and telegram_sender.is_token_configured()
    ):
        webhook_url = f"{base_url}/api/telegram/webhook"
        threading.Thread(
            target=telegram_sender.set_webhook,
            args=(webhook_url,),
            daemon=True,
        ).start()
    yield


app = FastAPI(title="AI News Copilot", version="1.0.0", lifespan=lifespan)


@app.get("/health")
async def health_check():
    """Health check endpoint for Render / Railway / uptime monitoring."""
    latest = db.get_latest_digest()
    return {
        "status": "ok",
        "latest_digest_date": latest["date"] if latest else None,
        "rag_mode": "chromadb" if config.USE_CHROMADB else "sqlite_ranked",
    }

# Setup template engine
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str
    date: Optional[str] = None
    provider: Optional[str] = None
    history: Optional[List[ChatMessage]] = []


def _get_history_dates(limit: int = 30) -> List[str]:
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT date FROM daily_digests ORDER BY date DESC LIMIT ?", (limit,))
        return [row["date"] for row in cursor.fetchall()]


@app.get("/", response_class=HTMLResponse)
@app.get("/chat", response_class=HTMLResponse)
async def chat_page(request: Request, date: Optional[str] = Query(None)):
    """Render the responsive mobile/desktop chat interface."""
    target_date = date
    digest = None

    if target_date:
        digest = db.get_daily_digest(target_date)

    if not digest:
        digest = db.get_latest_digest()
        if digest:
            target_date = digest["date"]

    articles = []
    if target_date:
        articles = db.get_articles_by_digest_date(target_date)

    history_dates = _get_history_dates(limit=30)
    models = get_available_models(database=db)

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "date": target_date,
            "digest": digest,
            "articles": articles,
            "top_stories": [a for a in articles if a.get("is_top_story")][:4],
            "history_dates": history_dates,
            "models": models,
            "default_provider": config.LLM_PROVIDER,
        },
    )


@app.get("/api/models")
async def list_models():
    """Return the 3 free-tier LLM options, config status, and remaining daily quota."""
    return {
        "default_provider": config.LLM_PROVIDER,
        "models": get_available_models(database=db),
    }


@app.get("/api/digest")
async def get_digest(date: Optional[str] = None):
    """Retrieve digest and article details for a given date."""
    digest = db.get_daily_digest(date) if date else db.get_latest_digest()
    if not digest:
        return JSONResponse({"status": "not_found", "message": "No digest found"}, status_code=404)

    articles = db.get_articles_by_digest_date(digest["date"])
    return {
        "date": digest["date"],
        "digest_text": digest["digest_text"],
        "deep_dive_link": digest["deep_dive_link"],
        "articles": articles,
    }


@app.get("/api/history")
async def get_history():
    """Retrieve list of all stored digest dates."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT date, created_at FROM daily_digests ORDER BY date DESC LIMIT 30")
        rows = [dict(r) for r in cursor.fetchall()]
        return {"history": rows}


@app.post("/api/chat")
async def chat_endpoint(payload: ChatRequest):
    """Deep-dive RAG chat endpoint with quota tracking, switch prompts, and auto-failover."""
    if not payload.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    chosen_provider = (payload.provider or config.LLM_PROVIDER or "gemini").lower().strip()
    models = get_available_models(database=db)
    models_by_id = {m["id"]: m for m in models}
    chosen_meta = models_by_id.get(chosen_provider)

    if chosen_meta and chosen_meta["quota"]["exhausted"]:
        alternatives = [
            m for m in models
            if m["id"] != chosen_provider and m["configured"] and not m["quota"]["exhausted"]
        ]
        return JSONResponse(
            status_code=429,
            content={
                "error_code": "MODEL_EXHAUSTED",
                "detail": f"{chosen_meta['name']} has reached its daily limit.",
                "requested_provider": chosen_provider,
                "requested_provider_name": chosen_meta["name"],
                "available_alternatives": alternatives,
                "models": models,
            },
        )

    history_dicts = [{"role": m.role, "content": m.content} for m in (payload.history or [])]

    try:
        response_data = await asyncio.to_thread(
            rag.answer_question,
            question=payload.message,
            digest_date=payload.date,
            chat_history=history_dicts,
            provider=chosen_provider,
            database=db,
        )
        return {
            "reply": response_data["answer"],
            "sources": response_data.get("sources", []),
            "provider": response_data.get("provider", chosen_provider),
            "provider_name": response_data.get("provider_name"),
            "requested_provider": response_data.get("requested_provider", chosen_provider),
            "requested_provider_name": response_data.get("requested_provider_name"),
            "fallback_used": response_data.get("fallback_used", False),
            "fallback_reason_brief": response_data.get("fallback_reason_brief"),
            "fallback_error_detail": response_data.get("fallback_error_detail"),
            "models": get_available_models(database=db),
        }
    except AllProvidersFailedError as e:
        return JSONResponse(
            status_code=503,
            content={
                "error_code": "ALL_MODELS_FAILED",
                "reply": f"All configured AI models failed: {e.brief}",
                "error_brief": e.brief,
                "error_detail": e.detail,
                "sources": [],
                "models": get_available_models(database=db),
            },
        )
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={
                "reply": f"Sorry, I encountered an error processing your request: {str(e)}",
                "error_brief": "Unexpected server error",
                "error_detail": str(e),
                "sources": [],
                "models": get_available_models(database=db),
            },
        )


@app.get("/api/search")
async def search_news(q: str = Query(..., min_length=2)):
    """Keyword search across historical news items."""
    results = db.search_articles(q, limit=10)
    return {"query": q, "results": results}


class SignupRequest(BaseModel):
    name: str
    telegram_username: str


@app.get("/signup", response_class=HTMLResponse)
async def signup_page(request: Request):
    """Render the user signup form with a direct Telegram bot link."""
    bot_username = ""
    if config.TELEGRAM_BOT_TOKEN and not config.TELEGRAM_BOT_TOKEN.startswith("your_"):
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/getMe",
                )
            if resp.status_code == 200:
                bot_data = resp.json()
                bot_username = bot_data.get("result", {}).get("username", "")
        except Exception:
            pass
    return templates.TemplateResponse(
        request=request,
        name="signup.html",
        context={"bot_username": bot_username},
    )


@app.post("/api/signup")
async def signup_user(payload: SignupRequest):
    """Register or reactivate a user from the signup form."""
    name = payload.name.strip()
    username = payload.telegram_username.strip().lstrip("@")
    if not name or not username:
        raise HTTPException(status_code=400, detail="Name and Telegram username are required.")

    existing = db.get_user_by_username(username)
    if existing:
        if not existing.get("is_active") and existing.get("telegram_chat_id"):
            db.reactivate_user(existing["telegram_chat_id"])
            return {
                "status": "reactivated",
                "message": f"Welcome back {name}! Your subscription for @{username} has been reactivated.",
            }
        return {
            "status": "already_registered",
            "message": f"@{username} is already registered! Just send /start to our bot on Telegram.",
        }

    user_id = str(uuid.uuid4())
    success = db.add_user(user_id=user_id, name=name, telegram_username=username)
    if success:
        return {
            "status": "success",
            "message": f"Welcome {name}! Now open our Telegram bot and send /start to activate.",
        }
    else:
        raise HTTPException(status_code=500, detail="Failed to register. Please try again.")


@app.get("/api/users/stats")
async def user_stats():
    stats = db.get_user_count()
    return stats


@app.get("/api/users/sync")
async def export_users_for_sync(
    x_cron_secret: Optional[str] = Header(None),
    x_sync_token: Optional[str] = Header(None),
):
    """Protected endpoint allowing GitHub Actions to pull live Render signups/stops."""
    expected_sync = telegram_sender.get_sync_token()
    cron_ok = bool(config.CRON_SECRET and x_cron_secret and hmac.compare_digest(x_cron_secret, config.CRON_SECRET))
    sync_ok = bool(expected_sync and x_sync_token and hmac.compare_digest(x_sync_token, expected_sync))
    if not (cron_ok or sync_ok):
        raise HTTPException(status_code=401, detail="Unauthorized sync request")
    return {"users": db.get_all_users()}


@app.post("/api/telegram/webhook")
async def telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: Optional[str] = Header(None),
):
    """Handle Telegram bot commands (/start, /stop, /chat, /latest) instantaneously."""
    expected_secret = telegram_sender.get_webhook_secret()
    if expected_secret:
        if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
            x_telegram_bot_api_secret_token, expected_secret
        ):
            raise HTTPException(status_code=403, detail="Invalid Telegram webhook secret")

    update = await request.json()
    update_id = update.get("update_id")
    if update_id is not None:
        with _update_ids_lock:
            if update_id in _recent_update_ids:
                return {"ok": True, "deduped": True}
            _recent_update_ids.append(update_id)

    msg = update.get("message") or update.get("edited_message") or {}
    text = (msg.get("text") or "").strip()
    chat = msg.get("chat") or {}
    chat_id = str(chat.get("id") or "").strip()
    if not chat_id or not text:
        return {"ok": True, "ignored": True}

    result = await asyncio.to_thread(
        handle_telegram_command,
        chat_id=chat_id,
        username=chat.get("username", ""),
        first_name=chat.get("first_name", ""),
        command=text,
        database=db,
    )
    return {"ok": True, **result}


@app.post("/api/jobs/daily-brief")
async def trigger_daily_brief(
    x_cron_secret: Optional[str] = Header(None),
    secret: Optional[str] = Query(None),
    force: bool = Query(False),
):
    """Protected endpoint to trigger daily brief in the background (returns 202 immediately)."""
    provided_secret = x_cron_secret or secret
    if not config.CRON_SECRET or provided_secret != config.CRON_SECRET:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Cron-Secret header")

    if not _daily_brief_lock.acquire(blocking=False):
        return JSONResponse(status_code=202, content={"status": "already_running"})

    def _run_job():
        from main import run_daily_brief
        try:
            asyncio.run(run_daily_brief(skip_if_sent=not force))
        except Exception as e:
            logger.exception(f"Background daily brief job failed: {e}")
        finally:
            _daily_brief_lock.release()

    threading.Thread(target=_run_job, daemon=True).start()
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return JSONResponse(
        status_code=202,
        content={"status": "started", "date": today_str},
    )
