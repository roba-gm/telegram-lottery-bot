"""Application assembly, periodic lock-expiry job, and bot runner."""

from __future__ import annotations

import logging

from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from lottery_bot.admin_handlers import (
    admin_callback_router,
    admin_command,
    build_admin_conversation_handlers,
)
from lottery_bot.buyer_handlers import (
    build_checkout_conversation_handler,
    buyer_callback_router,
    cancel_buyer_flow,
    help_command,
    my_tickets_command,
    start_command,
    tickets_command,
)
from lottery_bot.config import Settings
from lottery_bot.db import LotteryDatabase

logger = logging.getLogger(__name__)

BOT_COMMANDS = [
    BotCommand("start", "View active lottery & open main menu"),
    BotCommand("tickets", "Browse available ticket numbers"),
    BotCommand("my", "View your confirmed tickets & requests"),
    BotCommand("help", "Show help message"),
    BotCommand("admin", "Open admin panel (owner only)"),
    BotCommand("cancel", "Cancel the active form or wizard"),
]


async def _register_commands(application: Application) -> None:
    await application.bot.set_my_commands(BOT_COMMANDS)


async def _expire_locks_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Release expired PENDING_REVIEW ticket locks and notify affected buyers."""
    db: LotteryDatabase = context.bot_data["db"]
    expired = db.expire_stale_locks()
    for req in expired:
        tickets_str = ", ".join(f"#{tid}" for tid in req.requested_ticket_ids)
        try:
            await context.bot.send_message(
                chat_id=req.telegram_user_id,
                text=(
                    f"⏰ Pending Request #{req.request_id} Expired\n\n"
                    f"Ticket(s) {tickets_str} were unlocked back to the pool because the "
                    f"pending review window elapsed. Use /tickets to reserve again."
                ),
            )
        except Exception:
            logger.exception("Failed to notify user %s of lock expiry", req.telegram_user_id)


async def _error_handler(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    logger.exception("Unhandled error while processing update %s", update, exc_info=context.error)


def create_application(
    settings: Settings,
    db: LotteryDatabase | None = None,
) -> Application:
    """Create and configure the LotteryBot Application instance."""
    database = db or LotteryDatabase(
        db_path=settings.database_path,
        pending_lock_minutes=settings.pending_lock_minutes,
    )

    builder = (
        Application.builder()
        .token(settings.bot_token)
        .connect_timeout(settings.connect_timeout)
        .get_updates_connect_timeout(settings.connect_timeout)
        .read_timeout(30.0)
        .get_updates_read_timeout(30.0)
        .post_init(_register_commands)
    )
    if settings.proxy_url:
        builder = builder.proxy(settings.proxy_url).get_updates_proxy(settings.proxy_url)

    application = builder.build()
    application.bot_data["settings"] = settings
    application.bot_data["db"] = database

    # ConversationHandlers first so their entry points and states take precedence
    application.add_handler(build_checkout_conversation_handler())
    for conv in build_admin_conversation_handlers():
        application.add_handler(conv)

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("tickets", tickets_command))
    application.add_handler(CommandHandler("my", my_tickets_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("cancel", cancel_buyer_flow))

    application.add_handler(CallbackQueryHandler(buyer_callback_router, pattern=r"^buyer:"))
    application.add_handler(CallbackQueryHandler(admin_callback_router, pattern=r"^admin:"))
    application.add_error_handler(_error_handler)

    if application.job_queue is not None and settings.pending_lock_minutes > 0:
        application.job_queue.run_repeating(_expire_locks_job, interval=60, first=60)

    return application


def main() -> None:
    """Load configuration and run the Telegram bot."""
    settings = Settings.from_env()
    logging.basicConfig(
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        level=getattr(logging, settings.log_level, logging.INFO),
    )

    logger.info("Starting Telegram LotteryBot (admin=%s)...", settings.admin_user_id)
    application = create_application(settings)
    application.run_polling(allowed_updates=Update.ALL_TYPES)
