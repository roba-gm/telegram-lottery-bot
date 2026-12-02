"""Tests for SQLite deterministic ticket state machine and privacy cleanup."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lottery_bot.db import LotteryDatabase, StateError  # noqa: E402
from lottery_bot.models import (  # noqa: E402
    BookingSource,
    LotteryStatus,
    RequestStatus,
    TicketStatus,
)


class LotteryDatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_lottery.db"
        self.db = LotteryDatabase(self.db_path, pending_lock_minutes=30)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _create_open_lottery(self, total_tickets: int = 5) -> int:
        lottery = self.db.create_lottery(
            title="Spring Draw",
            banner_file_id="banner_123",
            total_tickets=total_tickets,
            ticket_price=10.0,
            payment_account="Bank 00112233",
            announcement="Draw on Sunday!",
            prize_tiers=[("1st", "$100"), ("2nd", "$50")],
            open_immediately=True,
        )
        return lottery.lottery_id

    def test_double_booking_prevented_and_approve_flow(self) -> None:
        lid = self._create_open_lottery(5)
        req = self.db.create_purchase_request(
            lottery_id=lid,
            telegram_user_id=101,
            telegram_username="alice",
            ticket_ids=[1, 2],
            full_name="Alice Smith",
            address="10 Oak Rd",
            phone="+15551112222",
            account_number="ACC-101",
            screenshot_file_id="photo_1",
        )
        self.assertEqual(req.expected_amount, 20.0)
        self.assertEqual(req.status, RequestStatus.PENDING)

        # Second buyer cannot claim ticket #2 while PENDING_REVIEW
        with self.assertRaises(StateError):
            self.db.create_purchase_request(
                lottery_id=lid,
                telegram_user_id=102,
                telegram_username="bob",
                ticket_ids=[2, 3],
                full_name="Bob Jones",
                address="20 Pine Rd",
                phone="+15553334444",
                account_number="ACC-102",
                screenshot_file_id="photo_2",
            )

        # Admin manual booking also shares the exact same pool and cannot book #1
        with self.assertRaises(StateError):
            self.db.manual_book_tickets(
                lottery_id=lid,
                ticket_ids=[1],
                buyer_name="Offline User",
                phone="+15550001111",
                address="Offline St",
            )

        approved_req, lottery = self.db.approve_request(req.request_id)
        self.assertEqual(approved_req.status, RequestStatus.APPROVED)
        self.assertEqual(lottery.status, LotteryStatus.OPEN)

        tickets = {t.ticket_id: t for t in self.db.get_tickets(lid)}
        self.assertEqual(tickets[1].status, TicketStatus.SOLD)
        self.assertEqual(tickets[1].booking_source, BookingSource.BOT)
        self.assertEqual(tickets[2].status, TicketStatus.SOLD)

    def test_reject_releases_tickets_back_to_pool(self) -> None:
        lid = self._create_open_lottery(4)
        req = self.db.create_purchase_request(
            lottery_id=lid,
            telegram_user_id=101,
            telegram_username="alice",
            ticket_ids=[3, 4],
            full_name="Alice Smith",
            address="10 Oak Rd",
            phone="+15551112222",
            account_number="ACC-101",
            screenshot_file_id="photo_1",
        )

        rejected = self.db.reject_request(req.request_id, "Unclear screenshot")
        self.assertEqual(rejected.status, RequestStatus.REJECTED)
        self.assertEqual(rejected.reject_reason, "Unclear screenshot")

        counts = self.db.get_ticket_counts(lid)
        self.assertEqual(counts.available, 4)
        self.assertEqual(counts.pending, 0)

    def test_pending_lock_expiration_releases_tickets(self) -> None:
        lid = self._create_open_lottery(3)
        t0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        req = self.db.create_purchase_request(
            lottery_id=lid,
            telegram_user_id=101,
            telegram_username="alice",
            ticket_ids=[1],
            full_name="Alice Smith",
            address="10 Oak Rd",
            phone="+15551112222",
            account_number="ACC-101",
            screenshot_file_id="photo_1",
            now=t0,
        )

        # Before 30m: still locked
        self.assertEqual(self.db.expire_stale_locks(now=t0 + timedelta(minutes=29)), [])

        # After 31m: released back to AVAILABLE
        expired = self.db.expire_stale_locks(now=t0 + timedelta(minutes=31))
        self.assertEqual([r.request_id for r in expired], [req.request_id])

        updated_req = self.db.get_request(req.request_id)
        self.assertIsNotNone(updated_req)
        self.assertEqual(updated_req.status, RequestStatus.EXPIRED)
        self.assertEqual(self.db.get_ticket_counts(lid).available, 3)

    def test_manual_booking_sold_out_draw_and_winner_only_cleanup(self) -> None:
        lid = self._create_open_lottery(3)

        # Bot buyer buys ticket #1
        req = self.db.create_purchase_request(
            lottery_id=lid,
            telegram_user_id=201,
            telegram_username="winner_user",
            ticket_ids=[1],
            full_name="Winner One",
            address="1 Winner Way",
            phone="+15551110001",
            account_number="ACC-W1",
            screenshot_file_id="shot_w1",
        )
        self.db.approve_request(req.request_id)

        # Admin offline booking assigns #2 and #3 -> triggers SOLD_OUT
        booked, lottery = self.db.manual_book_tickets(
            lottery_id=lid,
            ticket_ids=[2, 3],
            buyer_name="Non Winner Offline",
            phone="+15559990000",
            address="99 Secret Ave",
        )
        self.assertEqual(len(booked), 2)
        self.assertEqual(lottery.status, LotteryStatus.SOLD_OUT)

        prizes = self.db.get_prize_tiers(lid)
        self.db.assign_prize_winner(lid, prizes[0].prize_id, 1)
        self.db.assign_prize_winner(lid, prizes[1].prize_id, 2)

        # Snapshot CSV includes all sold buyers before purge
        csv_before = self.db.export_lottery_csv(lid)
        self.assertIn("Winner One", csv_before)
        self.assertIn("Non Winner Offline", csv_before)

        # Purge non-winners (assign ticket #1 and #2 as winners, #3 is non-winner)
        # Re-test specifically with #1 only winning so #2 & #3 are non-winners:
        lid2 = self._create_open_lottery(2)
        req2 = self.db.create_purchase_request(
            lottery_id=lid2,
            telegram_user_id=301,
            telegram_username="champ",
            ticket_ids=[1],
            full_name="Champ Buyer",
            address="7 Victory St",
            phone="+15557770001",
            account_number="ACC-CHAMP",
            screenshot_file_id="shot_champ",
        )
        # Cannot open lid2 while lid is SOLD_OUT? Actually lid is SOLD_OUT so lid2 CAN open!
        self.db.approve_request(req2.request_id)
        _, lot2 = self.db.manual_book_tickets(
            lottery_id=lid2,
            ticket_ids=[2],
            buyer_name="Loser Person",
            phone="+15558880002",
            address="42 Private Ln",
        )
        self.assertEqual(lot2.status, LotteryStatus.SOLD_OUT)

        prizes2 = self.db.get_prize_tiers(lid2)
        self.db.assign_prize_winner(lid2, prizes2[0].prize_id, 1)

        audit = self.db.purge_non_winner_data(lid2)
        self.assertEqual(audit.total_sold, 2)
        summary = json.loads(audit.winner_summary_json)
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["ticket_id"], 1)
        self.assertEqual(summary[0]["buyer_name"], "Champ Buyer")

        tickets_after = {t.ticket_id: t for t in self.db.get_tickets(lid2)}
        # Winner retained
        self.assertEqual(tickets_after[1].buyer_name, "Champ Buyer")
        self.assertEqual(tickets_after[1].phone, "+15557770001")
        # Non-winner PII purged
        self.assertIsNone(tickets_after[2].buyer_name)
        self.assertIsNone(tickets_after[2].phone)
        self.assertIsNone(tickets_after[2].address)
        self.assertIsNone(tickets_after[2].telegram_user_id)
        # Ticket requests deleted
        self.assertEqual(self.db.get_user_requests(lid2, 301), [])
        self.assertEqual(self.db.get_lottery(lid2).status, LotteryStatus.ARCHIVED)


if __name__ == "__main__":
    unittest.main()
