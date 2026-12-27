"""Headless Telethon client initialization using StringSession."""

from telethon import TelegramClient
from telethon.sessions import StringSession

from src.config import settings
from src.utils.logging import get_logger

logger = get_logger(__name__)


def create_telegram_client() -> TelegramClient:
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        raise ValueError("TELEGRAM_API_ID and TELEGRAM_API_HASH must be configured.")

    if not settings.telegram_session_string:
        raise ValueError("TELEGRAM_SESSION_STRING must be configured for headless operation.")

    logger.info("Initializing headless Telethon StringSession client")
    raw_session = (
        settings.telegram_session_string.get_secret_value()
        if hasattr(settings.telegram_session_string, "get_secret_value")
        else str(settings.telegram_session_string)
    )
    raw_hash = (
        settings.telegram_api_hash.get_secret_value()
        if hasattr(settings.telegram_api_hash, "get_secret_value")
        else str(settings.telegram_api_hash)
    )
    session = StringSession(raw_session)
    client = TelegramClient(
        session,
        settings.telegram_api_id,
        raw_hash,
        auto_reconnect=True,
        connection_retries=5,
        retry_delay=5,
        request_retries=5,
        timeout=15,
    )
    return client
