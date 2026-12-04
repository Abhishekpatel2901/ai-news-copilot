import os
from pathlib import Path
from dotenv import load_dotenv

# Base directory of the project
BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Load .env if present
load_dotenv(BASE_DIR / ".env")


class Config:
    # LLM Settings (Choose: "gemini", "groq", or "openrouter")
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "gemini").lower()

    # Gemini
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash")

    # Groq
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")

    # OpenRouter
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")
    OPENROUTER_MODEL: str = os.getenv("OPENROUTER_MODEL", "google/gemma-4-31b-it:free")

    # Daily Chat Quota Limits per Provider (protects personal API keys)
    GEMINI_DAILY_LIMIT: int = int(os.getenv("GEMINI_DAILY_LIMIT", "200"))
    GROQ_DAILY_LIMIT: int = int(os.getenv("GROQ_DAILY_LIMIT", "200"))
    OPENROUTER_DAILY_LIMIT: int = int(os.getenv("OPENROUTER_DAILY_LIMIT", "150"))

    @classmethod
    def get_daily_limit(cls, provider: str) -> int:
        return {
            "gemini": cls.GEMINI_DAILY_LIMIT,
            "groq": cls.GROQ_DAILY_LIMIT,
            "openrouter": cls.OPENROUTER_DAILY_LIMIT,
        }.get((provider or "").lower().strip(), 200)

    # Telegram Bot Settings
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # Web App Settings (supports Render/Railway PORT and RENDER_EXTERNAL_URL env vars)
    WEB_BASE_URL: str = (
        os.getenv("WEB_BASE_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or "http://localhost:8000"
    ).rstrip("/")
    WEB_HOST: str = os.getenv("WEB_HOST", "0.0.0.0")
    WEB_PORT: int = int(os.getenv("PORT", os.getenv("WEB_PORT", "8000")))
    CRON_SECRET: str = os.getenv("CRON_SECRET", "")

    # Storage & Ingestion
    DATABASE_PATH: Path = BASE_DIR / os.getenv("DATABASE_PATH", "data/news_archive.db")
    CHROMA_PATH: Path = BASE_DIR / os.getenv("CHROMA_PATH", "data/chroma_db")
    USE_CHROMADB: bool = os.getenv("USE_CHROMADB", "true").lower() in ("true", "1", "yes")
    TOP_STORIES_COUNT: int = int(os.getenv("TOP_STORIES_COUNT", "4"))

    @classmethod
    def ensure_directories(cls):
        """Ensure necessary storage directories exist."""
        cls.DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
        cls.CHROMA_PATH.mkdir(parents=True, exist_ok=True)


config = Config()
config.ensure_directories()
