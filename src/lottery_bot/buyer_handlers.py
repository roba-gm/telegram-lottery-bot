"""Buyer-facing Telegram handlers: onboarding, ticket grid, and checkout form."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

from lottery_bot.config import Settings
from lottery_bot.db import LotteryDatabase, StateError
from lottery_bot.formatting import (
    format_lottery_overview,
    format_money,
    format_prize_tiers,
    format_request_for_admin,
)
from lottery_bot.keyboards import (
    build_buyer_home_keyboard,
    build_request_review_keyboard,
    build_ticket_grid_keyboard,
)
from lottery_bot.models import LotteryStatus
from lottery_bot.validators import (
    ValidationError,
    validate_account_number,
    validate_address,
    validate_full_name,
    validate_phone,
)

logger = logging.getLogger(__name__)

(
    CHECKOUT_NAME,
    CHECKOUT_ADDRESS,
    CHECKOUT_PHONE,
    CHECKOUT_ACCOUNT,
    CHECKOUT_SCREENSHOT,
) = range(5)

BUYER_HELP_TEXT = (
    "🎟️ LotteryBot Commands:\n"
    "/start - View active lottery & open main menu\n"
    "/tickets - Browse available ticket numbers\n"
    "/my - View your confirmed tickets & pending requests\n"
    "/help - Show help\n"
    "/cancel - Cancel the current checkout form"
)


def _deps(context: ContextTypes.DEFAULT_TYPE) -> tuple[LotteryDatabase, Settings]:
    return context.bot_data["db"], context.bot_data["settings"]


def _selected_tickets(context: ContextTypes.DEFAULT_TYPE) -> set[int]:
    return context.user_data.setdefault("selected_tickets", set())


def _build_home_message(db: LotteryDatabase, settings: Settings) -> tuple[str, bool]:
    lottery = db.get_active_lottery()
    if lottery:
        prizes = db.get_prize_tiers(lottery.lottery_id)
        counts = db.get_ticket_counts(lottery.lottery_id)
        text = (
            "Welcome to LotteryBot! Browse available numbers below to reserve tickets.\n\n"
            + format_lottery_overview(lottery, prizes, counts, settings.currency_symbol)
        )
        return text, True

    latest = db.get_latest_lottery()
    if latest and latest.status in {LotteryStatus.SOLD_OUT, LotteryStatus.ARCHIVED}:
        prizes = db.get_prize_tiers(latest.lottery_id)
        return (
            f"Welcome to LotteryBot!\n\n"
            f"🎟️ {latest.title} is currently {latest.status.value}.\n\n"
            f"🏆 Prizes & Winners:\n{format_prize_tiers(prizes)}",
            False,
        )

    return (
        "Welcome to LotteryBot!\n\n"
        "There is no open lottery right now. Please check back soon or watch for announcements.",
        False,
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start: register user, show banner if any, and display active lottery."""
    if not update.message or not update.effective_user:
        return

    db, settings = _deps(context)
    user = update.effective_user
    db.register_user(user.id, user.username, user.first_name)

    lottery = db.get_active_lottery()
    if lottery and lottery.banner_file_id:
        await update.message.reply_photo(
            photo=lottery.banner_file_id,
            caption=f"🎟️ {lottery.title}",
        )

    text, has_open = _build_home_message(db, settings)
    await update.message.reply_text(
        text,
        reply_markup=build_buyer_home_keyboard(has_open_lottery=has_open),
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help."""
    if update.message:
        await update.message.reply_text(BUYER_HELP_TEXT)


async def tickets_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /tickets: open the available ticket grid directly."""
    if not update.message:
        return

    db, settings = _deps(context)
    lottery = db.get_active_lottery()
    if not lottery:
        await update.message.reply_text("No open lottery is available right now.")
        return

    text, markup = _render_ticket_grid(db, settings, _selected_tickets(context), page=0)
    await update.message.reply_text(text, reply_markup=markup)


async def my_tickets_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /my: display user's confirmed tickets and recent requests."""
    if not update.message or not update.effective_user:
        return

    db, settings = _deps(context)
    text = _build_my_tickets_text(db, settings, update.effective_user.id)
    await update.message.reply_text(text)


def _build_my_tickets_text(
    db: LotteryDatabase, settings: Settings, telegram_user_id: int
) -> str:
    lottery = db.get_active_lottery() or db.get_latest_lottery()
    if not lottery:
        return "No lotteries found yet."

    tickets = db.get_user_tickets(lottery.lottery_id, telegram_user_id)
    requests = db.get_user_requests(lottery.lottery_id, telegram_user_id)

    lines = [f"🧾 Your Status for: {lottery.title}\n"]
    if tickets:
        ids = ", ".join(f"#{t.ticket_id}" for t in tickets)
        lines.append(f"✅ Confirmed Tickets ({len(tickets)}): {ids}")
    else:
        lines.append("✅ Confirmed Tickets: None yet")

    if requests:
        lines.append("\n📋 Recent Requests:")
        for req in requests[:5]:
            ids = ", ".join(f"#{tid}" for tid in req.requested_ticket_ids)
            total = format_money(req.expected_amount, settings.currency_symbol)
            reason = f" ({req.reject_reason})" if req.reject_reason else ""
            lines.append(
                f"• Req #{req.request_id}: {ids} — {total} [{req.status.value}]{reason}"
            )

    return "\n".join(lines)


def _render_ticket_grid(
    db: LotteryDatabase,
    settings: Settings,
    selected: set[int],
    page: int,
):
    lottery = db.get_active_lottery()
    if not lottery:
        return "This lottery is no longer open.", build_buyer_home_keyboard(has_open_lottery=False)

    tickets = db.get_tickets(lottery.lottery_id)
    # Remove any selected IDs that are no longer AVAILABLE
    available_ids = {t.ticket_id for t in tickets if t.status.value == "AVAILABLE"}
    selected.intersection_update(available_ids)

    counts = db.get_ticket_counts(lottery.lottery_id)
    markup, clamped_page, total_pages = build_ticket_grid_keyboard(
        tickets=tickets,
        selected_ids=selected,
        page=page,
        ticket_price=lottery.ticket_price,
        currency=settings.currency_symbol,
    )

    price_str = format_money(lottery.ticket_price, settings.currency_symbol)
    if selected:
        sel_list = ", ".join(f"#{tid}" for tid in sorted(selected))
        total_due = format_money(len(selected) * lottery.ticket_price, settings.currency_symbol)
        sel_line = f"\n✅ Selected ({len(selected)}): {sel_list}\n💵 Total Due: {total_due}"
    else:
        sel_line = "\nTap ticket numbers below to select one or more."

    text = (
        f"🎟️ {lottery.title} — Select Tickets (Page {clamped_page + 1}/{total_pages})\n"
        f"Price: {price_str} each | Available: {counts.available}/{counts.total}\n"
        f"Legend: number = Available | ✅ = Selected | ⏳ = Pending | ❌ = Sold"
        f"{sel_line}"
    )
    return text, markup


async def buyer_callback_router(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle buyer inline navigation and ticket selection callbacks."""
    query = update.callback_query
    if not query or not query.data:
        return

    db, settings = _deps(context)
    data = query.data
    parts = data.split(":")

    if data == "buyer:home":
        await query.answer()
        text, has_open = _build_home_message(db, settings)
        await query.edit_message_text(
            text,
            reply_markup=build_buyer_home_keyboard(has_open_lottery=has_open),
        )
        return

    if data == "buyer:my":
        await query.answer()
        uid = update.effective_user.id if update.effective_user else 0
        text = _build_my_tickets_text(db, settings, uid)
        lottery = db.get_active_lottery()
        await query.edit_message_text(
            text,
            reply_markup=build_buyer_home_keyboard(has_open_lottery=lottery is not None),
        )
        return

    if parts[1] == "browse":
        await query.answer()
        page = int(parts[2])
        text, markup = _render_ticket_grid(db, settings, _selected_tickets(context), page)
        await query.edit_message_text(text, reply_markup=markup)
        return

    if parts[1] == "clear":
        await query.answer("Selection cleared.")
        page = int(parts[2])
        _selected_tickets(context).clear()
        text, markup = _render_ticket_grid(db, settings, _selected_tickets(context), page)
        await query.edit_message_text(text, reply_markup=markup)
        return

    if parts[1] == "taken":
        tid = int(parts[2])
        await query.answer(f"Ticket #{tid} is already sold.", show_alert=True)
        return

    if parts[1] == "pending":
        tid = int(parts[2])
        await query.answer(
            f"Ticket #{tid} is temporarily locked pending admin review.",
            show_alert=True,
        )
        return

    if parts[1] == "toggle":
        tid = int(parts[2])
        page = int(parts[3])
        selected = _selected_tickets(context)

        lottery = db.get_active_lottery()
        if not lottery:
            await query.answer("This lottery is closed.", show_alert=True)
            return

        tickets = {t.ticket_id: t for t in db.get_tickets(lottery.lottery_id)}
        ticket = tickets.get(tid)
        if not ticket or ticket.status.value != "AVAILABLE":
            selected.discard(tid)
            await query.answer(f"Ticket #{tid} is no longer available.", show_alert=True)
        elif tid in selected:
            selected.remove(tid)
            await query.answer(f"Removed #{tid}")
        else:
            selected.add(tid)
            await query.answer(f"Selected #{tid}")

        text, markup = _render_ticket_grid(db, settings, selected, page)
        await query.edit_message_text(text, reply_markup=markup)


# ----------------------------------------------------------------------
# Step-by-Step Checkout Form (ConversationHandler)
# ----------------------------------------------------------------------


async def checkout_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Start buyer checkout after validating selected tickets are still AVAILABLE."""
    query = update.callback_query
    if not query:
        return ConversationHandler.END

    db, settings = _deps(context)
    selected = sorted(_selected_tickets(context))
    if not selected:
        await query.answer("Please select at least one ticket first.", show_alert=True)
        return ConversationHandler.END

    lottery = db.get_active_lottery()
    if not lottery:
        await query.answer("Lottery is no longer open.", show_alert=True)
        return ConversationHandler.END

    tickets = {t.ticket_id: t for t in db.get_tickets(lottery.lottery_id)}
    unavailable = [
        tid for tid in selected if tid not in tickets or tickets[tid].status.value != "AVAILABLE"
    ]
    if unavailable:
        for tid in unavailable:
            _selected_tickets(context).discard(tid)
        await query.answer(
            "Some tickets were just claimed: " + ", ".join(f"#{t}" for t in unavailable),
            show_alert=True,
        )
        text, markup = _render_ticket_grid(db, settings, _selected_tickets(context), 0)
        await query.edit_message_text(text, reply_markup=markup)
        return ConversationHandler.END

    await query.answer()
    total_due = format_money(len(selected) * lottery.ticket_price, settings.currency_symbol)
    sel_str = ", ".join(f"#{tid}" for tid in selected)
    context.user_data["checkout"] = {
        "lottery_id": lottery.lottery_id,
        "ticket_ids": selected,
    }

    await query.edit_message_text(
        f"💳 Checkout Started\n"
        f"Tickets ({len(selected)}): {sel_str}\n"
        f"Total Payment Due: {total_due}\n"
        f"Payment Account:\n{lottery.payment_account}\n\n"
        f"Step 1/5 — Please enter your Full Name (or /cancel):"
    )
    return CHECKOUT_NAME


async def checkout_receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return CHECKOUT_NAME
    try:
        full_name = validate_full_name(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc}\nPlease re-enter your Full Name:")
        return CHECKOUT_NAME

    context.user_data["checkout"]["full_name"] = full_name
    await update.message.reply_text("Step 2/5 — Enter your Residential Address:")
    return CHECKOUT_ADDRESS


async def checkout_receive_address(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CHECKOUT_ADDRESS
    try:
        address = validate_address(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc}\nPlease re-enter your Residential Address:")
        return CHECKOUT_ADDRESS

    context.user_data["checkout"]["address"] = address
    await update.message.reply_text("Step 3/5 — Enter your Phone Number:")
    return CHECKOUT_PHONE


async def checkout_receive_phone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message or not update.message.text:
        return CHECKOUT_PHONE
    try:
        phone = validate_phone(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc}\nPlease re-enter your Phone Number:")
        return CHECKOUT_PHONE

    context.user_data["checkout"]["phone"] = phone
    await update.message.reply_text(
        "Step 4/5 — Enter your Sender Account Number (the account you paid from):"
    )
    return CHECKOUT_ACCOUNT


async def checkout_receive_account(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CHECKOUT_ACCOUNT
    try:
        account_number = validate_account_number(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(
            f"⚠️ {exc}\nPlease re-enter your Sender Account Number:"
        )
        return CHECKOUT_ACCOUNT

    context.user_data["checkout"]["account_number"] = account_number
    await update.message.reply_text(
        "Step 5/5 — Upload a photo of your Payment Screenshot (send as an Image/Photo):"
    )
    return CHECKOUT_SCREENSHOT


async def checkout_invalid_screenshot(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if update.message:
        await update.message.reply_text(
            "⚠️ Payment screenshot must be uploaded as a Photo/Image.\n"
            "Please upload the screenshot photo now (or send /cancel):"
        )
    return CHECKOUT_SCREENSHOT


async def checkout_receive_screenshot(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.photo or not update.effective_user:
        return CHECKOUT_SCREENSHOT

    db, settings = _deps(context)
    checkout = context.user_data.get("checkout", {})
    screenshot_file_id = update.message.photo[-1].file_id
    user = update.effective_user

    try:
        req = db.create_purchase_request(
            lottery_id=checkout["lottery_id"],
            telegram_user_id=user.id,
            telegram_username=user.username,
            ticket_ids=checkout["ticket_ids"],
            full_name=checkout["full_name"],
            address=checkout["address"],
            phone=checkout["phone"],
            account_number=checkout["account_number"],
            screenshot_file_id=screenshot_file_id,
        )
    except StateError as exc:
        context.user_data.pop("checkout", None)
        _selected_tickets(context).clear()
        await update.message.reply_text(
            f"❌ Could not lock tickets: {exc}\n"
            f"Use /tickets to select currently available numbers."
        )
        return ConversationHandler.END

    context.user_data.pop("checkout", None)
    _selected_tickets(context).clear()

    lottery = db.get_lottery(req.lottery_id)
    tickets_str = ", ".join(f"#{tid}" for tid in req.requested_ticket_ids)
    total_str = format_money(req.expected_amount, settings.currency_symbol)
    lock_note = (
        f" Tickets are held for {settings.pending_lock_minutes} minutes pending review."
        if settings.pending_lock_minutes > 0
        else ""
    )

    await update.message.reply_text(
        f"✅ Request #{req.request_id} Submitted!\n"
        f"Tickets: {tickets_str}\n"
        f"Expected Total: {total_str}\n"
        f"Status: PENDING_REVIEW.{lock_note}\n"
        f"You will receive confirmation here once the admin reviews your payment."
    )

    if lottery:
        caption = format_request_for_admin(req, lottery, settings.currency_symbol)
        try:
            await context.bot.send_photo(
                chat_id=settings.admin_user_id,
                photo=req.screenshot_file_id,
                caption=caption,
                reply_markup=build_request_review_keyboard(req.request_id),
            )
        except Exception:
            logger.exception("Failed to notify admin for request #%s", req.request_id)

    return ConversationHandler.END


async def cancel_buyer_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Cancel checkout cleanly."""
    context.user_data.pop("checkout", None)
    if update.message:
        await update.message.reply_text(
            "Checkout cancelled. Your selection was not submitted. Use /tickets to browse again."
        )
    return ConversationHandler.END


def build_checkout_conversation_handler() -> ConversationHandler:
    """Construct the buyer checkout ConversationHandler."""
    return ConversationHandler(
        entry_points=[CallbackQueryHandler(checkout_start, pattern=r"^buyer:checkout$")],
        states={
            CHECKOUT_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, checkout_receive_name)
            ],
            CHECKOUT_ADDRESS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, checkout_receive_address)
            ],
            CHECKOUT_PHONE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, checkout_receive_phone)
            ],
            CHECKOUT_ACCOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, checkout_receive_account)
            ],
            CHECKOUT_SCREENSHOT: [
                MessageHandler(filters.PHOTO, checkout_receive_screenshot),
                MessageHandler(~filters.COMMAND, checkout_invalid_screenshot),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_buyer_flow)],
    )
