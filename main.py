import sys
import argparse
import asyncio
import logging
from datetime import datetime, timezone
import uuid
import uvicorn

# Ensure UTF-8 output encoding for emojis on Windows console
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
# Silence httpx INFO logs so URLs containing API keys/tokens are never printed
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("AINewsBot")

from src.core.config import config
from src.core.database import db
from src.ingestion.sources import NewsFetcher
from src.ingestion.scraper import scraper
from src.ingestion.scorer import scorer
from src.core.rag import rag
from src.core.summarizer import summarizer
from src.core.llm import get_available_models
from src.delivery.telegram_sender import telegram_sender


async def run_ingestion(enrich_top: int = 15):
    """Fetch from all feeds, enrich with full text, score, and store."""
    logger.info("=" * 60)
    logger.info("Step 1: Fetching recent AI news from all sources...")
    fetcher = NewsFetcher(hours_lookback=36)
    raw_articles = await fetcher.fetch_all()

    # If slow news cycle / weekend, expand lookback to 48 hours
    if len(raw_articles) < 4:
        logger.info("Fewer than 4 articles found in 36h window. Expanding lookback to 48h...")
        fetcher = NewsFetcher(hours_lookback=48)
        raw_articles = await fetcher.fetch_all()

    logger.info(f"Found {len(raw_articles)} candidate articles.")
    if not raw_articles:
        logger.warning("No articles found in the lookback window.")
        return []

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for a in raw_articles:
        a["digest_date"] = today_str
        a["fetched_at"] = datetime.now(timezone.utc).isoformat()

    logger.info("=" * 60)
    logger.info("Step 2: Scoring articles for impact & relevance...")
    scored_articles = scorer.score_articles(raw_articles)

    logger.info("=" * 60)
    logger.info(f"Step 3: Enriching top {enrich_top} articles with full-text content...")
    top_candidates = scored_articles[:enrich_top]
    enriched_top = await scraper.enrich_batch(top_candidates)
    final_articles = enriched_top + scored_articles[enrich_top:]

    logger.info("=" * 60)
    logger.info("Step 4: Saving articles to database & vector archive...")
    db.save_articles_batch(final_articles)
    rag.index_articles(final_articles[:20])

    top_stories = [a for a in final_articles if a.get("is_top_story")]
    logger.info(f"Ingestion complete! Selected {len(top_stories)} top stories for today's brief.")
    for i, s in enumerate(top_stories):
        logger.info(f"  {i + 1}. [{s.get('impact_score')} pts] {s.get('title')} ({s.get('source')})")

    return final_articles


def run_generate_digest(date_str: str = None):
    """Generate the daily AI brief from today's top stories."""
    if not date_str:
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    top_stories = db.get_top_stories_for_date(date_str)
    if not top_stories:
        logger.info(f"No top stories found specifically for {date_str}. Checking all articles for {date_str}...")
        all_stories = db.get_articles_by_digest_date(date_str)
        top_stories = all_stories[: config.TOP_STORIES_COUNT]

    if not top_stories:
        logger.info("No articles for today yet. Checking latest stored stories from archive...")
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM articles WHERE is_top_story = 1 ORDER BY published_at DESC LIMIT ?",
                (config.TOP_STORIES_COUNT,),
            )
            top_stories = [dict(r) for r in cursor.fetchall()]

    if not top_stories:
        logger.info("Database archive is empty. Running news ingestion now...")
        asyncio.run(run_ingestion())
        top_stories = db.get_top_stories_for_date(date_str)

    if not top_stories:
        logger.error("Cannot generate digest: No articles available.")
        return None

    logger.info(f"Generating daily AI brief for {date_str} ({len(top_stories)} stories)...")
    result = summarizer.generate_digest(top_stories, date_str=date_str)

    print("\n" + "=" * 40)
    print("GENERATED DAILY BRIEF PREVIEW:")
    print("=" * 40)
    print(result["digest_text"])
    print("=" * 40 + "\n")

    return result


def run_send_telegram(date_str: str = None):
    """Send latest or specified date's digest to all active registered users (and configured admin chat)."""
    if date_str:
        digest_record = db.get_daily_digest(date_str)
    else:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        digest_record = db.get_daily_digest(today_str)
        if not digest_record:
            digest_record = db.get_latest_digest()
        date_str = digest_record["date"] if digest_record else today_str

    if not digest_record:
        logger.info(f"No existing digest found. Generating one now for {date_str}...")
        digest_record = run_generate_digest(date_str)

    if not digest_record:
        logger.error("Failed to retrieve or generate digest.")
        return False

    message_body = digest_record["digest_text"]
    deep_dive_link = digest_record.get("deep_dive_link")

    users = db.get_active_users()
    recipients = list(users)

    # Keep delivering to configured TELEGRAM_CHAT_ID unless already tracked in users table
    admin_chat_id = (config.TELEGRAM_CHAT_ID or "").strip()
    if (
        admin_chat_id
        and not admin_chat_id.startswith("your_")
        and db.get_user_by_chat_id(admin_chat_id) is None
    ):
        recipients.append({
            "name": "Admin (.env)",
            "telegram_chat_id": admin_chat_id,
            "_env_fallback": True,
        })

    if not recipients:
        logger.warning("No active Telegram recipients found.")
        return False

    logger.info(f"Sending digest to {len(recipients)} recipient(s)...")
    success_count = 0
    fail_count = 0
    for user in recipients:
        chat_id = user.get("telegram_chat_id")
        name = user.get("name", "Unknown")
        if not chat_id:
            logger.warning(f"User {name} has no chat_id, skipping.")
            fail_count += 1
            continue
        res = telegram_sender.send_digest(message_body, deep_dive_link=deep_dive_link, chat_id=chat_id)
        if res["success"]:
            success_count += 1
            if not user.get("_env_fallback"):
                db.update_user_delivery(chat_id)
            logger.info(f"Delivered to {name} (chat_id={chat_id})")
        else:
            fail_count += 1
            logger.warning(f"Failed for {name}: {res.get('error')}")

    logger.info(f"Delivery complete: {success_count} succeeded, {fail_count} failed out of {len(recipients)} recipient(s).")
    if success_count > 0:
        db.mark_digest_sent(date_str, f"multi:{success_count}")
    return success_count > 0


def run_discover_telegram_id():
    """Helper to find the user's Telegram Chat ID after they send /start to their bot."""
    info = telegram_sender.discover_chat_id()
    if not info:
        print("\nCould not find a recent chat with your bot.")
        print("Make sure you:")
        print("  1. Set TELEGRAM_BOT_TOKEN in .env")
        print("  2. Opened your bot in Telegram and sent /start (or 'hi')")
        print("  3. Re-ran: python main.py --action=telegram_id\n")
        return

    print("\n" + "=" * 45)
    print("FOUND YOUR TELEGRAM CHAT ID!")
    print("=" * 45)
    print(f"Name:    {info.get('first_name')} (@{info.get('username')})")
    print(f"Chat ID: {info['chat_id']}")

    # Automatically save TELEGRAM_CHAT_ID into .env if present
    env_path = config.DATABASE_PATH.parent.parent / ".env"
    if env_path.exists():
        import re
        env_text = env_path.read_text(encoding="utf-8")
        if re.search(r"^TELEGRAM_CHAT_ID=.*$", env_text, flags=re.MULTILINE):
            env_text = re.sub(
                r"^TELEGRAM_CHAT_ID=.*$",
                f"TELEGRAM_CHAT_ID={info['chat_id']}",
                env_text,
                flags=re.MULTILINE,
            )
            env_path.write_text(env_text, encoding="utf-8")
            print("\nSaved TELEGRAM_CHAT_ID into .env automatically!")
            print("Now run: python main.py --action=send")
    print("=" * 45 + "\n")


def run_process_registrations():
    """Poll Telegram for /start and /stop commands to register, link, or deactivate users."""
    logger.info("Checking for new Telegram bot registrations...")
    updates = telegram_sender.poll_new_starts()
    if not updates:
        logger.info("No new registration commands found.")
        return
    registered = 0
    deactivated = 0
    reactivated = 0
    for update in updates:
        chat_id = update["chat_id"]
        username = update["username"]
        first_name = update["first_name"] or username or "User"
        if update["action"] == "start":
            existing = db.get_user_by_chat_id(chat_id)
            if existing and existing.get("is_active"):
                logger.info(f"User {first_name} (@{username}) already registered and active.")
                continue
            elif existing and not existing.get("is_active"):
                db.reactivate_user(chat_id)
                telegram_sender.send_welcome_message(chat_id)
                reactivated += 1
                logger.info(f"Re-activated user {first_name} (@{username})")
            else:
                # Link pre-registered web signup user by Telegram username if present
                by_username = db.get_user_by_username(username) if username else None
                if by_username:
                    db.update_user_chat_id(username, chat_id)
                    telegram_sender.send_welcome_message(chat_id)
                    registered += 1
                    logger.info(f"Linked web signup user {by_username.get('name')} (@{username}), chat_id={chat_id}")
                else:
                    user_id = str(uuid.uuid4())
                    db.add_user(
                        user_id=user_id,
                        name=first_name,
                        telegram_username=username,
                        telegram_chat_id=chat_id,
                    )
                    telegram_sender.send_welcome_message(chat_id)
                    registered += 1
                    logger.info(f"Registered new user: {first_name} (@{username}), chat_id={chat_id}")
        elif update["action"] == "stop":
            if db.deactivate_user(chat_id):
                telegram_sender.send_stop_confirmation(chat_id)
                deactivated += 1
                logger.info(f"Deactivated user: {first_name} (@{username})")
    logger.info(f"Registration summary: {registered} new, {reactivated} reactivated, {deactivated} deactivated")


async def run_daily_brief(skip_if_sent: bool = False):
    """End-to-end scheduled pipeline: Register -> Ingest -> Summarize -> Multi-User Dispatch."""
    logger.info("Starting Daily AI Brief pipeline run...")
    run_process_registrations()
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    if skip_if_sent:
        existing = db.get_daily_digest(today_str)
        if existing and existing.get("sent_to_whatsapp"):
            logger.info(f"Daily brief for {today_str} was already sent. Skipping duplicate run.")
            return

    await run_ingestion()
    run_generate_digest(today_str)
    run_send_telegram(today_str)
    stats = db.get_user_count()
    logger.info(f"Daily brief pipeline completed! Users: {stats['active']} active, {stats['connected']} connected, {stats['total']} total")


def run_interactive_setup():
    """Interactive wizard to pick default free AI model and update .env."""
    import re
    models = get_available_models()
    print("\n" + "=" * 52)
    print("AI NEWS BOT — FREE MODEL SELECTION")
    print("=" * 52)
    for idx, m in enumerate(models, 1):
        status = "READY" if m["configured"] else "Needs free API key"
        current = " [CURRENT]" if m["id"] == config.LLM_PROVIDER else ""
        print(f"  {idx}. {m['name']}{current}")
        print(f"     {m['description']} | Status: {status}")
        if not m["configured"]:
            print(f"     Free key: {m['signup_url']}")
    print("=" * 52)

    choice = input("Choose default model (1, 2, or 3) [Enter to keep current]: ").strip()
    if choice not in {"1", "2", "3"}:
        print(f"Keeping current default model: {config.LLM_PROVIDER}")
        return

    chosen = models[int(choice) - 1]
    env_path = config.DATABASE_PATH.parent.parent / ".env"
    if not env_path.exists():
        print(".env file not found. Copy .env.example to .env first.")
        return

    env_text = env_path.read_text(encoding="utf-8")
    env_text = re.sub(r"^LLM_PROVIDER=.*$", f"LLM_PROVIDER={chosen['id']}", env_text, flags=re.MULTILINE)

    key_var = {
        "gemini": "GEMINI_API_KEY",
        "groq": "GROQ_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
    }[chosen["id"]]

    if not chosen["configured"]:
        api_key = input(f"Paste your free {key_var} (from {chosen['signup_url']}) [Enter to skip]: ").strip()
        if api_key:
            env_text = re.sub(rf"^{key_var}=.*$", f"{key_var}={api_key}", env_text, flags=re.MULTILINE)

    env_path.write_text(env_text, encoding="utf-8")
    print(f"\nSaved! Default AI model is now set to: {chosen['name']} ({chosen['id']})\n")


def run_server():
    """Start the FastAPI chat application server."""
    logger.info(f"Starting Web Chat Server at http://{config.WEB_HOST}:{config.WEB_PORT} ...")
    uvicorn.run(
        "src.web.app:app",
        host=config.WEB_HOST,
        port=config.WEB_PORT,
        reload=True,
    )


def main():
    parser = argparse.ArgumentParser(description="Daily AI News Telegram Bot & Deep-Dive Chat")
    parser.add_argument(
        "--action",
        choices=["ingest", "digest", "send", "daily_brief", "serve", "telegram_id", "setup", "register"],
        default="daily_brief",
        help="Action to perform",
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help="Target date in YYYY-MM-DD format (defaults to today)",
    )
    parser.add_argument(
        "--skip-if-sent",
        action="store_true",
        help="Skip daily_brief if today's digest was already delivered",
    )

    args = parser.parse_args()

    if args.action == "ingest":
        asyncio.run(run_ingestion())
    elif args.action == "digest":
        run_generate_digest(args.date)
    elif args.action == "send":
        run_send_telegram(args.date)
    elif args.action == "telegram_id":
        run_discover_telegram_id()
    elif args.action == "register":
        run_process_registrations()
    elif args.action == "setup":
        run_interactive_setup()
    elif args.action == "daily_brief":
        asyncio.run(run_daily_brief(skip_if_sent=args.skip_if_sent))
    elif args.action == "serve":
        run_server()


if __name__ == "__main__":
    main()
