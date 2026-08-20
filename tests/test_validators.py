"""Unit tests for backend/core/validators.py — every input boundary."""
from datetime import date
from decimal import Decimal

import pytest

from backend.core import validators as v

TODAY = date(2026, 8, 13)


# -- account id -----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("ACC1001", "ACC1001"),
        ("acc1001", "ACC1001"),
        ("acc 1001", "ACC1001"),
        ("Acc-1001", "ACC1001"),
        (" ACC  1001 ", "ACC1001"),
        ("1001", None),
        ("ACCX1", None),
        ("ACC", None),
    ],
)
def test_normalize_account_id(raw, expected):
    assert v.normalize_account_id(raw) == expected


# -- dates ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1990-05-14", "1990-05-14"),
        ("14-05-1990", "1990-05-14"),
        ("14/05/1990", "1990-05-14"),
        ("14.05.1990", "1990-05-14"),
        ("14th May 1990", "1990-05-14"),
        ("May 14, 1990", "1990-05-14"),
        ("may 14 90", "1990-05-14"),
        ("19900514", "1990-05-14"),
        ("05/14/1990", "1990-05-14"),  # month-first resolved: day-first impossible
        ("1988-02-29", "1988-02-29"),  # leap year is a valid date
    ],
)
def test_parse_dob_ok(raw, expected):
    result = v.parse_dob(raw, TODAY)
    assert result.status == "ok"
    assert result.iso == expected


@pytest.mark.parametrize("raw", ["1989-02-29", "2001-02-29", "31-04-1990", "00-00-0000", "hello"])
def test_parse_dob_invalid_calendar(raw):
    assert v.parse_dob(raw, TODAY).status == "invalid"


def test_two_digit_year_resolution():
    assert v.parse_dob("14-05-90", TODAY).iso == "1990-05-14"   # age 36: plausible 19xx
    assert v.parse_dob("14-05-05", TODAY).iso == "2005-05-14"   # 1905 implausible -> 20xx


def test_day_first_preferred():
    assert v.parse_dob("05-04-1990", TODAY).iso == "1990-04-05"


# -- card numbers -----------------------------------------------------------------


def test_card_number_valid_with_separators():
    assert v.validate_card_number("4532 0151 1283 0366").number == "4532015112830366"
    assert v.validate_card_number("4532-0151-1283-0366").status == "ok"


@pytest.mark.parametrize(
    "raw,status",
    [
        ("4532015112830367", "luhn_failed"),
        ("453201511283", "bad_length"),
        ("45320151128303661111899", "bad_length"),
        ("4532 01xx xxxx 0366", "masked"),
        ("4532 01** **** 0366", "masked"),
        ("not a card", "invalid"),
    ],
)
def test_card_number_rejections(raw, status):
    assert v.validate_card_number(raw).status == status


# -- cvv ---------------------------------------------------------------------------


def test_cvv_rules():
    assert v.validate_cvv("123", "4532015112830366") == "123"
    assert v.validate_cvv("1234", "4532015112830366") is None   # non-Amex needs 3
    assert v.validate_cvv("1234", "371449635398431") == "1234"  # Amex needs 4
    assert v.validate_cvv("123", "371449635398431") is None
    assert v.validate_cvv("123") == "123"                        # card unknown: provisional
    assert v.validate_cvv("12") is None
    assert v.validate_cvv("12345") is None
    assert v.validate_cvv("abc") is None


# -- expiry ------------------------------------------------------------------------


def test_expiry_validation():
    assert v.validate_expiry(12, 2027, TODAY).status == "ok"
    assert v.validate_expiry(12, 27, TODAY) == v.validate_expiry(12, 2027, TODAY)
    assert v.validate_expiry(8, 2026, TODAY).status == "ok"       # current month valid
    expired = v.validate_expiry(7, 2026, TODAY)
    assert expired.status == "expired"
    assert (expired.month, expired.year) == (7, 2026)             # values carried for messaging
    assert v.validate_expiry(13, 2027, TODAY).status == "invalid"
    assert v.validate_expiry(0, 2027, TODAY).status == "invalid"


@pytest.mark.parametrize(
    "raw,month,year",
    [
        ("12/27", 12, 2027),
        ("expires 12/2027", 12, 2027),
        ("December 2027", 12, 2027),
        ("expires December 2027", 12, 2027),
        ("12-27", 12, 2027),
    ],
)
def test_parse_expiry(raw, month, year):
    result = v.parse_expiry(raw, TODAY)
    assert result is not None and result.status == "ok"
    assert (result.month, result.year) == (month, year)


# -- amounts -----------------------------------------------------------------------


def test_amount_validation():
    balance = Decimal("1250.75")
    assert v.validate_amount("500", balance).amount == Decimal("500.00")
    assert v.validate_amount("1,000.50", balance).amount == Decimal("1000.50")
    assert v.validate_amount("₹500", balance).amount == Decimal("500.00")
    assert v.validate_amount("0", balance).status == "not_positive"
    assert v.validate_amount("-5", balance).status == "not_positive"
    assert v.validate_amount("-500", balance).status == "not_positive"
    assert v.validate_amount("500.555", balance).status == "too_many_decimals"
    assert v.validate_amount("1300", balance).status == "exceeds_balance"
    assert v.validate_amount("1250.75", balance).status == "ok"   # exactly the balance
    assert v.validate_amount("garbage", balance).status == "invalid"


# -- aadhaar / pincode --------------------------------------------------------------


def test_aadhaar_and_pincode():
    assert v.validate_aadhaar_last4("4321") == "4321"
    assert v.validate_aadhaar_last4("4 3 2 1") == "4321"
    assert v.validate_aadhaar_last4("432") is None
    assert v.validate_aadhaar_last4("43210") is None
    assert v.validate_pincode("400001") == "400001"
    assert v.validate_pincode("40001") is None
    assert v.validate_pincode("4000011") is None


# -- whitespace normalization --------------------------------------------------------


def test_normalize_whitespace_preserves_case():
    assert v.normalize_whitespace("  Nithin   Jain ") == "Nithin Jain"
    assert v.normalize_whitespace("nithin jain") == "nithin jain"
