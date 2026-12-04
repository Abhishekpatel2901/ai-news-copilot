import hashlib
import html
import logging
import re
from typing import Dict, Any, Optional
import httpx
from src.core.config import config

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"


def markdown_to_telegram_html(text: str) -> str:
    """Safely convert *bold*, _italic_, and [label](url) links into Telegram HTML."""
    links = []

    def _stash_link(match: re.Match) -> str:
        label = html.escape(match.group(1))
        url = html.escape(match.group(2), quote=True)
        token = f"\x00LINK{len(links)}\x00"
        links.append(f'<a href="{url}">{label}</a>')
        return token

    # Extract markdown links first so underscores/asterisks inside URLs aren't altered
    with_placeholders = re.sub(
        r"\[([^\]\n]+)\]\((https?://[^\s\)\n]+)\)",
        _stash_link,
        text,
    )
    escaped = html.escape(with_placeholders)
    # Convert *bold* (non-greedy, single line)
    escaped = re.sub(r"\*([^*\n]+)\*", r"<b>\1</b>", escaped)
    # Convert _italic_ (only when surrounded by whitespace/line boundaries)
    escaped = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"<i>\1</i>", escaped)

    for idx, anchor in enumerate(links):
        escaped = escaped.replace(f"\x00LINK{idx}\x00", anchor)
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

    def get_webhook_secret(self) -> str:
        """Derive a deterministic secret token for Telegram webhook verification."""
        if not self.is_token_configured():
            return ""
        return hashlib.sha256(f"webhook:{self.bot_token}".encode("utf-8")).hexdigest()[:32]

    def get_sync_token(self) -> str:
        """Derive a deterministic auth token for syncing users between Render and GitHub Actions."""
        if not self.is_token_configured():
            return ""
        return hashlib.sha256(f"sync:{self.bot_token}".encode("utf-8")).hexdigest()

    def set_webhook(self, webhook_url: str) -> bool:
        """Register the Telegram bot webhook URL so /start replies instantaneously."""
        if not self.is_token_configured() or not webhook_url.startswith("https://"):
            return False
        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/setWebhook"
        payload = {
            "url": webhook_url,
            "secret_token": self.get_webhook_secret(),
            "allowed_updates": ["message", "edited_message"],
        }
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(url, json=payload)
                data = resp.json()
                if resp.status_code == 200 and data.get("ok"):
                    logger.info(f"Telegram webhook registered: {webhook_url}")
                    return True
                logger.warning(f"Telegram setWebhook failed: {data.get('description', resp.text)}")
                return False
        except Exception as e:
            logger.warning(f"Error setting Telegram webhook: {e}")
            return False

    def poll_new_starts(self) -> list:
        """Poll Telegram getUpdates for /start and /stop commands and acknowledge them."""
        if not self.is_token_configured():
            return []
        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/getUpdates"
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(url)
                data = resp.json()
                if not data.get("ok"):
                    if resp.status_code == 409:
                        logger.info("Telegram webhook is active; skipping getUpdates polling.")
                    return []
                results = []
                max_update_id = None
                for update in data.get("result", []):
                    max_update_id = update.get("update_id", max_update_id)
                    msg = update.get("message") or update.get("edited_message") or {}
                    text = (msg.get("text") or "").strip().lower()
                    chat = msg.get("chat", {})
                    chat_id = str(chat.get("id", "")).strip()
                    if not chat_id:
                        continue
                    cmd = text.split()[0].split("@")[0] if text else ""
                    if cmd in ("/start", "start", "/stop", "stop"):
                        results.append({
                            "chat_id": chat_id,
                            "username": chat.get("username", ""),
                            "first_name": chat.get("first_name", ""),
                            "action": "start" if "start" in cmd else "stop",
                        })
                # Acknowledge processed updates
                if max_update_id is not None:
                    client.get(f"{url}?offset={max_update_id + 1}")
                return results
        except Exception as e:
            logger.error(f"Error polling Telegram updates: {e}")
            return []

    @staticmethod
    def _build_chat_markup(chat_url: Optional[str]) -> Optional[Dict[str, Any]]:
        if (
            chat_url
            and chat_url.startswith("https://")
            and "localhost" not in chat_url
            and "127.0.0.1" not in chat_url
        ):
            return {
                "inline_keyboard": [
                    [{"text": "\U0001f4ac Open AI News Chat", "url": chat_url}]
                ]
            }
        return None

    def _send_text(
        self,
        chat_id: str,
        text: str,
        reply_markup: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Send an HTML message to a Telegram chat with optional inline keyboard."""
        if not self.is_token_configured():
            return False
        url = f"{TELEGRAM_API_BASE}/bot{self.bot_token}/sendMessage"
        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(url, json=payload)
                return resp.status_code == 200
        except Exception as e:
            logger.error(f"Error sending Telegram message to {chat_id}: {e}")
            return False

    def send_welcome_message(self, chat_id: str, chat_url: Optional[str] = None) -> bool:
        """Send instant welcome message with a link/button to the AI News Chat UI."""
        target_chat_url = (chat_url or f"{config.WEB_BASE_URL}/chat").strip()
        markup = self._build_chat_markup(target_chat_url)
        chat_line = (
            f"\n\U0001f4ac <b>Explore today's &amp; past AI news in the web chat:</b>\n"
            f"<a href=\"{html.escape(target_chat_url, quote=True)}\">{html.escape(target_chat_url)}</a>\n"
            if target_chat_url.startswith("http")
            else ""
        )
        text = (
            "\U0001f916 <b>Welcome to AI News Bot!</b>\n\n"
            "You're now registered to receive daily AI intelligence briefs!\n\n"
            "\u2705 You'll receive a curated news digest every morning."
            f"{chat_line}\n"
            "<b>Commands:</b>\n"
            "/latest \u2014 Get the latest AI news brief now\n"
            "/chat \u2014 Get the AI News Chat link\n"
            "/stop \u2014 Pause daily briefs\n"
            "/start \u2014 Resume daily briefs"
        )
        return self._send_text(chat_id, text, reply_markup=markup)

    def send_chat_link_message(self, chat_id: str, chat_url: Optional[str] = None) -> bool:
        """Send the deep-dive web chat link to a user."""
        target_chat_url = (chat_url or f"{config.WEB_BASE_URL}/chat").strip()
        markup = self._build_chat_markup(target_chat_url)
        text = (
            "\U0001f4ac <b>AI News Copilot — Deep-Dive Chat</b>\n\n"
            "Ask questions about today's briefing or search past AI news archives:\n"
            f"<a href=\"{html.escape(target_chat_url, quote=True)}\">{html.escape(target_chat_url)}</a>"
        )
        return self._send_text(chat_id, text, reply_markup=markup)

    def send_stop_confirmation(self, chat_id: str) -> bool:
        """Send unsubscribe confirmation."""
        text = (
            "\U0001f44b You've been unsubscribed from daily briefs.\n\n"
            "Send /start anytime to re-subscribe!"
        )
        return self._send_text(chat_id, text)


telegram_sender = TelegramSender()
