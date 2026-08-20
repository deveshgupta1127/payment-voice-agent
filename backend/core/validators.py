"""Deterministic validators (FR-14..FR-21).

Every function here is pure: no I/O, no globals, injectable ``today`` where
time matters.  All extracted values pass through these before they are stored
in session state or placed in an API payload (BR-07, FR-9).
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional

# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")


def normalize_whitespace(text: str) -> str:
    """Trim and collapse internal whitespace runs to single spaces (PD-1).

    Casing is preserved: extraction artifacts are transport noise, casing is
    identity data.
    """
    return _WS_RE.sub(" ", text.strip())


# ---------------------------------------------------------------------------
# Account ID (FR-14)
# ---------------------------------------------------------------------------

_ACCOUNT_ID_RE = re.compile(r"^ACC\d+$")


def normalize_account_id(raw: str) -> Optional[str]:
    """``"acc 1001"`` -> ``"ACC1001"``; None when not a valid account ID."""
    candidate = re.sub(r"[\s\-_.]", "", raw).upper()
    if _ACCOUNT_ID_RE.match(candidate):
        return candidate
    return None


# ---------------------------------------------------------------------------
# Dates / DOB (FR-15, FR-11, PD-10)
# ---------------------------------------------------------------------------

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})
_MONTHS["sept"] = 9


@dataclass(frozen=True)
class DobResult:
    """Outcome of DOB parsing.

    ``status``:
      * ``ok``        -> ``iso`` holds the canonical YYYY-MM-DD value
      * ``invalid``   -> not a real calendar date (e.g. 1989-02-29) or unparseable
      * ``ambiguous`` -> two-digit year could not be resolved to a plausible age
    """

    status: str
    iso: Optional[str] = None


def _resolve_two_digit_year(yy: int, today: date) -> Optional[int]:
    """FR-11: two-digit DOB years resolve to 19xx when the age is plausible
    (18-100 years); otherwise try 20xx; ambiguous/implausible -> None."""
    for century in (1900, 2000):
        year = century + yy
        age = today.year - year
        if 18 <= age <= 100:
            return year
    return None


def _build_dob(year: int, month: int, day: int) -> DobResult:
    if not 1 <= month <= 12:
        return DobResult("invalid")
    try:
        d = date(year, month, day)  # real calendar validation, leap years included (PD-10)
    except ValueError:
        return DobResult("invalid")
    return DobResult("ok", d.isoformat())


def parse_dob(text: str, today: Optional[date] = None) -> DobResult:
    """Parse a date of birth from a normalized snippet into canonical ISO form.

    Accepted shapes (FR-7 examples): ``1990-05-14``, ``14-05-1990``,
    ``14/05/1990``, ``14th May 1990``, ``May 14, 90``, ``19900514``.
    Day-first is preferred for numeric ``a/b/c`` forms (Indian convention,
    matching the assignment's ``14-05-1990`` sample); the interpretation is
    swapped only when day-first is impossible.
    """
    today = today or date.today()
    t = normalize_whitespace(text).lower().replace(",", " ").replace("  ", " ")
    t = re.sub(r"\b(\d{1,2})(st|nd|rd|th)\b", r"\1", t)  # 14th -> 14
    t = re.sub(r"\bof\b", " ", t)
    t = normalize_whitespace(t)

    # ISO: 1990-05-14 / 1990/05/14
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", t)
    if m:
        return _build_dob(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # Compact: 19900514
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", t)
    if m:
        return _build_dob(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # Numeric day-first (or swapped): 14-05-1990 / 14/05/90
    m = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})", t)
    if m:
        a, b, y_raw = int(m.group(1)), int(m.group(2)), m.group(3)
        if len(y_raw) == 2:
            year = _resolve_two_digit_year(int(y_raw), today)
            if year is None:
                return DobResult("ambiguous")
        else:
            year = int(y_raw)
        day, month = a, b
        if month > 12 and day <= 12:
            day, month = b, a  # day-first impossible; must be month-first
        return _build_dob(year, month, day)

    # "14 may 1990" / "may 14 1990" / "may 14 90"
    m = re.fullmatch(r"(\d{1,2}) ([a-z]+) (\d{2,4})", t)
    name_first = re.fullmatch(r"([a-z]+) (\d{1,2}) (\d{2,4})", t)
    if m or name_first:
        if m:
            day, month_name, y_raw = int(m.group(1)), m.group(2), m.group(3)
        else:
            month_name, day, y_raw = name_first.group(1), int(name_first.group(2)), name_first.group(3)
        month = _MONTHS.get(month_name)
        if month is None:
            return DobResult("invalid")
        if len(y_raw) == 2:
            year = _resolve_two_digit_year(int(y_raw), today)
            if year is None:
                return DobResult("ambiguous")
        else:
            year = int(y_raw)
        return _build_dob(year, month, day)

    return DobResult("invalid")


def validate_dob_iso(iso: str) -> Optional[str]:
    """Validate an already-ISO-shaped DOB string; canonical form or None."""
    result = parse_dob(iso)
    return result.iso if result.status == "ok" else None


# ---------------------------------------------------------------------------
# Card number (FR-16)
# ---------------------------------------------------------------------------

_MASK_CHARS_RE = re.compile(r"[*xX••]")


def luhn_ok(digits: str) -> bool:
    """Luhn checksum over a digit string."""
    if not digits.isdigit():
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class CardNumberResult:
    status: str  # ok | masked | bad_length | luhn_failed | invalid
    number: Optional[str] = None


def validate_card_number(raw: str) -> CardNumberResult:
    """Strip spaces/dashes; require 13-19 digits passing Luhn; reject masked
    input outright (the API rejects masked PANs, BRD constraint)."""
    stripped = re.sub(r"[\s\-]", "", raw)
    if _MASK_CHARS_RE.search(stripped):
        return CardNumberResult("masked")
    if not stripped.isdigit():
        return CardNumberResult("invalid")
    if not 13 <= len(stripped) <= 19:
        return CardNumberResult("bad_length")
    if not luhn_ok(stripped):
        return CardNumberResult("luhn_failed")
    return CardNumberResult("ok", stripped)


def is_amex(card_number: str) -> bool:
    return card_number.startswith(("34", "37"))


def validate_cvv(raw: str, card_number: Optional[str] = None) -> Optional[str]:
    """FR-17: exactly 3 digits, or exactly 4 when the card is Amex.

    When the card number is unknown yet, 3 or 4 digits are provisionally
    accepted; the pairing is re-checked before the payment call.
    """
    cvv = re.sub(r"\s", "", raw)
    if not cvv.isdigit():
        return None
    if card_number is None:
        return cvv if len(cvv) in (3, 4) else None
    expected = 4 if is_amex(card_number) else 3
    return cvv if len(cvv) == expected else None


# ---------------------------------------------------------------------------
# Expiry (FR-18)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExpiryResult:
    status: str  # ok | expired | invalid
    month: Optional[int] = None
    year: Optional[int] = None


def validate_expiry(month: int, year: int, today: Optional[date] = None) -> ExpiryResult:
    """Month 1-12; two-digit years resolve to 20xx; reject already-expired
    cards (a card is valid through the last day of its expiry month)."""
    today = today or date.today()
    if not 1 <= month <= 12:
        return ExpiryResult("invalid")
    if 0 <= year <= 99:
        year += 2000
    if year < 2000 or year > 2099:
        return ExpiryResult("invalid")
    if (year, month) < (today.year, today.month):
        return ExpiryResult("expired", month, year)
    return ExpiryResult("ok", month, year)


def parse_expiry(text: str, today: Optional[date] = None) -> Optional[ExpiryResult]:
    """Parse expiry phrasings: ``12/27``, ``12-2027``, ``December 2027``,
    ``expires 12 27``.  Returns None when nothing expiry-shaped is present."""
    t = normalize_whitespace(text).lower().replace(",", " ")
    m = re.search(r"\b(\d{1,2})\s*[/\-.]\s*(\d{2,4})\b", t)
    if m:
        return validate_expiry(int(m.group(1)), int(m.group(2)), today)
    m = re.search(r"\b([a-z]{3,9})\.?\s+(\d{2,4})\b", t)
    if m and m.group(1) in _MONTHS:
        return validate_expiry(_MONTHS[m.group(1)], int(m.group(2)), today)
    m = re.search(r"\bmonth\s+(\d{1,2})\b.*?\byear\s+(\d{2,4})\b", t)
    if m:
        return validate_expiry(int(m.group(1)), int(m.group(2)), today)
    return None


# ---------------------------------------------------------------------------
# Amount (FR-19)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AmountResult:
    status: str  # ok | not_positive | too_many_decimals | exceeds_balance | invalid
    amount: Optional[Decimal] = None


def validate_amount(raw: object, balance: Optional[Decimal] = None) -> AmountResult:
    """Positive, at most 2 decimal places, and (when a balance is known)
    ``amount <= balance``."""
    try:
        if isinstance(raw, Decimal):
            amount = raw
        else:
            amount = Decimal(str(raw).replace(",", "").replace("₹", "").strip())
    except (InvalidOperation, ValueError):
        return AmountResult("invalid")
    if amount <= 0:
        return AmountResult("not_positive")
    if -amount.as_tuple().exponent > 2:
        return AmountResult("too_many_decimals")
    amount = amount.quantize(Decimal("0.01"))
    if balance is not None and amount > balance:
        return AmountResult("exceeds_balance")
    return AmountResult("ok", amount)


# ---------------------------------------------------------------------------
# Aadhaar last 4 / pincode (FR-20)
# ---------------------------------------------------------------------------


def validate_aadhaar_last4(raw: str) -> Optional[str]:
    digits = re.sub(r"\D", "", raw)
    return digits if len(digits) == 4 else None


def validate_pincode(raw: str) -> Optional[str]:
    digits = re.sub(r"\D", "", raw)
    return digits if len(digits) == 6 else None
