"""Настройки из переменных окружения (.env подхватывается автоматически)."""
import os
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

TZ = ZoneInfo("Asia/Almaty")

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
DB_PATH: str = os.getenv("DB_PATH", "").strip() or "tasks.db"

_owner = os.getenv("OWNER_CHAT_ID", "").strip()
OWNER_CHAT_ID: int | None = int(_owner) if _owner.lstrip("-").isdigit() else None

CHECK_INTERVAL_SEC = 60

# AI-помощник: без ключа выключен
OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODELS: tuple[str, ...] = tuple(
    m.strip() for m in os.getenv("OPENROUTER_MODELS", "").split(",") if m.strip()
)


def validate() -> None:
    """Падает с понятным сообщением, если обязательные переменные не заданы."""
    missing = [
        name
        for name, value in (("BOT_TOKEN", BOT_TOKEN), ("OWNER_CHAT_ID", OWNER_CHAT_ID))
        if not value
    ]
    if missing:
        raise SystemExit("Не заданы переменные окружения: " + ", ".join(missing))
