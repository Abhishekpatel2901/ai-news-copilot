import html
import logging
import re
from typing import Dict, Any, Optional
import httpx
from src.core.config import config

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"


def markdown_to_telegram_html(text: str) -> str:
    """Safely convert simple *bold* and _italic_ digest text into Telegram HTML."""
    escaped = html.escape(text)
    # Convert *bold* (non-greedy, single line)
    escaped = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", escaped)
    # Convert _italic_ (only when surrounded by whitespace/line boundaries so URLs/underscores don't break)
    escaped = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<i>\1</i>", escaped)
    return escaped


class TelegramSender:
    def __init__(self):
        self.bot_token = (config.TELEGRAM_BOT_TOKEN or "").strip()
        self.chat_id = (config.TELEGRAM_CHAT_ID or "").strip()

    def is_token_configured(self) -> bool:
        return bool(self.bot_token and not self.bot_token.startswith("your_"))

    def is_configured(self) -> bool:
        return bool(
            self.is_token_configured()
            and self.chat_id
            and not self.chat_id.startswith("your_")
        )

    def discover_chat_id(self) -> Optional[Dict[str, Any]]:
        """Fetch latest chat ID from Telegram /getUpdates after user sends /start to the bot."""
        if not self.is_token_configured():
            logger.error("TELEGRAM_BOT_TOKEN is not set in .env.")
            return None

        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/getUpdates"
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(url)
                data = resp.json()
                if not data.get("ok"):
                    logger.error(f"Telegram getUpdates error: {data.get('description')}")
                    return None

                results = data.get("result", [])
                if not results:
                    return None

                # Scan newest updates first
                for update in reversed(results):
                    msg = update.get("message") or update.get("edited_message")
                    if msg and msg.get("chat"):
                        chat = msg["chat"]
                        return {
                            "chat_id": str(chat["id"]),
                            "username": chat.get("username", ""),
                            "first_name": chat.get("first_name", ""),
                        }
                return None
        except Exception as e:
            logger.error(f"Error calling Telegram getUpdates: {e}")
            return None

    def send_digest(
        self,
        message_body: str,
        deep_dive_link: Optional[str] = None,
        chat_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Send formatted AI news brief to Telegram with optional clickable button."""
        target_chat = (chat_id or self.chat_id or "").strip()

        if not self.is_token_configured():
            msg = "TELEGRAM_BOT_TOKEN is not configured in .env. Message @BotFather on Telegram to create a bot."
            logger.warning(msg)
            return {"success": False, "error": msg, "message_id": None}

        if not target_chat or target_chat.startswith("your_"):
            msg = (
                "TELEGRAM_CHAT_ID is not configured in .env.\n"
                "1. Open your bot in Telegram and send /start\n"
                "2. Run: python main.py --action=telegram_id"
            )
            logger.warning(msg)
            return {"success": False, "error": msg, "message_id": None}

        # Telegram allows up to 4096 characters per message
        safe_text = message_body if len(message_body) <= 3900 else message_body[:3897] + "..."
        html_text = markdown_to_telegram_html(safe_text)

        payload: Dict[str, Any] = {
            "chat_id": target_chat,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        # Telegram inline URL buttons only allow public https:// URLs (not localhost)
        if (
            deep_dive_link
            and deep_dive_link.startswith("https://")
            and "localhost" not in deep_dive_link
            and "127.0.0.1" not in deep_dive_link
        ):
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [{"text": "💬 Deep-Dive & Ask Past News", "url": deep_dive_link}]
                ]
            }

        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage"
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.post(url, json=payload)
                data = resp.json()

                if resp.status_code == 200 and data.get("ok"):
                    msg_id = str(data["result"]["message_id"])
                    logger.info(f"Telegram message delivered! message_id: {msg_id}")
                    return {"success": True, "message_id": msg_id, "status": "sent"}

                err_msg = f"Telegram API error ({resp.status_code}): {data.get('description', resp.text)}"
                logger.error(err_msg)
                return {"success": False, "error": err_msg, "message_id": None}
        except Exception as e:
            logger.error(f"Failed to send Telegram message: {e}")
            return {"success": False, "error": str(e), "message_id": None}


telegram_sender = TelegramSender()
