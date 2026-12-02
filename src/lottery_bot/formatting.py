"""Shared message formatting helpers for buyer and admin views."""

from __future__ import annotations

from lottery_bot.models import Lottery, PrizeTier, TicketCounts, TicketRequest


def format_money(amount: float, currency: str) -> str:
    """Format currency amounts cleanly without trailing .00 for whole numbers."""
    if float(amount).is_integer():
        return f"{currency}{int(amount)}"
    return f"{currency}{amount:.2f}"


def format_prize_tiers(prizes: list[PrizeTier]) -> str:
    """Format prize tiers into a readable bullet list."""
    if not prizes:
        return "No prize tiers configured."
    lines: list[str] = []
    for prize in prizes:
        winner_note = f" (Winner: #{prize.winning_ticket_id})" if prize.winning_ticket_id else ""
        lines.append(f"• {prize.rank}: {prize.description}{winner_note}")
    return "\n".join(lines)


def format_lottery_overview(
    lottery: Lottery,
    prizes: list[PrizeTier],
    counts: TicketCounts,
    currency: str,
) -> str:
    """Build the buyer-facing lottery overview text."""
    price_str = format_money(lottery.ticket_price, currency)
    return (
        f"🎟️ {lottery.title}\n"
        f"Status: {lottery.status.value}\n\n"
        f"📢 {lottery.announcement}\n\n"
        f"🏆 Prizes:\n{format_prize_tiers(prizes)}\n\n"
        f"💵 Ticket Price: {price_str} each\n"
        f"📊 Availability: {counts.available} available / {counts.total} total "
        f"({counts.pending} pending, {counts.sold} sold)\n\n"
        f"💳 Payment Account:\n{lottery.payment_account}"
    )


def format_request_for_admin(
    req: TicketRequest,
    lottery: Lottery,
    currency: str,
) -> str:
    """Build the admin review caption/message for a purchase request."""
    tickets_str = ", ".join(f"#{tid}" for tid in req.requested_ticket_ids)
    username_str = f"@{req.telegram_username}" if req.telegram_username else "N/A"
    total_str = format_money(req.expected_amount, currency)
    return (
        f"🧾 Purchase Request #{req.request_id}\n"
        f"Lottery: {lottery.title} (#{lottery.lottery_id})\n"
        f"Tickets ({len(req.requested_ticket_ids)}): {tickets_str}\n"
        f"Expected Total: {total_str}\n\n"
        f"👤 Buyer: {req.full_name}\n"
        f"📱 Phone: {req.phone}\n"
        f"🏠 Address: {req.address}\n"
        f"🏦 Sender Account: {req.account_number}\n"
        f"🆔 Telegram: {req.telegram_user_id} ({username_str})"
    )
