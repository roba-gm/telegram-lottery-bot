"""Domain models and lifecycle state enums for LotteryBot."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class LotteryStatus(str, Enum):
    """Overall lottery lifecycle phases."""

    DRAFT = "DRAFT"
    OPEN = "OPEN"
    SOLD_OUT = "SOLD_OUT"
    CANCELLED = "CANCELLED"
    ARCHIVED = "ARCHIVED"


class TicketStatus(str, Enum):
    """Strict ticket state transitions: AVAILABLE -> PENDING_REVIEW -> SOLD."""

    AVAILABLE = "AVAILABLE"
    PENDING_REVIEW = "PENDING_REVIEW"
    SOLD = "SOLD"


class RequestStatus(str, Enum):
    """Buyer payment review request states."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class BookingSource(str, Enum):
    """Origin of a confirmed ticket assignment."""

    BOT = "BOT"
    ADMIN = "ADMIN"


@dataclass(frozen=True)
class Lottery:
    lottery_id: int
    title: str
    banner_file_id: str | None
    total_tickets: int
    ticket_price: float
    payment_account: str
    announcement: str
    status: LotteryStatus
    created_at: str


@dataclass(frozen=True)
class PrizeTier:
    prize_id: int
    lottery_id: int
    rank: str
    description: str
    winning_ticket_id: int | None


@dataclass(frozen=True)
class Ticket:
    ticket_id: int
    lottery_id: int
    status: TicketStatus
    buyer_name: str | None
    phone: str | None
    address: str | None
    telegram_user_id: int | None
    booking_source: BookingSource | None
    request_id: int | None
    locked_until: str | None


@dataclass(frozen=True)
class TicketRequest:
    request_id: int
    lottery_id: int
    telegram_user_id: int
    telegram_username: str | None
    requested_ticket_ids: list[int]
    full_name: str
    address: str
    phone: str
    account_number: str
    screenshot_file_id: str
    expected_amount: float
    status: RequestStatus
    reject_reason: str | None
    created_at: str


@dataclass(frozen=True)
class AuditSummary:
    lottery_id: int
    total_sold: int
    draw_date: str
    winner_summary_json: str
    purged_at: str


@dataclass(frozen=True)
class TicketCounts:
    total: int
    available: int
    pending: int
    sold: int
