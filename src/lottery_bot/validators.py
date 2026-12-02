"""Input validation helpers for buyer forms and admin setup."""

from __future__ import annotations

import re


class ValidationError(ValueError):
    """Raised when user input fails validation with a user-friendly message."""


_PHONE_STRIP_RE = re.compile(r"[\s\-().]+")
_PHONE_VALID_RE = re.compile(r"^\+?\d{7,15}$")
_ACCOUNT_VALID_RE = re.compile(r"^[A-Za-z0-9\s\-_./:+]{3,64}$")


def validate_full_name(raw: str) -> str:
    """Validate buyer full name."""
    value = " ".join(raw.strip().split())
    if not value or value.startswith("/"):
        raise ValidationError("Please enter your full name (commands are not allowed).")
    if len(value) < 2 or len(value) > 100:
        raise ValidationError("Full name must be between 2 and 100 characters.")
    letter_count = sum(1 for ch in value if ch.isalpha())
    if letter_count < 2:
        raise ValidationError("Full name must contain at least 2 letters.")
    return value


def validate_address(raw: str) -> str:
    """Validate buyer residential address."""
    value = " ".join(raw.strip().split())
    if not value or value.startswith("/"):
        raise ValidationError("Please enter your residential address.")
    if len(value) < 5 or len(value) > 250:
        raise ValidationError("Address must be between 5 and 250 characters.")
    return value


def validate_phone(raw: str) -> str:
    """Validate and normalize phone number."""
    cleaned = _PHONE_STRIP_RE.sub("", raw.strip())
    if not _PHONE_VALID_RE.match(cleaned):
        raise ValidationError(
            "Please enter a valid phone number (7 to 15 digits, optional leading +)."
        )
    return cleaned


def validate_account_number(raw: str) -> str:
    """Validate sender payment account number or reference."""
    value = " ".join(raw.strip().split())
    if not value or value.startswith("/"):
        raise ValidationError("Please enter your sender account number.")
    if not _ACCOUNT_VALID_RE.match(value):
        raise ValidationError(
            "Account number must be 3 to 64 valid characters (letters, digits, -, _, ., /)."
        )
    return value


def validate_positive_int(raw: str, *, field_name: str, minimum: int = 1, maximum: int = 5000) -> int:
    """Validate a bounded positive integer."""
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValidationError(f"{field_name} must be a whole number.") from exc
    if value < minimum or value > maximum:
        raise ValidationError(f"{field_name} must be between {minimum} and {maximum}.")
    return value


def validate_positive_price(raw: str) -> float:
    """Validate a positive ticket price."""
    cleaned = raw.strip().replace(",", "")
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ValidationError("Ticket price must be a valid number (e.g., 10 or 10.50).") from exc
    if value <= 0:
        raise ValidationError("Ticket price must be greater than 0.")
    return round(value, 2)


def parse_ticket_ids(raw: str, *, max_ticket_id: int) -> list[int]:
    """Parse comma- or space-separated ticket numbers into a sorted unique list."""
    tokens = [tok for tok in re.split(r"[\s,]+", raw.strip()) if tok]
    if not tokens:
        raise ValidationError("Please enter at least one ticket number (e.g., 5 or 5, 12, 18).")

    ticket_ids: list[int] = []
    seen: set[int] = set()
    for tok in tokens:
        if tok.startswith("#"):
            tok = tok[1:]
        try:
            num = int(tok)
        except ValueError as exc:
            raise ValidationError(f"'{tok}' is not a valid ticket number.") from exc
        if num < 1 or num > max_ticket_id:
            raise ValidationError(f"Ticket #{num} is out of range (1 to {max_ticket_id}).")
        if num not in seen:
            seen.add(num)
            ticket_ids.append(num)

    return sorted(ticket_ids)


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def parse_prize_tiers(raw: str) -> list[tuple[str, str]]:
    """Parse multi-line prize tier input into (rank, description) pairs."""
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        raise ValidationError("Please enter at least one prize tier.")

    tiers: list[tuple[str, str]] = []
    for idx, line in enumerate(lines, start=1):
        if ":" in line:
            rank, desc = line.split(":", maxsplit=1)
        elif " - " in line:
            rank, desc = line.split(" - ", maxsplit=1)
        else:
            rank, desc = _ordinal(idx), line

        rank = rank.strip()
        desc = desc.strip()
        if not rank or not desc:
            raise ValidationError(f"Prize line '{line}' must include both a rank and description.")
        tiers.append((rank, desc))

    return tiers
