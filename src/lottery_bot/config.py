"""Configuration loader for Telegram LotteryBot."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    bot_token: str
    admin_user_id: int
    database_path: Path = Path("data/lottery.db")
    pending_lock_minutes: int = 30
    currency_symbol: str = "$"
    log_level: str = "INFO"
    proxy_url: str | None = None
    connect_timeout: float = 20.0

    @classmethod
    def from_env(cls) -> Settings:
        """Load and validate configuration from environment / `.env`."""
        project_env = Path(__file__).resolve().parents[2] / ".env"
        if project_env.is_file():
            load_dotenv(dotenv_path=project_env)
        else:
            load_dotenv()

        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not bot_token or bot_token == "your-telegram-bot-token-here":
            raise ValueError(
                "TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and add your BotFather token."
            )

        raw_admin_id = os.getenv("ADMIN_USER_ID", "").strip()
        if not raw_admin_id:
            raise ValueError(
                "ADMIN_USER_ID is not set. Set it to your numeric Telegram user ID."
            )
        try:
            admin_user_id = int(raw_admin_id)
        except ValueError as exc:
            raise ValueError("ADMIN_USER_ID must be a numeric Telegram user ID.") from exc

        db_path = Path(os.getenv("DATABASE_PATH", "data/lottery.db").strip() or "data/lottery.db")

        raw_lock = os.getenv("PENDING_LOCK_MINUTES", "30").strip() or "30"
        try:
            pending_lock_minutes = int(raw_lock)
        except ValueError as exc:
            raise ValueError("PENDING_LOCK_MINUTES must be an integer.") from exc
        if pending_lock_minutes < 0:
            raise ValueError("PENDING_LOCK_MINUTES must be >= 0.")

        currency_symbol = os.getenv("CURRENCY_SYMBOL", "$").strip() or "$"
        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"
        proxy_url = os.getenv("TELEGRAM_PROXY_URL", "").strip() or None

        raw_timeout = os.getenv("CONNECT_TIMEOUT", "20").strip() or "20"
        try:
            connect_timeout = float(raw_timeout)
        except ValueError as exc:
            raise ValueError("CONNECT_TIMEOUT must be a number (seconds).") from exc
        if connect_timeout <= 0:
            raise ValueError("CONNECT_TIMEOUT must be > 0.")

        return cls(
            bot_token=bot_token,
            admin_user_id=admin_user_id,
            database_path=db_path,
            pending_lock_minutes=pending_lock_minutes,
            currency_symbol=currency_symbol,
            log_level=log_level,
            proxy_url=proxy_url,
            connect_timeout=connect_timeout,
        )
