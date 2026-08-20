"""Verification strictness and dual-cap retry accounting."""
from decimal import Decimal

import pytest

from backend.core.sealed_record import SealedAccountRecord
from backend.core.verification import (
    GLOBAL_CAP,
    PER_METHOD_CAP,
    VerificationCounters,
    choose_primary_factor,
    compare_identity,
    method_available,
    register_failure,
)


@pytest.fixture
def record():
    return SealedAccountRecord(
        account_id="ACC1001",
        full_name="Nithin Jain",
        dob="1990-05-14",
        aadhaar_last4="4321",
        pincode="400001",
        balance=Decimal("1250.75"),
    )


# -- strict matching -------------------------------------------------------------


def test_pass_requires_name_and_one_factor(record):
    assert compare_identity(record, "Nithin Jain", {"dob": "1990-05-14"}).passed
    assert compare_identity(record, "Nithin Jain", {"aadhaar": "4321"}).passed
    assert compare_identity(record, "Nithin Jain", {"pincode": "400001"}).passed
    assert not compare_identity(record, "Nithin Jain", {}).passed
    assert not compare_identity(record, "", {"dob": "1990-05-14"}).passed


def test_name_matching_is_case_sensitive(record):
    assert not compare_identity(record, "nithin jain", {"dob": "1990-05-14"}).passed
    assert not compare_identity(record, "NITHIN JAIN", {"dob": "1990-05-14"}).passed


def test_name_matching_collapses_whitespace_only(record):
    assert compare_identity(record, "  Nithin   Jain ", {"dob": "1990-05-14"}).passed


def test_no_partial_or_fuzzy_matching(record):
    assert not compare_identity(record, "Nithin", {"dob": "1990-05-14"}).passed
    assert not compare_identity(record, "Nithin Jainn", {"dob": "1990-05-14"}).passed
    assert not compare_identity(record, "Nithin Jain", {"dob": "1990-05-15"}).passed
    assert not compare_identity(record, "Nithin Jain", {"aadhaar": "4322"}).passed


def test_leap_year_near_misses_fail():
    rahul = SealedAccountRecord(
        account_id="ACC1004", full_name="Rahul Mehta", dob="1988-02-29",
        aadhaar_last4="1357", pincode="400004", balance=Decimal("3200.50"),
    )
    assert compare_identity(rahul, "Rahul Mehta", {"dob": "1988-02-29"}).passed
    assert not compare_identity(rahul, "Rahul Mehta", {"dob": "1988-02-28"}).passed


def test_any_of_multiple_claimed_factors_passes(record):
    result = compare_identity(record, "Nithin Jain", {"dob": "1990-01-01", "pincode": "400001"})
    assert result.passed and result.matched_method == "pincode"


# -- counters ---------------------------------------------------------------------


def test_per_method_cap_locks_at_three():
    counters = VerificationCounters()
    assert not register_failure(counters, "dob").locked_out
    assert not register_failure(counters, "dob").locked_out
    charge = register_failure(counters, "dob")
    assert charge.locked_out and charge.lock_reason == "method_cap"
    assert counters.attempts_by_method["dob"] == PER_METHOD_CAP


def test_global_cap_locks_at_seven_via_ping_pong():
    counters = VerificationCounters()
    for method in ("dob", "dob", "aadhaar", "aadhaar", "pincode", "pincode"):
        assert not register_failure(counters, method).locked_out
    charge = register_failure(counters, "dob")  # 7th failure anywhere locks
    assert charge.locked_out
    assert counters.attempts_total == GLOBAL_CAP


def test_method_switching_keeps_per_method_counters():
    counters = VerificationCounters()
    register_failure(counters, "dob")
    register_failure(counters, "pincode")
    register_failure(counters, "dob")
    assert counters.attempts_by_method == {"dob": 2, "aadhaar": 0, "pincode": 1}
    assert method_available(counters, "dob")
    register_failure(counters, "dob")
    assert not method_available(counters, "dob")
    assert counters.remaining_methods() == ["aadhaar", "pincode"]


def test_choose_primary_factor():
    assert choose_primary_factor({"pincode": "400001"}, None) == "pincode"
    assert choose_primary_factor({"dob": "x", "pincode": "y"}, "pincode") == "pincode"
    assert choose_primary_factor({"dob": "x", "pincode": "y"}, None) == "dob"
    assert choose_primary_factor({}, "aadhaar") == "aadhaar"


def test_comparisons_fail_closed_after_drop(record):
    record.drop_secrets()
    assert not compare_identity(record, "Nithin Jain", {"dob": "1990-05-14"}).passed
