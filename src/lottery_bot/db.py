"""SQLite persistence and atomic ticket state machine for LotteryBot."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from lottery_bot.models import (
    AuditSummary,
    BookingSource,
    Lottery,
    LotteryStatus,
    PrizeTier,
    RequestStatus,
    Ticket,
    TicketCounts,
    TicketRequest,
    TicketStatus,
)


class StateError(Exception):
    """Raised when a ticket or lottery transition violates the state machine."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime) -> str:
    return dt.isoformat()


class LotteryDatabase:
    """Thread-safe / transaction-safe SQLite repository for LotteryBot."""

    def __init__(self, db_path: Path | str, pending_lock_minutes: int = 30) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.pending_lock_minutes = pending_lock_minutes
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE;")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT;")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()

    @contextmanager
    def _readonly(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bot_users (
                    telegram_user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT,
                    joined_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS lotteries (
                    lottery_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    banner_file_id TEXT,
                    total_tickets INTEGER NOT NULL,
                    ticket_price REAL NOT NULL,
                    payment_account TEXT NOT NULL,
                    announcement TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS prize_tiers (
                    prize_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lottery_id INTEGER NOT NULL REFERENCES lotteries(lottery_id) ON DELETE CASCADE,
                    rank TEXT NOT NULL,
                    description TEXT NOT NULL,
                    winning_ticket_id INTEGER
                );

                CREATE TABLE IF NOT EXISTS ticket_requests (
                    request_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    lottery_id INTEGER NOT NULL REFERENCES lotteries(lottery_id) ON DELETE CASCADE,
                    telegram_user_id INTEGER NOT NULL,
                    telegram_username TEXT,
                    requested_ticket_ids TEXT NOT NULL,
                    full_name TEXT NOT NULL,
                    address TEXT NOT NULL,
                    phone TEXT NOT NULL,
                    account_number TEXT NOT NULL,
                    screenshot_file_id TEXT NOT NULL,
                    expected_amount REAL NOT NULL,
                    status TEXT NOT NULL,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tickets (
                    lottery_id INTEGER NOT NULL REFERENCES lotteries(lottery_id) ON DELETE CASCADE,
                    ticket_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    buyer_name TEXT,
                    phone TEXT,
                    address TEXT,
                    telegram_user_id INTEGER,
                    booking_source TEXT,
                    request_id INTEGER REFERENCES ticket_requests(request_id) ON DELETE SET NULL,
                    locked_until TEXT,
                    PRIMARY KEY (lottery_id, ticket_id)
                );

                CREATE TABLE IF NOT EXISTS audit_summaries (
                    lottery_id INTEGER PRIMARY KEY REFERENCES lotteries(lottery_id) ON DELETE CASCADE,
                    total_sold INTEGER NOT NULL,
                    draw_date TEXT NOT NULL,
                    winner_summary_json TEXT NOT NULL,
                    purged_at TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    @staticmethod
    def _row_to_lottery(row: sqlite3.Row) -> Lottery:
        return Lottery(
            lottery_id=row["lottery_id"],
            title=row["title"],
            banner_file_id=row["banner_file_id"],
            total_tickets=row["total_tickets"],
            ticket_price=row["ticket_price"],
            payment_account=row["payment_account"],
            announcement=row["announcement"],
            status=LotteryStatus(row["status"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_prize(row: sqlite3.Row) -> PrizeTier:
        return PrizeTier(
            prize_id=row["prize_id"],
            lottery_id=row["lottery_id"],
            rank=row["rank"],
            description=row["description"],
            winning_ticket_id=row["winning_ticket_id"],
        )

    @staticmethod
    def _row_to_ticket(row: sqlite3.Row) -> Ticket:
        return Ticket(
            ticket_id=row["ticket_id"],
            lottery_id=row["lottery_id"],
            status=TicketStatus(row["status"]),
            buyer_name=row["buyer_name"],
            phone=row["phone"],
            address=row["address"],
            telegram_user_id=row["telegram_user_id"],
            booking_source=BookingSource(row["booking_source"]) if row["booking_source"] else None,
            request_id=row["request_id"],
            locked_until=row["locked_until"],
        )

    @staticmethod
    def _row_to_request(row: sqlite3.Row) -> TicketRequest:
        return TicketRequest(
            request_id=row["request_id"],
            lottery_id=row["lottery_id"],
            telegram_user_id=row["telegram_user_id"],
            telegram_username=row["telegram_username"],
            requested_ticket_ids=json.loads(row["requested_ticket_ids"]),
            full_name=row["full_name"],
            address=row["address"],
            phone=row["phone"],
            account_number=row["account_number"],
            screenshot_file_id=row["screenshot_file_id"],
            expected_amount=row["expected_amount"],
            status=RequestStatus(row["status"]),
            reject_reason=row["reject_reason"],
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------

    def register_user(
        self, telegram_user_id: int, username: str | None, first_name: str | None
    ) -> None:
        now = _to_iso(_utc_now())
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT INTO bot_users (telegram_user_id, username, first_name, joined_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name
                """,
                (telegram_user_id, username, first_name, now),
            )

    def get_all_user_ids(self) -> list[int]:
        with self._readonly() as conn:
            rows = conn.execute("SELECT telegram_user_id FROM bot_users").fetchall()
            return [row["telegram_user_id"] for row in rows]

    def get_ticket_holder_user_ids(self, lottery_id: int) -> list[int]:
        with self._readonly() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT telegram_user_id
                FROM tickets
                WHERE lottery_id = ?
                  AND status = ?
                  AND telegram_user_id IS NOT NULL
                """,
                (lottery_id, TicketStatus.SOLD.value),
            ).fetchall()
            return [row["telegram_user_id"] for row in rows]

    # ------------------------------------------------------------------
    # Lock Expiration
    # ------------------------------------------------------------------

    def _expire_stale_locks(
        self, conn: sqlite3.Connection, now: datetime | None = None
    ) -> list[TicketRequest]:
        """Release expired PENDING_REVIEW tickets back to AVAILABLE."""
        if self.pending_lock_minutes <= 0:
            return []

        now_iso = _to_iso(now or _utc_now())
        expired_req_rows = conn.execute(
            """
            SELECT DISTINCT tr.*
            FROM ticket_requests tr
            JOIN tickets t
              ON t.lottery_id = tr.lottery_id AND t.request_id = tr.request_id
            WHERE tr.status = ?
              AND t.status = ?
              AND t.locked_until IS NOT NULL
              AND t.locked_until <= ?
            """,
            (RequestStatus.PENDING.value, TicketStatus.PENDING_REVIEW.value, now_iso),
        ).fetchall()

        if not expired_req_rows:
            return []

        expired_requests = [self._row_to_request(r) for r in expired_req_rows]
        req_ids = [r.request_id for r in expired_requests]
        placeholders = ",".join("?" for _ in req_ids)

        conn.execute(
            f"""
            UPDATE tickets
            SET status = ?, request_id = NULL, locked_until = NULL
            WHERE status = ? AND request_id IN ({placeholders})
            """,
            [TicketStatus.AVAILABLE.value, TicketStatus.PENDING_REVIEW.value, *req_ids],
        )
        conn.execute(
            f"""
            UPDATE ticket_requests
            SET status = ?, reject_reason = ?
            WHERE request_id IN ({placeholders})
            """,
            [
                RequestStatus.EXPIRED.value,
                "Pending review lock expired automatically.",
                *req_ids,
            ],
        )
        return expired_requests

    def expire_stale_locks(self, now: datetime | None = None) -> list[TicketRequest]:
        """Public wrapper to expire stale ticket locks atomically."""
        with self._transaction() as conn:
            return self._expire_stale_locks(conn, now=now)

    # ------------------------------------------------------------------
    # Lottery Management
    # ------------------------------------------------------------------

    def create_lottery(
        self,
        *,
        title: str,
        banner_file_id: str | None,
        total_tickets: int,
        ticket_price: float,
        payment_account: str,
        announcement: str,
        prize_tiers: list[tuple[str, str]],
        open_immediately: bool = False,
    ) -> Lottery:
        """Create a new lottery, its prize tiers, and tickets 1..N in AVAILABLE state."""
        status = LotteryStatus.OPEN if open_immediately else LotteryStatus.DRAFT
        now = _to_iso(_utc_now())

        with self._transaction() as conn:
            if open_immediately:
                existing_open = conn.execute(
                    "SELECT lottery_id FROM lotteries WHERE status = ?",
                    (LotteryStatus.OPEN.value,),
                ).fetchone()
                if existing_open:
                    raise StateError(
                        "Another lottery is already OPEN. Close or archive it before opening a new one."
                    )

            cur = conn.execute(
                """
                INSERT INTO lotteries (
                    title, banner_file_id, total_tickets, ticket_price,
                    payment_account, announcement, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title,
                    banner_file_id,
                    total_tickets,
                    ticket_price,
                    payment_account,
                    announcement,
                    status.value,
                    now,
                ),
            )
            lottery_id = int(cur.lastrowid)

            conn.executemany(
                """
                INSERT INTO prize_tiers (lottery_id, rank, description, winning_ticket_id)
                VALUES (?, ?, ?, NULL)
                """,
                [(lottery_id, rank, desc) for rank, desc in prize_tiers],
            )

            conn.executemany(
                """
                INSERT INTO tickets (lottery_id, ticket_id, status)
                VALUES (?, ?, ?)
                """,
                [
                    (lottery_id, num, TicketStatus.AVAILABLE.value)
                    for num in range(1, total_tickets + 1)
                ],
            )

            row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            return self._row_to_lottery(row)

    def get_lottery(self, lottery_id: int) -> Lottery | None:
        with self._readonly() as conn:
            row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            return self._row_to_lottery(row) if row else None

    def get_active_lottery(self) -> Lottery | None:
        """Return the currently OPEN lottery, if any."""
        with self._readonly() as conn:
            row = conn.execute(
                """
                SELECT * FROM lotteries
                WHERE status = ?
                ORDER BY lottery_id DESC
                LIMIT 1
                """,
                (LotteryStatus.OPEN.value,),
            ).fetchone()
            return self._row_to_lottery(row) if row else None

    def get_latest_lottery(self) -> Lottery | None:
        """Return the latest non-archived lottery, or most recent lottery overall."""
        with self._readonly() as conn:
            row = conn.execute(
                """
                SELECT * FROM lotteries
                ORDER BY
                    CASE status
                        WHEN 'OPEN' THEN 1
                        WHEN 'SOLD_OUT' THEN 2
                        WHEN 'DRAFT' THEN 3
                        WHEN 'CANCELLED' THEN 4
                        ELSE 5
                    END,
                    lottery_id DESC
                LIMIT 1
                """
            ).fetchone()
            return self._row_to_lottery(row) if row else None

    def get_prize_tiers(self, lottery_id: int) -> list[PrizeTier]:
        with self._readonly() as conn:
            rows = conn.execute(
                "SELECT * FROM prize_tiers WHERE lottery_id = ? ORDER BY prize_id ASC",
                (lottery_id,),
            ).fetchall()
            return [self._row_to_prize(r) for r in rows]

    def set_lottery_status(self, lottery_id: int, new_status: LotteryStatus) -> Lottery:
        """Transition lottery status with lifecycle guards."""
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            if not row:
                raise StateError("Lottery not found.")
            current = LotteryStatus(row["status"])

            allowed: dict[LotteryStatus, set[LotteryStatus]] = {
                LotteryStatus.DRAFT: {LotteryStatus.OPEN, LotteryStatus.CANCELLED},
                LotteryStatus.OPEN: {LotteryStatus.SOLD_OUT, LotteryStatus.CANCELLED},
                LotteryStatus.SOLD_OUT: {LotteryStatus.ARCHIVED, LotteryStatus.CANCELLED},
                LotteryStatus.CANCELLED: {LotteryStatus.ARCHIVED},
                LotteryStatus.ARCHIVED: set(),
            }
            if new_status not in allowed[current]:
                raise StateError(
                    f"Cannot transition lottery from {current.value} to {new_status.value}."
                )

            if new_status == LotteryStatus.OPEN:
                other_open = conn.execute(
                    "SELECT lottery_id FROM lotteries WHERE status = ? AND lottery_id != ?",
                    (LotteryStatus.OPEN.value, lottery_id),
                ).fetchone()
                if other_open:
                    raise StateError(
                        "Another lottery is already OPEN. Close it before opening this one."
                    )

            if new_status == LotteryStatus.CANCELLED:
                # Release any pending review locks so nothing stays stuck
                self._release_pending_for_lottery(
                    conn, lottery_id, reason="Lottery was cancelled by admin."
                )

            conn.execute(
                "UPDATE lotteries SET status = ? WHERE lottery_id = ?",
                (new_status.value, lottery_id),
            )
            updated = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            return self._row_to_lottery(updated)

    @staticmethod
    def _release_pending_for_lottery(
        conn: sqlite3.Connection, lottery_id: int, reason: str
    ) -> None:
        conn.execute(
            """
            UPDATE tickets
            SET status = ?, request_id = NULL, locked_until = NULL
            WHERE lottery_id = ? AND status = ?
            """,
            (
                TicketStatus.AVAILABLE.value,
                lottery_id,
                TicketStatus.PENDING_REVIEW.value,
            ),
        )
        conn.execute(
            """
            UPDATE ticket_requests
            SET status = ?, reject_reason = ?
            WHERE lottery_id = ? AND status = ?
            """,
            (
                RequestStatus.REJECTED.value,
                reason,
                lottery_id,
                RequestStatus.PENDING.value,
            ),
        )

    # ------------------------------------------------------------------
    # Ticket Queries & Counts
    # ------------------------------------------------------------------

    def get_tickets(self, lottery_id: int) -> list[Ticket]:
        with self._transaction() as conn:
            self._expire_stale_locks(conn)
            rows = conn.execute(
                "SELECT * FROM tickets WHERE lottery_id = ? ORDER BY ticket_id ASC",
                (lottery_id,),
            ).fetchall()
            return [self._row_to_ticket(r) for r in rows]

    def get_ticket_counts(self, lottery_id: int) -> TicketCounts:
        with self._transaction() as conn:
            self._expire_stale_locks(conn)
            rows = conn.execute(
                """
                SELECT status, COUNT(*) AS cnt
                FROM tickets
                WHERE lottery_id = ?
                GROUP BY status
                """,
                (lottery_id,),
            ).fetchall()
            counts = {r["status"]: r["cnt"] for r in rows}
            available = counts.get(TicketStatus.AVAILABLE.value, 0)
            pending = counts.get(TicketStatus.PENDING_REVIEW.value, 0)
            sold = counts.get(TicketStatus.SOLD.value, 0)
            return TicketCounts(
                total=available + pending + sold,
                available=available,
                pending=pending,
                sold=sold,
            )

    def get_user_tickets(self, lottery_id: int, telegram_user_id: int) -> list[Ticket]:
        with self._readonly() as conn:
            rows = conn.execute(
                """
                SELECT * FROM tickets
                WHERE lottery_id = ? AND telegram_user_id = ? AND status = ?
                ORDER BY ticket_id ASC
                """,
                (lottery_id, telegram_user_id, TicketStatus.SOLD.value),
            ).fetchall()
            return [self._row_to_ticket(r) for r in rows]

    def get_user_requests(
        self, lottery_id: int, telegram_user_id: int
    ) -> list[TicketRequest]:
        with self._transaction() as conn:
            self._expire_stale_locks(conn)
            rows = conn.execute(
                """
                SELECT * FROM ticket_requests
                WHERE lottery_id = ? AND telegram_user_id = ?
                ORDER BY request_id DESC
                """,
                (lottery_id, telegram_user_id),
            ).fetchall()
            return [self._row_to_request(r) for r in rows]

    # ------------------------------------------------------------------
    # Purchase Request / Approval / Rejection / Manual Booking
    # ------------------------------------------------------------------

    def create_purchase_request(
        self,
        *,
        lottery_id: int,
        telegram_user_id: int,
        telegram_username: str | None,
        ticket_ids: list[int],
        full_name: str,
        address: str,
        phone: str,
        account_number: str,
        screenshot_file_id: str,
        now: datetime | None = None,
    ) -> TicketRequest:
        """Atomically lock AVAILABLE tickets into PENDING_REVIEW and create a TicketRequest."""
        unique_ids = sorted(set(ticket_ids))
        if not unique_ids:
            raise StateError("At least one ticket must be selected.")

        current_time = now or _utc_now()
        now_iso = _to_iso(current_time)
        locked_until = (
            _to_iso(current_time + timedelta(minutes=self.pending_lock_minutes))
            if self.pending_lock_minutes > 0
            else None
        )

        with self._transaction() as conn:
            self._expire_stale_locks(conn, now=current_time)

            lottery_row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            if not lottery_row:
                raise StateError("Lottery not found.")
            if LotteryStatus(lottery_row["status"]) != LotteryStatus.OPEN:
                raise StateError("This lottery is not currently open for ticket purchases.")

            placeholders = ",".join("?" for _ in unique_ids)
            ticket_rows = conn.execute(
                f"""
                SELECT ticket_id, status FROM tickets
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                """,
                [lottery_id, *unique_ids],
            ).fetchall()

            found_map = {r["ticket_id"]: TicketStatus(r["status"]) for r in ticket_rows}
            missing = [tid for tid in unique_ids if tid not in found_map]
            if missing:
                raise StateError(f"Invalid ticket number(s): {', '.join(map(str, missing))}.")

            unavailable = [
                tid for tid in unique_ids if found_map[tid] != TicketStatus.AVAILABLE
            ]
            if unavailable:
                raise StateError(
                    "Ticket(s) already claimed or pending review: "
                    + ", ".join(f"#{tid}" for tid in unavailable)
                )

            expected_amount = round(float(lottery_row["ticket_price"]) * len(unique_ids), 2)
            cur = conn.execute(
                """
                INSERT INTO ticket_requests (
                    lottery_id, telegram_user_id, telegram_username,
                    requested_ticket_ids, full_name, address, phone,
                    account_number, screenshot_file_id, expected_amount,
                    status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    lottery_id,
                    telegram_user_id,
                    telegram_username,
                    json.dumps(unique_ids),
                    full_name,
                    address,
                    phone,
                    account_number,
                    screenshot_file_id,
                    expected_amount,
                    RequestStatus.PENDING.value,
                    now_iso,
                ),
            )
            request_id = int(cur.lastrowid)

            conn.execute(
                f"""
                UPDATE tickets
                SET status = ?, request_id = ?, locked_until = ?
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                """,
                [
                    TicketStatus.PENDING_REVIEW.value,
                    request_id,
                    locked_until,
                    lottery_id,
                    *unique_ids,
                ],
            )

            req_row = conn.execute(
                "SELECT * FROM ticket_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._row_to_request(req_row)

    def get_request(self, request_id: int) -> TicketRequest | None:
        with self._transaction() as conn:
            self._expire_stale_locks(conn)
            row = conn.execute(
                "SELECT * FROM ticket_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._row_to_request(row) if row else None

    def get_pending_requests(self, lottery_id: int | None = None) -> list[TicketRequest]:
        with self._transaction() as conn:
            self._expire_stale_locks(conn)
            if lottery_id is None:
                rows = conn.execute(
                    "SELECT * FROM ticket_requests WHERE status = ? ORDER BY request_id ASC",
                    (RequestStatus.PENDING.value,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM ticket_requests
                    WHERE lottery_id = ? AND status = ?
                    ORDER BY request_id ASC
                    """,
                    (lottery_id, RequestStatus.PENDING.value),
                ).fetchall()
            return [self._row_to_request(r) for r in rows]

    def approve_request(self, request_id: int) -> tuple[TicketRequest, Lottery]:
        """Approve a PENDING request and move its tickets strictly to SOLD."""
        with self._transaction() as conn:
            self._expire_stale_locks(conn)

            req_row = conn.execute(
                "SELECT * FROM ticket_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            if not req_row:
                raise StateError("Purchase request not found.")
            req = self._row_to_request(req_row)

            if req.status != RequestStatus.PENDING:
                raise StateError(
                    f"Request #{request_id} is already {req.status.value} and cannot be approved."
                )

            placeholders = ",".join("?" for _ in req.requested_ticket_ids)
            ticket_rows = conn.execute(
                f"""
                SELECT ticket_id, status, request_id FROM tickets
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                """,
                [req.lottery_id, *req.requested_ticket_ids],
            ).fetchall()

            for tr in ticket_rows:
                if (
                    TicketStatus(tr["status"]) != TicketStatus.PENDING_REVIEW
                    or tr["request_id"] != request_id
                ):
                    raise StateError(
                        f"Ticket #{tr['ticket_id']} is no longer locked for request #{request_id}."
                    )

            conn.execute(
                f"""
                UPDATE tickets
                SET status = ?,
                    buyer_name = ?,
                    phone = ?,
                    address = ?,
                    telegram_user_id = ?,
                    booking_source = ?,
                    locked_until = NULL
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                """,
                [
                    TicketStatus.SOLD.value,
                    req.full_name,
                    req.phone,
                    req.address,
                    req.telegram_user_id,
                    BookingSource.BOT.value,
                    req.lottery_id,
                    *req.requested_ticket_ids,
                ],
            )

            conn.execute(
                "UPDATE ticket_requests SET status = ? WHERE request_id = ?",
                (RequestStatus.APPROVED.value, request_id),
            )

            self._sync_sold_out_status(conn, req.lottery_id)

            updated_req = conn.execute(
                "SELECT * FROM ticket_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            updated_lot = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (req.lottery_id,)
            ).fetchone()
            return self._row_to_request(updated_req), self._row_to_lottery(updated_lot)

    def reject_request(self, request_id: int, reason: str) -> TicketRequest:
        """Reject a PENDING request and unlock its tickets back to AVAILABLE."""
        clean_reason = reason.strip() or "Rejected by admin."
        with self._transaction() as conn:
            self._expire_stale_locks(conn)

            req_row = conn.execute(
                "SELECT * FROM ticket_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            if not req_row:
                raise StateError("Purchase request not found.")
            req = self._row_to_request(req_row)

            if req.status != RequestStatus.PENDING:
                raise StateError(
                    f"Request #{request_id} is already {req.status.value} and cannot be rejected."
                )

            placeholders = ",".join("?" for _ in req.requested_ticket_ids)
            conn.execute(
                f"""
                UPDATE tickets
                SET status = ?, request_id = NULL, locked_until = NULL
                WHERE lottery_id = ?
                  AND ticket_id IN ({placeholders})
                  AND status = ?
                  AND request_id = ?
                """,
                [
                    TicketStatus.AVAILABLE.value,
                    req.lottery_id,
                    *req.requested_ticket_ids,
                    TicketStatus.PENDING_REVIEW.value,
                    request_id,
                ],
            )
            conn.execute(
                "UPDATE ticket_requests SET status = ?, reject_reason = ? WHERE request_id = ?",
                (RequestStatus.REJECTED.value, clean_reason, request_id),
            )

            updated_req = conn.execute(
                "SELECT * FROM ticket_requests WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._row_to_request(updated_req)

    def manual_book_tickets(
        self,
        *,
        lottery_id: int,
        ticket_ids: list[int],
        buyer_name: str,
        phone: str,
        address: str,
    ) -> tuple[list[Ticket], Lottery]:
        """Directly assign AVAILABLE tickets to an offline buyer (Admin only)."""
        unique_ids = sorted(set(ticket_ids))
        if not unique_ids:
            raise StateError("Please specify at least one ticket number.")

        with self._transaction() as conn:
            self._expire_stale_locks(conn)

            lottery_row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            if not lottery_row:
                raise StateError("Lottery not found.")
            if LotteryStatus(lottery_row["status"]) != LotteryStatus.OPEN:
                raise StateError("Lottery must be OPEN for manual offline booking.")

            placeholders = ",".join("?" for _ in unique_ids)
            ticket_rows = conn.execute(
                f"""
                SELECT ticket_id, status FROM tickets
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                """,
                [lottery_id, *unique_ids],
            ).fetchall()

            found = {r["ticket_id"]: TicketStatus(r["status"]) for r in ticket_rows}
            missing = [tid for tid in unique_ids if tid not in found]
            if missing:
                raise StateError(f"Invalid ticket number(s): {', '.join(map(str, missing))}.")

            unavailable = [tid for tid in unique_ids if found[tid] != TicketStatus.AVAILABLE]
            if unavailable:
                raise StateError(
                    "Ticket(s) cannot be booked because they are not AVAILABLE: "
                    + ", ".join(f"#{tid}" for tid in unavailable)
                )

            conn.execute(
                f"""
                UPDATE tickets
                SET status = ?,
                    buyer_name = ?,
                    phone = ?,
                    address = ?,
                    telegram_user_id = NULL,
                    booking_source = ?,
                    request_id = NULL,
                    locked_until = NULL
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                """,
                [
                    TicketStatus.SOLD.value,
                    buyer_name,
                    phone,
                    address,
                    BookingSource.ADMIN.value,
                    lottery_id,
                    *unique_ids,
                ],
            )

            self._sync_sold_out_status(conn, lottery_id)

            booked_rows = conn.execute(
                f"""
                SELECT * FROM tickets
                WHERE lottery_id = ? AND ticket_id IN ({placeholders})
                ORDER BY ticket_id ASC
                """,
                [lottery_id, *unique_ids],
            ).fetchall()
            updated_lot = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            return (
                [self._row_to_ticket(r) for r in booked_rows],
                self._row_to_lottery(updated_lot),
            )

    @staticmethod
    def _sync_sold_out_status(conn: sqlite3.Connection, lottery_id: int) -> None:
        remaining = conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM tickets
            WHERE lottery_id = ? AND status != ?
            """,
            (lottery_id, TicketStatus.SOLD.value),
        ).fetchone()["cnt"]
        if remaining == 0:
            conn.execute(
                "UPDATE lotteries SET status = ? WHERE lottery_id = ? AND status = ?",
                (LotteryStatus.SOLD_OUT.value, lottery_id, LotteryStatus.OPEN.value),
            )

    # ------------------------------------------------------------------
    # Manual Draw, CSV Export & Post-Draw Privacy Cleanup
    # ------------------------------------------------------------------

    def assign_prize_winner(
        self, lottery_id: int, prize_id: int, ticket_id: int
    ) -> tuple[PrizeTier, Ticket]:
        """Link a winning SOLD ticket to a PrizeTier after the manual draw."""
        with self._transaction() as conn:
            lottery_row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            if not lottery_row:
                raise StateError("Lottery not found.")

            status = LotteryStatus(lottery_row["status"])
            if status not in {LotteryStatus.OPEN, LotteryStatus.SOLD_OUT}:
                raise StateError(
                    f"Cannot assign winners while lottery is {status.value}."
                )

            prize_row = conn.execute(
                "SELECT * FROM prize_tiers WHERE prize_id = ? AND lottery_id = ?",
                (prize_id, lottery_id),
            ).fetchone()
            if not prize_row:
                raise StateError("Prize tier not found.")

            dup = conn.execute(
                """
                SELECT rank FROM prize_tiers
                WHERE lottery_id = ? AND winning_ticket_id = ? AND prize_id != ?
                """,
                (lottery_id, ticket_id, prize_id),
            ).fetchone()
            if dup:
                raise StateError(
                    f"Ticket #{ticket_id} is already assigned as the winner for {dup['rank']}."
                )

            ticket_row = conn.execute(
                "SELECT * FROM tickets WHERE lottery_id = ? AND ticket_id = ?",
                (lottery_id, ticket_id),
            ).fetchone()
            if not ticket_row:
                raise StateError(f"Ticket #{ticket_id} does not exist in this lottery.")
            if TicketStatus(ticket_row["status"]) != TicketStatus.SOLD:
                raise StateError(
                    f"Ticket #{ticket_id} is {ticket_row['status']}, not SOLD."
                )

            conn.execute(
                "UPDATE prize_tiers SET winning_ticket_id = ? WHERE prize_id = ?",
                (ticket_id, prize_id),
            )

            updated_prize = conn.execute(
                "SELECT * FROM prize_tiers WHERE prize_id = ?", (prize_id,)
            ).fetchone()
            return self._row_to_prize(updated_prize), self._row_to_ticket(ticket_row)

    def export_lottery_csv(self, lottery_id: int) -> str:
        """Generate a CSV snapshot of tickets and prize winners for the lottery."""
        with self._readonly() as conn:
            prizes = conn.execute(
                "SELECT * FROM prize_tiers WHERE lottery_id = ?", (lottery_id,)
            ).fetchall()
            winner_map = {
                p["winning_ticket_id"]: f"{p['rank']}: {p['description']}"
                for p in prizes
                if p["winning_ticket_id"] is not None
            }
            tickets = conn.execute(
                "SELECT * FROM tickets WHERE lottery_id = ? ORDER BY ticket_id ASC",
                (lottery_id,),
            ).fetchall()

        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "ticket_id",
                "status",
                "winner_prize",
                "buyer_name",
                "phone",
                "address",
                "telegram_user_id",
                "booking_source",
            ]
        )
        for t in tickets:
            writer.writerow(
                [
                    t["ticket_id"],
                    t["status"],
                    winner_map.get(t["ticket_id"], ""),
                    t["buyer_name"] or "",
                    t["phone"] or "",
                    t["address"] or "",
                    t["telegram_user_id"] or "",
                    t["booking_source"] or "",
                ]
            )
        return buf.getvalue()

    def purge_non_winner_data(self, lottery_id: int) -> AuditSummary:
        """Retain winner records & audit summary; permanently delete non-winner personal data."""
        now_iso = _to_iso(_utc_now())
        with self._transaction() as conn:
            lottery_row = conn.execute(
                "SELECT * FROM lotteries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            if not lottery_row:
                raise StateError("Lottery not found.")

            status = LotteryStatus(lottery_row["status"])
            if status == LotteryStatus.ARCHIVED:
                raise StateError("Lottery is already archived and purged.")

            prize_rows = conn.execute(
                "SELECT * FROM prize_tiers WHERE lottery_id = ? ORDER BY prize_id ASC",
                (lottery_id,),
            ).fetchall()
            winning_ids = [
                p["winning_ticket_id"]
                for p in prize_rows
                if p["winning_ticket_id"] is not None
            ]
            if not winning_ids:
                raise StateError(
                    "Assign at least one winning ticket before running winner-only data cleanup."
                )

            # Release any remaining pending requests before archiving
            self._release_pending_for_lottery(
                conn, lottery_id, reason="Lottery archived after draw."
            )

            total_sold = conn.execute(
                "SELECT COUNT(*) AS cnt FROM tickets WHERE lottery_id = ? AND status = ?",
                (lottery_id, TicketStatus.SOLD.value),
            ).fetchone()["cnt"]

            winners_summary: list[dict[str, object]] = []
            for p in prize_rows:
                wtid = p["winning_ticket_id"]
                if wtid is None:
                    continue
                t_row = conn.execute(
                    "SELECT * FROM tickets WHERE lottery_id = ? AND ticket_id = ?",
                    (lottery_id, wtid),
                ).fetchone()
                winners_summary.append(
                    {
                        "rank": p["rank"],
                        "description": p["description"],
                        "ticket_id": wtid,
                        "buyer_name": t_row["buyer_name"] if t_row else None,
                        "phone": t_row["phone"] if t_row else None,
                        "booking_source": t_row["booking_source"] if t_row else None,
                    }
                )

            winner_json = json.dumps(winners_summary)
            conn.execute(
                """
                INSERT INTO audit_summaries (
                    lottery_id, total_sold, draw_date, winner_summary_json, purged_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (lottery_id, total_sold, now_iso, winner_json, now_iso),
            )

            placeholders = ",".join("?" for _ in winning_ids)
            conn.execute(
                f"""
                UPDATE tickets
                SET buyer_name = NULL,
                    phone = NULL,
                    address = NULL,
                    telegram_user_id = NULL,
                    request_id = NULL,
                    locked_until = NULL
                WHERE lottery_id = ? AND ticket_id NOT IN ({placeholders})
                """,
                [lottery_id, *winning_ids],
            )

            # Permanently delete all buyer request records containing payment screenshots & PII
            conn.execute(
                "DELETE FROM ticket_requests WHERE lottery_id = ?",
                (lottery_id,),
            )

            conn.execute(
                "UPDATE lotteries SET status = ? WHERE lottery_id = ?",
                (LotteryStatus.ARCHIVED.value, lottery_id),
            )

            audit_row = conn.execute(
                "SELECT * FROM audit_summaries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            return AuditSummary(
                lottery_id=audit_row["lottery_id"],
                total_sold=audit_row["total_sold"],
                draw_date=audit_row["draw_date"],
                winner_summary_json=audit_row["winner_summary_json"],
                purged_at=audit_row["purged_at"],
            )

    def get_audit_summary(self, lottery_id: int) -> AuditSummary | None:
        with self._readonly() as conn:
            row = conn.execute(
                "SELECT * FROM audit_summaries WHERE lottery_id = ?", (lottery_id,)
            ).fetchone()
            if not row:
                return None
            return AuditSummary(
                lottery_id=row["lottery_id"],
                total_sold=row["total_sold"],
                draw_date=row["draw_date"],
                winner_summary_json=row["winner_summary_json"],
                purged_at=row["purged_at"],
            )
