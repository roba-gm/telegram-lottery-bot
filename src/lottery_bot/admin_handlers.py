"""Admin-only Telegram handlers for LotteryBot."""

from __future__ import annotations

import io
import json
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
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
    format_money,
    format_prize_tiers,
    format_request_for_admin,
)
from lottery_bot.keyboards import (
    build_admin_dashboard_keyboard,
    build_cleanup_confirm_keyboard,
    build_prize_selection_keyboard,
    build_reject_reason_keyboard,
    build_request_review_keyboard,
)
from lottery_bot.models import LotteryStatus
from lottery_bot.validators import (
    ValidationError,
    parse_prize_tiers,
    parse_ticket_ids,
    validate_address,
    validate_full_name,
    validate_phone,
    validate_positive_int,
    validate_positive_price,
)

logger = logging.getLogger(__name__)

# Create Lottery states
(
    CREATE_TITLE,
    CREATE_BANNER,
    CREATE_COUNT,
    CREATE_PRICE,
    CREATE_PAYMENT,
    CREATE_ANNOUNCEMENT,
    CREATE_PRIZES,
    CREATE_PUBLISH,
) = range(8)

# Manual Offline Booking states
MANUAL_TICKETS, MANUAL_NAME, MANUAL_PHONE, MANUAL_ADDRESS = range(10, 14)

# Reject Reason state
REJECT_REASON_INPUT = 20

# Broadcast states
BROADCAST_TARGET, BROADCAST_MESSAGE = range(30, 32)

# Draw Winner states
DRAW_SELECT_PRIZE, DRAW_ENTER_TICKET = range(40, 42)

PRESET_REJECT_REASONS = {
    "unclear": "Payment screenshot is unclear or unreadable.",
    "amount": "Payment amount does not match the selected tickets.",
    "account": "Sender account or payment destination could not be verified.",
}


def _deps(context: ContextTypes.DEFAULT_TYPE) -> tuple[LotteryDatabase, Settings]:
    return context.bot_data["db"], context.bot_data["settings"]


def _is_admin(update: Update, settings: Settings) -> bool:
    user = update.effective_user
    return user is not None and user.id == settings.admin_user_id


async def _deny_non_admin(update: Update) -> None:
    query = getattr(update, "callback_query", None)
    message = getattr(update, "message", None)
    user = getattr(update, "effective_user", None)
    id_hint = f" (Your Telegram ID: {user.id})" if user else ""
    if query:
        await query.answer(f"⛔ Unauthorized: Admin only.{id_hint}", show_alert=True)
    elif message:
        await message.reply_text(
            f"⛔ Unauthorized: This command is restricted to the admin.{id_hint}"
        )


async def _edit_query_text_or_caption(query, text: str, reply_markup=None) -> None:
    if query.message and getattr(query.message, "photo", None):
        await query.edit_message_caption(caption=text, reply_markup=reply_markup)
    else:
        await query.edit_message_text(text=text, reply_markup=reply_markup)


def _render_admin_dashboard(db: LotteryDatabase, settings: Settings):
    lottery = db.get_latest_lottery()
    pending = db.get_pending_requests(lottery.lottery_id if lottery else None)
    if not lottery:
        text = (
            "🛠️ LotteryBot Admin Panel\n\n"
            "No lotteries created yet. Tap 'Create New Lottery' to get started."
        )
        markup = build_admin_dashboard_keyboard(
            pending_count=len(pending),
            lottery_status=None,
        )
        return text, markup

    counts = db.get_ticket_counts(lottery.lottery_id)
    prizes = db.get_prize_tiers(lottery.lottery_id)
    price_str = format_money(lottery.ticket_price, settings.currency_symbol)
    text = (
        f"🛠️ LotteryBot Admin Panel\n\n"
        f"Active/Latest Lottery: #{lottery.lottery_id} — {lottery.title}\n"
        f"Status: {lottery.status.value} | Price: {price_str}\n"
        f"Tickets: {counts.sold} sold, {counts.pending} pending, "
        f"{counts.available} available (of {counts.total})\n"
        f"Pending Requests: {len(pending)}\n\n"
        f"🏆 Prizes:\n{format_prize_tiers(prizes)}"
    )
    markup = build_admin_dashboard_keyboard(
        pending_count=len(pending),
        lottery_status=lottery.status,
    )
    return text, markup


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /admin command."""
    if not update.message:
        return
    db, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return

    text, markup = _render_admin_dashboard(db, settings)
    await update.message.reply_text(text, reply_markup=markup)


async def admin_callback_router(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle non-conversation admin dashboard and approval callbacks."""
    query = update.callback_query
    if not query or not query.data:
        return

    db, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return

    data = query.data
    parts = data.split(":")

    if data == "admin:home":
        await query.answer()
        text, markup = _render_admin_dashboard(db, settings)
        await query.edit_message_text(text, reply_markup=markup)
        return

    if data == "admin:queue":
        await query.answer()
        lottery = db.get_latest_lottery()
        pending = db.get_pending_requests(lottery.lottery_id if lottery else None)
        if not pending:
            await query.message.reply_text("📋 No pending purchase requests.")
            return
        for req in pending:
            req_lottery = db.get_lottery(req.lottery_id)
            if not req_lottery:
                continue
            caption = format_request_for_admin(req, req_lottery, settings.currency_symbol)
            await context.bot.send_photo(
                chat_id=settings.admin_user_id,
                photo=req.screenshot_file_id,
                caption=caption,
                reply_markup=build_request_review_keyboard(req.request_id),
            )
        return

    if parts[1] == "approve":
        req_id = int(parts[2])
        try:
            req, lottery = db.approve_request(req_id)
        except StateError as exc:
            await query.answer(f"⚠️ {exc}", show_alert=True)
            return

        await query.answer("Request approved!")
        tickets_str = ", ".join(f"#{tid}" for tid in req.requested_ticket_ids)
        base_caption = format_request_for_admin(req, lottery, settings.currency_symbol)
        status_note = f"\n\n✅ APPROVED — Assigned: {tickets_str}"
        if lottery.status == LotteryStatus.SOLD_OUT:
            status_note += "\n🎉 ALL TICKETS SOLD OUT!"
        await _edit_query_text_or_caption(query, base_caption + status_note)

        # Notify buyer with official confirmation
        try:
            await context.bot.send_message(
                chat_id=req.telegram_user_id,
                text=(
                    f"🎉 Payment Approved — Official Ticket Confirmation\n\n"
                    f"Lottery: {lottery.title}\n"
                    f"Request ID: #{req.request_id}\n"
                    f"Assigned Ticket(s): {tickets_str}\n"
                    f"Buyer: {req.full_name}\n\n"
                    f"Good luck! Use /my anytime to view your tickets."
                ),
            )
        except Exception:
            logger.exception("Failed to send approval confirmation to user %s", req.telegram_user_id)
        return

    if data == "admin:open_lottery":
        lottery = db.get_latest_lottery()
        if not lottery:
            await query.answer("No lottery found.", show_alert=True)
            return
        try:
            db.set_lottery_status(lottery.lottery_id, LotteryStatus.OPEN)
        except StateError as exc:
            await query.answer(f"⚠️ {exc}", show_alert=True)
            return
        await query.answer("Lottery is now OPEN!")
        text, markup = _render_admin_dashboard(db, settings)
        await query.edit_message_text(text, reply_markup=markup)
        return

    if data == "admin:close_early":
        lottery = db.get_active_lottery()
        if not lottery:
            await query.answer("No OPEN lottery found.", show_alert=True)
            return
        try:
            db.set_lottery_status(lottery.lottery_id, LotteryStatus.SOLD_OUT)
        except StateError as exc:
            await query.answer(f"⚠️ {exc}", show_alert=True)
            return
        await query.answer("Sales closed early. Ready for draw.")
        text, markup = _render_admin_dashboard(db, settings)
        await query.edit_message_text(text, reply_markup=markup)
        return

    if data == "admin:cancel_lottery_prompt":
        await query.answer()
        await query.edit_message_text(
            "⚠️ Cancel the current lottery?\n"
            "Any pending ticket requests will be rejected and locked tickets released.",
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "🛑 Confirm Cancel Lottery",
                            callback_data="admin:cancel_lottery_confirm",
                        )
                    ],
                    [InlineKeyboardButton("⬅️ Back", callback_data="admin:home")],
                ]
            ),
        )
        return

    if data == "admin:cancel_lottery_confirm":
        lottery = db.get_latest_lottery()
        if not lottery:
            await query.answer("No lottery found.", show_alert=True)
            return
        try:
            db.set_lottery_status(lottery.lottery_id, LotteryStatus.CANCELLED)
        except StateError as exc:
            await query.answer(f"⚠️ {exc}", show_alert=True)
            return
        await query.answer("Lottery cancelled.")
        text, markup = _render_admin_dashboard(db, settings)
        await query.edit_message_text(text, reply_markup=markup)
        return

    if data == "admin:export_csv":
        lottery = db.get_latest_lottery()
        if not lottery:
            await query.answer("No lottery to export.", show_alert=True)
            return
        await query.answer("Generating CSV...")
        csv_text = db.export_lottery_csv(lottery.lottery_id)
        doc = io.BytesIO(csv_text.encode("utf-8"))
        doc.name = f"lottery_{lottery.lottery_id}_snapshot.csv"
        await context.bot.send_document(
            chat_id=settings.admin_user_id,
            document=doc,
            caption=f"📥 CSV Snapshot for Lottery #{lottery.lottery_id} ({lottery.title})",
        )
        return

    if data == "admin:cleanup":
        lottery = db.get_latest_lottery()
        if not lottery:
            await query.answer("No lottery found.", show_alert=True)
            return
        prizes = db.get_prize_tiers(lottery.lottery_id)
        assigned = [p for p in prizes if p.winning_ticket_id is not None]
        if not assigned:
            await query.answer(
                "Assign winning ticket(s) via 'Record Winners' before cleanup.",
                show_alert=True,
            )
            return

        await query.answer()
        await query.edit_message_text(
            f"🧹 Winner-Only Data Cleanup — {lottery.title}\n\n"
            f"Recorded Winners:\n{format_prize_tiers(prizes)}\n\n"
            f"⚠️ Confirm delete all non-winner personal records?\n"
            f"This permanently removes non-winner names, phones, addresses, and payment screenshots, "
            f"while preserving winner records and an audit summary.",
            reply_markup=build_cleanup_confirm_keyboard(),
        )
        return

    if data == "admin:cleanup_confirm":
        lottery = db.get_latest_lottery()
        if not lottery:
            await query.answer("No lottery found.", show_alert=True)
            return
        try:
            audit = db.purge_non_winner_data(lottery.lottery_id)
        except StateError as exc:
            await query.answer(f"⚠️ {exc}", show_alert=True)
            return

        winners = json.loads(audit.winner_summary_json)
        winner_lines = "\n".join(
            f"• {w['rank']}: #{w['ticket_id']} ({w.get('buyer_name') or 'N/A'})"
            for w in winners
        )
        await query.answer("Cleanup complete!")
        await query.edit_message_text(
            f"✅ Cleanup Complete & Lottery Archived\n\n"
            f"Total Sold: {audit.total_sold}\n"
            f"Retained Winners:\n{winner_lines}\n\n"
            f"Non-winner personal data has been permanently purged.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ Back to Admin", callback_data="admin:home")]]
            ),
        )


# ----------------------------------------------------------------------
# Reject Reason Flow (ConversationHandler)
# ----------------------------------------------------------------------


async def reject_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END

    db, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    req_id = int(query.data.split(":")[2])
    req = db.get_request(req_id)
    if not req or req.status.value != "PENDING":
        await query.answer("Request is no longer pending.", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    context.user_data["reject_req_id"] = req_id
    context.user_data["reject_message_ref"] = (query.message.chat_id, query.message.message_id)
    context.user_data["reject_message_has_photo"] = bool(
        query.message and getattr(query.message, "photo", None)
    )

    await query.message.reply_text(
        f"Select a rejection reason for Request #{req_id}, or type a custom reason (or /cancel):",
        reply_markup=build_reject_reason_keyboard(req_id),
    )
    return REJECT_REASON_INPUT


async def _finalize_reject(
    context: ContextTypes.DEFAULT_TYPE,
    req_id: int,
    reason: str,
) -> tuple[bool, str]:
    db, settings = _deps(context)
    try:
        req = db.reject_request(req_id, reason)
    except StateError as exc:
        return False, str(exc)

    lottery = db.get_lottery(req.lottery_id)
    tickets_str = ", ".join(f"#{tid}" for tid in req.requested_ticket_ids)

    # Update original review message if possible
    msg_ref = context.user_data.pop("reject_message_ref", None)
    has_photo = context.user_data.pop("reject_message_has_photo", False)
    if msg_ref and lottery:
        chat_id, msg_id = msg_ref
        caption = (
            format_request_for_admin(req, lottery, settings.currency_symbol)
            + f"\n\n❌ REJECTED: {req.reject_reason}"
        )
        try:
            if has_photo:
                await context.bot.edit_message_caption(
                    chat_id=chat_id, message_id=msg_id, caption=caption
                )
            else:
                await context.bot.edit_message_text(
                    chat_id=chat_id, message_id=msg_id, text=caption
                )
        except Exception:
            logger.exception("Could not update admin message for rejected request #%s", req_id)

    try:
        await context.bot.send_message(
            chat_id=req.telegram_user_id,
            text=(
                f"❌ Purchase Request #{req.request_id} Rejected\n\n"
                f"Ticket(s): {tickets_str}\n"
                f"Reason: {req.reject_reason}\n\n"
                f"Those ticket numbers have been unlocked back to the pool. "
                f"Use /tickets to retry your purchase."
            ),
        )
    except Exception:
        logger.exception("Failed to notify buyer %s of rejection", req.telegram_user_id)

    return True, f"❌ Request #{req.request_id} rejected and tickets ({tickets_str}) released."


async def reject_preset_chosen(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END

    _, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    if query.data == "admin:reject_cancel":
        context.user_data.pop("reject_req_id", None)
        context.user_data.pop("reject_message_ref", None)
        context.user_data.pop("reject_message_has_photo", None)
        await query.answer("Rejection cancelled.")
        await query.edit_message_text("Rejection cancelled.")
        return ConversationHandler.END

    parts = query.data.split(":")
    req_id = int(parts[2])
    code = parts[3]
    reason = PRESET_REJECT_REASONS.get(code, "Rejected by admin.")

    ok, msg = await _finalize_reject(context, req_id, reason)
    context.user_data.pop("reject_req_id", None)
    await query.answer("Rejected" if ok else msg, show_alert=not ok)
    await query.edit_message_text(msg)
    return ConversationHandler.END


async def reject_custom_text(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return REJECT_REASON_INPUT

    _, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    req_id = context.user_data.pop("reject_req_id", None)
    if not req_id:
        return ConversationHandler.END

    _, msg = await _finalize_reject(context, req_id, update.message.text.strip())
    await update.message.reply_text(msg)
    return ConversationHandler.END


# ----------------------------------------------------------------------
# Create Lottery Wizard (ConversationHandler)
# ----------------------------------------------------------------------


async def create_lottery_start(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END

    _, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    await query.answer()
    context.user_data["create_lottery"] = {}
    await query.edit_message_text(
        "➕ Create New Lottery — Step 1/7\n\nEnter the Lottery Title (or /cancel):"
    )
    return CREATE_TITLE


async def create_receive_title(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CREATE_TITLE
    title = update.message.text.strip()
    if len(title) < 3:
        await update.message.reply_text("⚠️ Title must be at least 3 characters. Try again:")
        return CREATE_TITLE

    context.user_data["create_lottery"]["title"] = title
    await update.message.reply_text(
        "Step 2/7 — Upload a promotional Banner Image (photo), or send /skip:"
    )
    return CREATE_BANNER


async def create_receive_banner_photo(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.photo:
        return CREATE_BANNER
    context.user_data["create_lottery"]["banner_file_id"] = update.message.photo[-1].file_id
    await update.message.reply_text(
        "Step 3/7 — Enter Total Ticket Count (e.g., 100):"
    )
    return CREATE_COUNT


async def create_skip_banner(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    context.user_data["create_lottery"]["banner_file_id"] = None
    if update.message:
        await update.message.reply_text(
            "Banner skipped.\nStep 3/7 — Enter Total Ticket Count (e.g., 100):"
        )
    return CREATE_COUNT


async def create_invalid_banner(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if update.message:
        await update.message.reply_text(
            "⚠️ Please upload a Photo/Image for the banner, or send /skip:"
        )
    return CREATE_BANNER


async def create_receive_count(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CREATE_COUNT
    try:
        total_tickets = validate_positive_int(
            update.message.text, field_name="Total ticket count", minimum=1, maximum=5000
        )
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Try again:")
        return CREATE_COUNT

    context.user_data["create_lottery"]["total_tickets"] = total_tickets
    await update.message.reply_text("Step 4/7 — Enter Single-Ticket Price (e.g., 10):")
    return CREATE_PRICE


async def create_receive_price(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CREATE_PRICE
    try:
        price = validate_positive_price(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Try again:")
        return CREATE_PRICE

    context.user_data["create_lottery"]["ticket_price"] = price
    await update.message.reply_text(
        "Step 5/7 — Enter Receiving Payment Account details (bank/wallet info shown to buyers):"
    )
    return CREATE_PAYMENT


async def create_receive_payment(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CREATE_PAYMENT
    payment = update.message.text.strip()
    if len(payment) < 4:
        await update.message.reply_text("⚠️ Payment details are too short. Try again:")
        return CREATE_PAYMENT

    context.user_data["create_lottery"]["payment_account"] = payment
    await update.message.reply_text(
        "Step 6/7 — Enter the Announcement / Draw Info message:"
    )
    return CREATE_ANNOUNCEMENT


async def create_receive_announcement(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CREATE_ANNOUNCEMENT
    announcement = update.message.text.strip()
    if len(announcement) < 3:
        await update.message.reply_text("⚠️ Announcement is too short. Try again:")
        return CREATE_ANNOUNCEMENT

    context.user_data["create_lottery"]["announcement"] = announcement
    await update.message.reply_text(
        "Step 7/7 — Enter Prize Tiers (one per line), e.g.:\n"
        "1st: $500 Cash\n"
        "2nd: $200 Cash\n"
        "3rd: $100 Gift Card"
    )
    return CREATE_PRIZES


async def create_receive_prizes(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return CREATE_PRIZES
    try:
        prizes = parse_prize_tiers(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Try again:")
        return CREATE_PRIZES

    draft = context.user_data["create_lottery"]
    draft["prize_tiers"] = prizes
    _, settings = _deps(context)
    price_str = format_money(draft["ticket_price"], settings.currency_symbol)
    prize_preview = "\n".join(f"• {r}: {d}" for r, d in prizes)

    await update.message.reply_text(
        f"Review Lottery Setup:\n\n"
        f"Title: {draft['title']}\n"
        f"Tickets: {draft['total_tickets']} @ {price_str}\n"
        f"Payment: {draft['payment_account']}\n"
        f"Announcement: {draft['announcement']}\n"
        f"Prizes:\n{prize_preview}\n\n"
        f"Publish immediately or save as Draft?",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🚀 Open Immediately", callback_data="admin:save_open"),
                    InlineKeyboardButton("📝 Save as Draft", callback_data="admin:save_draft"),
                ]
            ]
        ),
    )
    return CREATE_PUBLISH


async def create_finalize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END

    db, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    open_immediately = query.data == "admin:save_open"
    draft = context.user_data.pop("create_lottery", None)
    if not draft:
        await query.answer("Draft expired.", show_alert=True)
        return ConversationHandler.END

    try:
        lottery = db.create_lottery(
            title=draft["title"],
            banner_file_id=draft["banner_file_id"],
            total_tickets=draft["total_tickets"],
            ticket_price=draft["ticket_price"],
            payment_account=draft["payment_account"],
            announcement=draft["announcement"],
            prize_tiers=draft["prize_tiers"],
            open_immediately=open_immediately,
        )
    except StateError as exc:
        await query.answer(f"⚠️ {exc}", show_alert=True)
        # Fallback to saving as draft so setup work is not lost
        lottery = db.create_lottery(
            title=draft["title"],
            banner_file_id=draft["banner_file_id"],
            total_tickets=draft["total_tickets"],
            ticket_price=draft["ticket_price"],
            payment_account=draft["payment_account"],
            announcement=draft["announcement"],
            prize_tiers=draft["prize_tiers"],
            open_immediately=False,
        )
        await query.edit_message_text(
            f"⚠️ {exc}\nSaved Lottery #{lottery.lottery_id} ({lottery.title}) as DRAFT instead."
        )
        return ConversationHandler.END

    await query.answer("Lottery saved!")
    text, markup = _render_admin_dashboard(db, settings)
    await query.edit_message_text(
        f"✅ Created Lottery #{lottery.lottery_id} ({lottery.status.value})!\n\n{text}",
        reply_markup=markup,
    )
    return ConversationHandler.END


# ----------------------------------------------------------------------
# Manual Offline Booking (ConversationHandler)
# ----------------------------------------------------------------------


async def manual_book_start(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END

    db, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    lottery = db.get_active_lottery()
    if not lottery:
        await query.answer("No OPEN lottery available for booking.", show_alert=True)
        return ConversationHandler.END

    await query.answer()
    context.user_data["manual_book"] = {"lottery_id": lottery.lottery_id}
    await query.edit_message_text(
        f"🎫 Manual Offline Booking — {lottery.title}\n\n"
        f"Enter ticket number(s) to assign (1..{lottery.total_tickets}), e.g., `5` or `5, 12, 18` (or /cancel):"
    )
    return MANUAL_TICKETS


async def manual_receive_tickets(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return MANUAL_TICKETS
    db, _ = _deps(context)
    lottery_id = context.user_data["manual_book"]["lottery_id"]
    lottery = db.get_lottery(lottery_id)
    if not lottery:
        return ConversationHandler.END

    try:
        ticket_ids = parse_ticket_ids(update.message.text, max_ticket_id=lottery.total_tickets)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Try again:")
        return MANUAL_TICKETS

    tickets = {t.ticket_id: t for t in db.get_tickets(lottery_id)}
    unavailable = [tid for tid in ticket_ids if tickets[tid].status.value != "AVAILABLE"]
    if unavailable:
        await update.message.reply_text(
            "⚠️ These ticket(s) are not AVAILABLE: "
            + ", ".join(f"#{t}" for t in unavailable)
            + "\nPlease enter available ticket numbers:"
        )
        return MANUAL_TICKETS

    context.user_data["manual_book"]["ticket_ids"] = ticket_ids
    await update.message.reply_text("Enter Offline Buyer's Full Name:")
    return MANUAL_NAME


async def manual_receive_name(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return MANUAL_NAME
    try:
        name = validate_full_name(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Re-enter Full Name:")
        return MANUAL_NAME

    context.user_data["manual_book"]["buyer_name"] = name
    await update.message.reply_text("Enter Offline Buyer's Phone Number:")
    return MANUAL_PHONE


async def manual_receive_phone(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return MANUAL_PHONE
    try:
        phone = validate_phone(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Re-enter Phone Number:")
        return MANUAL_PHONE

    context.user_data["manual_book"]["phone"] = phone
    await update.message.reply_text("Enter Offline Buyer's Residential Address:")
    return MANUAL_ADDRESS


async def manual_receive_address(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return MANUAL_ADDRESS
    try:
        address = validate_address(update.message.text)
    except ValidationError as exc:
        await update.message.reply_text(f"⚠️ {exc} Re-enter Address:")
        return MANUAL_ADDRESS

    db, _ = _deps(context)
    data = context.user_data.pop("manual_book")
    try:
        booked, lottery = db.manual_book_tickets(
            lottery_id=data["lottery_id"],
            ticket_ids=data["ticket_ids"],
            buyer_name=data["buyer_name"],
            phone=data["phone"],
            address=address,
        )
    except StateError as exc:
        await update.message.reply_text(f"❌ Booking failed: {exc}")
        return ConversationHandler.END

    ids_str = ", ".join(f"#{t.ticket_id}" for t in booked)
    sold_out_note = "\n🎉 All tickets are now SOLD OUT!" if lottery.status == LotteryStatus.SOLD_OUT else ""
    await update.message.reply_text(
        f"✅ Offline Booking Confirmed\n"
        f"Tickets: {ids_str}\n"
        f"Buyer: {data['buyer_name']} ({data['phone']})\n"
        f"Source: ADMIN{sold_out_note}"
    )
    return ConversationHandler.END


# ----------------------------------------------------------------------
# Broadcast Announcements (ConversationHandler)
# ----------------------------------------------------------------------


async def broadcast_start(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    _, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    await query.answer()
    await query.edit_message_text(
        "📢 Broadcast Announcement\n\nChoose the target audience (or /cancel):",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("All Registered Users", callback_data="admin:bc:all"),
                    InlineKeyboardButton("Ticket Holders Only", callback_data="admin:bc:holders"),
                ]
            ]
        ),
    )
    return BROADCAST_TARGET


async def broadcast_target_chosen(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END

    target = query.data.split(":")[2]
    context.user_data["broadcast_target"] = target
    await query.answer()
    label = "All Registered Users" if target == "all" else "Confirmed Ticket Holders"
    await query.edit_message_text(
        f"Target: {label}\n\nSend the announcement message text now (or /cancel):"
    )
    return BROADCAST_MESSAGE


async def broadcast_send_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return BROADCAST_MESSAGE

    db, settings = _deps(context)
    target = context.user_data.pop("broadcast_target", "all")
    text = update.message.text.strip()

    if target == "holders":
        lottery = db.get_latest_lottery()
        recipients = db.get_ticket_holder_user_ids(lottery.lottery_id) if lottery else []
    else:
        recipients = db.get_all_user_ids()

    recipients = [uid for uid in recipients if uid != settings.admin_user_id]
    sent = 0
    failed = 0
    for uid in recipients:
        try:
            await context.bot.send_message(chat_id=uid, text=f"📢 Announcement\n\n{text}")
            sent += 1
        except Exception:
            failed += 1

    await update.message.reply_text(
        f"✅ Broadcast complete: {sent} delivered, {failed} failed."
    )
    return ConversationHandler.END


# ----------------------------------------------------------------------
# Manual Draw Winner Assignment (ConversationHandler)
# ----------------------------------------------------------------------


async def draw_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    if not query:
        return ConversationHandler.END
    db, settings = _deps(context)
    if not _is_admin(update, settings):
        await _deny_non_admin(update)
        return ConversationHandler.END

    lottery = db.get_latest_lottery()
    if not lottery or lottery.status not in {LotteryStatus.OPEN, LotteryStatus.SOLD_OUT}:
        await query.answer(
            "An OPEN or SOLD_OUT lottery is required to record winners.", show_alert=True
        )
        return ConversationHandler.END

    prizes = db.get_prize_tiers(lottery.lottery_id)
    context.user_data["draw_lottery_id"] = lottery.lottery_id
    await query.answer()
    await query.edit_message_text(
        f"🏆 Record Manual Draw Winners — {lottery.title}\n\n"
        f"Select a prize tier to assign its winning ticket number (or /cancel):",
        reply_markup=build_prize_selection_keyboard(prizes),
    )
    return DRAW_SELECT_PRIZE


async def draw_pick_prize(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    query = update.callback_query
    if not query or not query.data:
        return ConversationHandler.END

    if query.data == "admin:home":
        db, settings = _deps(context)
        context.user_data.pop("draw_lottery_id", None)
        context.user_data.pop("draw_prize_id", None)
        await query.answer()
        text, markup = _render_admin_dashboard(db, settings)
        await query.edit_message_text(text, reply_markup=markup)
        return ConversationHandler.END

    prize_id = int(query.data.split(":")[2])
    context.user_data["draw_prize_id"] = prize_id
    await query.answer()
    await query.edit_message_text(
        "Enter the winning SOLD ticket number for this prize tier (or /cancel):"
    )
    return DRAW_ENTER_TICKET


async def draw_enter_ticket(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    if not update.message or not update.message.text:
        return DRAW_ENTER_TICKET

    db, _ = _deps(context)
    lottery_id = context.user_data.get("draw_lottery_id")
    prize_id = context.user_data.get("draw_prize_id")
    lottery = db.get_lottery(lottery_id) if lottery_id else None
    if not lottery or not prize_id:
        return ConversationHandler.END

    try:
        ticket_id = validate_positive_int(
            update.message.text,
            field_name="Winning ticket number",
            minimum=1,
            maximum=lottery.total_tickets,
        )
        prize, ticket = db.assign_prize_winner(lottery_id, prize_id, ticket_id)
    except (ValidationError, StateError) as exc:
        await update.message.reply_text(f"⚠️ {exc}\nEnter a valid SOLD ticket number (or /cancel):")
        return DRAW_ENTER_TICKET

    prizes = db.get_prize_tiers(lottery_id)
    await update.message.reply_text(
        f"✅ Assigned {prize.rank} ({prize.description}) -> Ticket #{ticket.ticket_id} "
        f"({ticket.buyer_name or 'Unknown'}, {ticket.phone or 'N/A'}).\n\n"
        f"Pick another prize tier or return to Admin:",
        reply_markup=build_prize_selection_keyboard(prizes),
    )
    return DRAW_SELECT_PRIZE


async def cancel_admin_flow(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> int:
    for key in (
        "create_lottery",
        "manual_book",
        "reject_req_id",
        "reject_message_ref",
        "reject_message_has_photo",
        "broadcast_target",
        "draw_lottery_id",
        "draw_prize_id",
    ):
        context.user_data.pop(key, None)

    if update.message:
        await update.message.reply_text("Admin action cancelled. Use /admin to reopen the panel.")
    return ConversationHandler.END


def build_admin_conversation_handlers() -> list[ConversationHandler]:
    """Construct all admin multi-step ConversationHandlers."""
    create_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(create_lottery_start, pattern=r"^admin:create_lottery$")
        ],
        states={
            CREATE_TITLE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, create_receive_title)
            ],
            CREATE_BANNER: [
                MessageHandler(filters.PHOTO, create_receive_banner_photo),
                CommandHandler("skip", create_skip_banner),
                MessageHandler(~filters.COMMAND, create_invalid_banner),
            ],
            CREATE_COUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, create_receive_count)
            ],
            CREATE_PRICE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, create_receive_price)
            ],
            CREATE_PAYMENT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, create_receive_payment)
            ],
            CREATE_ANNOUNCEMENT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, create_receive_announcement)
            ],
            CREATE_PRIZES: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, create_receive_prizes)
            ],
            CREATE_PUBLISH: [
                CallbackQueryHandler(create_finalize, pattern=r"^admin:save_(open|draft)$")
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_flow)],
        allow_reentry=True,
    )

    manual_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(manual_book_start, pattern=r"^admin:manual_book$")
        ],
        states={
            MANUAL_TICKETS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, manual_receive_tickets)
            ],
            MANUAL_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, manual_receive_name)
            ],
            MANUAL_PHONE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, manual_receive_phone)
            ],
            MANUAL_ADDRESS: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, manual_receive_address)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_flow)],
        allow_reentry=True,
    )

    reject_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(reject_start, pattern=r"^admin:reject:\d+$")
        ],
        states={
            REJECT_REASON_INPUT: [
                CallbackQueryHandler(
                    reject_preset_chosen,
                    pattern=r"^(admin:reject_reason:\d+:(unclear|amount|account)|admin:reject_cancel)$",
                ),
                MessageHandler(filters.TEXT & ~filters.COMMAND, reject_custom_text),
            ]
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_flow)],
        allow_reentry=True,
    )

    broadcast_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(broadcast_start, pattern=r"^admin:broadcast$")
        ],
        states={
            BROADCAST_TARGET: [
                CallbackQueryHandler(
                    broadcast_target_chosen, pattern=r"^admin:bc:(all|holders)$"
                )
            ],
            BROADCAST_MESSAGE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, broadcast_send_message)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_flow)],
        allow_reentry=True,
    )

    draw_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(draw_start, pattern=r"^admin:draw$")],
        states={
            DRAW_SELECT_PRIZE: [
                CallbackQueryHandler(
                    draw_pick_prize, pattern=r"^(admin:pick_prize:\d+|admin:home)$"
                )
            ],
            DRAW_ENTER_TICKET: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, draw_enter_ticket)
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel_admin_flow)],
        allow_reentry=True,
    )

    return [create_conv, manual_conv, reject_conv, broadcast_conv, draw_conv]
