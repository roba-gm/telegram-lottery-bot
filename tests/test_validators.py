"""Tests for input validators."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lottery_bot.validators import (  # noqa: E402
    ValidationError,
    parse_prize_tiers,
    parse_ticket_ids,
    validate_account_number,
    validate_address,
    validate_full_name,
    validate_phone,
    validate_positive_int,
    validate_positive_price,
)


class ValidatorTests(unittest.TestCase):
    def test_validate_full_name(self) -> None:
        self.assertEqual(validate_full_name("  Jane   Doe "), "Jane Doe")
        with self.assertRaises(ValidationError):
            validate_full_name("/start")
        with self.assertRaises(ValidationError):
            validate_full_name("12345")

    def test_validate_address(self) -> None:
        self.assertEqual(validate_address("123 Main Street"), "123 Main Street")
        with self.assertRaises(ValidationError):
            validate_address("abc")

    def test_validate_phone(self) -> None:
        self.assertEqual(validate_phone("+1 (555) 123-4567"), "+15551234567")
        with self.assertRaises(ValidationError):
            validate_phone("123")
        with self.assertRaises(ValidationError):
            validate_phone("not-a-phone")

    def test_validate_account_number(self) -> None:
        self.assertEqual(validate_account_number("ACC-998877"), "ACC-998877")
        with self.assertRaises(ValidationError):
            validate_account_number("12")

    def test_parse_ticket_ids(self) -> None:
        self.assertEqual(parse_ticket_ids("12, 5, #12 3", max_ticket_id=50), [3, 5, 12])
        with self.assertRaises(ValidationError):
            parse_ticket_ids("0, 5", max_ticket_id=50)
        with self.assertRaises(ValidationError):
            parse_ticket_ids("51", max_ticket_id=50)

    def test_parse_prize_tiers(self) -> None:
        tiers = parse_prize_tiers("1st: Gold Watch\n2nd - Cash $200\nGift Basket")
        self.assertEqual(
            tiers,
            [
                ("1st", "Gold Watch"),
                ("2nd", "Cash $200"),
                ("3rd", "Gift Basket"),
            ],
        )

    def test_numeric_validators(self) -> None:
        self.assertEqual(validate_positive_int("100", field_name="Count"), 100)
        self.assertEqual(validate_positive_price("15.5"), 15.5)
        with self.assertRaises(ValidationError):
            validate_positive_price("0")


if __name__ == "__main__":
    unittest.main()
