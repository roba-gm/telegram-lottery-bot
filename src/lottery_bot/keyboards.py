"""Inline keyboard builders for buyer and admin interfaces."""

from __future__ import annotations

import math

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from lottery_bot.formatting import format_money
from lottery_bot.models import LotteryStatus, PrizeTier, Ticket, TicketStatus

PAGE_SIZE = 25
GRID_COLS = 5


def build_buyer_home_keyboard(*, has_open_lottery: bool) -> InlineKeyboardMarkup:
    """Top-level buyer inline menu."""
    rows: list[list[InlineKeyboardButton]] = []
    if has_open_lottery:
        rows.append(
            [InlineKeyboardButton("🎟️ Browse & Buy Tickets", callback_data="buyer:browse:0")]
        )
    rows.append(
        [
            InlineKeyboardButton("🧾 My Tickets & Requests", callback_data="buyer:my"),
            InlineKeyboardButton("🔄 Refresh", callback_data="buyer:home"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def build_ticket_grid_keyboard(
    *,
    tickets: list[Ticket],
    selected_ids: set[int],
    page: int,
    ticket_price: float,
    currency: str,
) -> tuple[InlineKeyboardMarkup, int, int]:
    """Build a paginated 5x5 ticket selection grid.

    Returns `(markup, clamped_page, total_pages)`.
    """
    total = len(tickets)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    clamped_page = max(0, min(page, total_pages - 1))

    start = clamped_page * PAGE_SIZE
    page_tickets = tickets[start : start + PAGE_SIZE]

    rows: list[list[InlineKeyboardButton]] = []
    current_row: list[InlineKeyboardButton] = []

    for ticket in page_tickets:
        tid = ticket.ticket_id
        if ticket.status == TicketStatus.SOLD:
            label = f"❌{tid}"
            cb = f"buyer:taken:{tid}:{clamped_page}"
        elif ticket.status == TicketStatus.PENDING_REVIEW:
            label = f"⏳{tid}"
            cb = f"buyer:pending:{tid}:{clamped_page}"
        elif tid in selected_ids:
            label = f"✅{tid}"
            cb = f"buyer:toggle:{tid}:{clamped_page}"
        else:
            label = f"{tid}"
            cb = f"buyer:toggle:{tid}:{clamped_page}"

        current_row.append(InlineKeyboardButton(label, callback_data=cb))
        if len(current_row) == GRID_COLS:
            rows.append(current_row)
            current_row = []

    if current_row:
        rows.append(current_row)

    # Pagination row
    nav_row: list[InlineKeyboardButton] = []
    if clamped_page > 0:
        nav_row.append(
            InlineKeyboardButton("⬅️ Prev", callback_data=f"buyer:browse:{clamped_page - 1}")
        )
    nav_row.append(
        InlineKeyboardButton(
            f"Page {clamped_page + 1}/{total_pages}",
            callback_data=f"buyer:browse:{clamped_page}",
        )
    )
    if clamped_page < total_pages - 1:
        nav_row.append(
            InlineKeyboardButton("Next ➡️", callback_data=f"buyer:browse:{clamped_page + 1}")
        )
    rows.append(nav_row)

    # Checkout / clear actions
    if selected_ids:
        total_due = format_money(len(selected_ids) * ticket_price, currency)
        rows.append(
            [
                InlineKeyboardButton(
                    f"💳 Checkout ({len(selected_ids)} = {total_due})",
                    callback_data="buyer:checkout",
                ),
                InlineKeyboardButton(
                    "🗑️ Clear", callback_data=f"buyer:clear:{clamped_page}"
                ),
            ]
        )

    rows.append([InlineKeyboardButton("🏠 Back to Overview", callback_data="buyer:home")])
    return InlineKeyboardMarkup(rows), clamped_page, total_pages


def build_admin_dashboard_keyboard(
    *,
    pending_count: int,
    lottery_status: LotteryStatus | None,
) -> InlineKeyboardMarkup:
    """Build the admin control panel keyboard."""
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton("➕ Create New Lottery", callback_data="admin:create_lottery")],
        [
            InlineKeyboardButton(
                f"📋 Pending Queue ({pending_count})", callback_data="admin:queue"
            ),
            InlineKeyboardButton(
                "🎫 Offline Booking", callback_data="admin:manual_book"
            ),
        ],
        [
            InlineKeyboardButton("📢 Broadcast", callback_data="admin:broadcast"),
            InlineKeyboardButton("🏆 Record Winners", callback_data="admin:draw"),
        ],
        [
            InlineKeyboardButton("🧹 Winner Cleanup", callback_data="admin:cleanup"),
            InlineKeyboardButton("📥 Export CSV", callback_data="admin:export_csv"),
        ],
    ]

    lifecycle_row: list[InlineKeyboardButton] = []
    if lottery_status == LotteryStatus.DRAFT:
        lifecycle_row.append(
            InlineKeyboardButton("🚀 Open Draft Lottery", callback_data="admin:open_lottery")
        )
    elif lottery_status == LotteryStatus.OPEN:
        lifecycle_row.append(
            InlineKeyboardButton("🔒 Close Sales Early", callback_data="admin:close_early")
        )
    if lottery_status in {LotteryStatus.DRAFT, LotteryStatus.OPEN, LotteryStatus.SOLD_OUT}:
        lifecycle_row.append(
            InlineKeyboardButton("🛑 Cancel Lottery", callback_data="admin:cancel_lottery_prompt")
        )
    if lifecycle_row:
        rows.append(lifecycle_row)

    rows.append([InlineKeyboardButton("🔄 Refresh Dashboard", callback_data="admin:home")])
    return InlineKeyboardMarkup(rows)


def build_request_review_keyboard(request_id: int) -> InlineKeyboardMarkup:
    """Build Approve / Reject inline buttons for a pending request."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"admin:approve:{request_id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"admin:reject:{request_id}"),
            ]
        ]
    )


def build_reject_reason_keyboard(request_id: int) -> InlineKeyboardMarkup:
    """Build quick rejection reason buttons plus custom reason hint."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Unclear screenshot",
                    callback_data=f"admin:reject_reason:{request_id}:unclear",
                ),
                InlineKeyboardButton(
                    "Insufficient payment",
                    callback_data=f"admin:reject_reason:{request_id}:amount",
                ),
            ],
            [
                InlineKeyboardButton(
                    "Invalid / wrong account",
                    callback_data=f"admin:reject_reason:{request_id}:account",
                ),
                InlineKeyboardButton(
                    "Cancel Reject",
                    callback_data="admin:reject_cancel",
                ),
            ],
        ]
    )


def build_prize_selection_keyboard(prizes: list[PrizeTier]) -> InlineKeyboardMarkup:
    """Build inline buttons for selecting which prize tier to assign a winning ticket to."""
    rows: list[list[InlineKeyboardButton]] = []
    for prize in prizes:
        mark = f"✅ #{prize.winning_ticket_id}" if prize.winning_ticket_id else "Pick Winner"
        rows.append(
            [
                InlineKeyboardButton(
                    f"{prize.rank}: {prize.description} [{mark}]",
                    callback_data=f"admin:pick_prize:{prize.prize_id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("⬅️ Back to Admin", callback_data="admin:home")])
    return InlineKeyboardMarkup(rows)


def build_cleanup_confirm_keyboard() -> InlineKeyboardMarkup:
    """Two-step confirmation keyboard for irreversible non-winner PII purge."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("📥 Export CSV Snapshot First", callback_data="admin:export_csv")],
            [
                InlineKeyboardButton(
                    "⚠️ Confirm Delete Non-Winner Records",
                    callback_data="admin:cleanup_confirm",
                )
            ],
            [InlineKeyboardButton("⬅️ Cancel / Back", callback_data="admin:home")],
        ]
    )
