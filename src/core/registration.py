import logging
import uuid
from typing import Dict, Any
from src.core.config import config
from src.core.database import db
from src.delivery.telegram_sender import telegram_sender

logger = logging.getLogger(__name__)


def handle_telegram_command(
    chat_id: str,
    username: str,
    first_name: str,
    command: str,
    database=None,
) -> Dict[str, Any]:
    """Process a Telegram bot command (/start, /stop, /chat, /latest) immediately."""
    target_db = database or db
    clean_chat_id = str(chat_id or "").strip()
    clean_username = (username or "").strip().lstrip("@")
    display_name = (first_name or clean_username or "User").strip()
    cmd = (command or "").strip().lower().split()[0].split("@")[0] if command else ""
    chat_url = f"{config.WEB_BASE_URL}/chat"

    if not clean_chat_id:
        return {"action": "ignored", "reason": "missing_chat_id"}

    if cmd in ("/start", "start"):
        existing = target_db.get_user_by_chat_id(clean_chat_id)
        if existing and existing.get("is_active"):
            telegram_sender.send_welcome_message(clean_chat_id, chat_url=chat_url)
            return {"action": "already_active", "chat_id": clean_chat_id}

        if existing and not existing.get("is_active"):
            target_db.reactivate_user(clean_chat_id)
            telegram_sender.send_welcome_message(clean_chat_id, chat_url=chat_url)
            logger.info(f"Re-activated user {display_name} (@{clean_username})")
            return {"action": "reactivated", "chat_id": clean_chat_id}

        by_username = target_db.get_user_by_username(clean_username) if clean_username else None
        if by_username:
            target_db.update_user_chat_id(clean_username, clean_chat_id)
            telegram_sender.send_welcome_message(clean_chat_id, chat_url=chat_url)
            logger.info(f"Linked web signup user {by_username.get('name')} (@{clean_username}), chat_id={clean_chat_id}")
            return {"action": "linked", "chat_id": clean_chat_id}

        target_db.add_user(
            user_id=str(uuid.uuid4()),
            name=display_name,
            telegram_username=clean_username,
            telegram_chat_id=clean_chat_id,
        )
        telegram_sender.send_welcome_message(clean_chat_id, chat_url=chat_url)
        logger.info(f"Registered new user: {display_name} (@{clean_username}), chat_id={clean_chat_id}")
        return {"action": "registered", "chat_id": clean_chat_id}

    if cmd in ("/stop", "stop"):
        deactivated = target_db.deactivate_user(clean_chat_id)
        telegram_sender.send_stop_confirmation(clean_chat_id)
        if deactivated:
            logger.info(f"Deactivated user: {display_name} (@{clean_username})")
        return {"action": "deactivated" if deactivated else "not_found", "chat_id": clean_chat_id}

    if cmd in ("/chat", "chat"):
        telegram_sender.send_chat_link_message(clean_chat_id, chat_url=chat_url)
        return {"action": "sent_chat_link", "chat_id": clean_chat_id}

    if cmd in ("/latest", "latest"):
        latest = target_db.get_latest_digest()
        if latest:
            telegram_sender.send_digest(
                latest["digest_text"],
                deep_dive_link=latest.get("deep_dive_link") or chat_url,
                chat_id=clean_chat_id,
            )
            return {"action": "sent_latest", "chat_id": clean_chat_id}
        telegram_sender.send_chat_link_message(clean_chat_id, chat_url=chat_url)
        return {"action": "no_digest_yet", "chat_id": clean_chat_id}

    return {"action": "ignored", "command": cmd}
