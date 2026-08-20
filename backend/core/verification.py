"""Strict identity verification and dual-cap retry accounting (FR-22..FR-26).

Pure functions over the sealed record and plain counters:

* PASS requires an exact (whitespace-normalized, case-sensitive) full-name
  match AND at least one exact factor match among the claimed factors.
* No fuzzy/phonetic/partial/case-insensitive matching anywhere (FR-23).
* Counters (PD-3): only failed comparisons increment; lockout when the
  attempted method reaches 3 failures OR the global total reaches 7.
* When a user volunteers several factors at once, all are compared for the
  pass decision (most forgiving, matches the assignment's rule), but a
  failure is charged as ONE attempt against the primary factor (documented
  design decision; keeps PD-3's arithmetic exact).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional

from .sealed_record import SealedAccountRecord

METHODS = ("dob", "aadhaar", "pincode")
PER_METHOD_CAP = 3
GLOBAL_CAP = 7


@dataclass
class VerificationCounters:
    attempts_total: int = 0
    attempts_by_method: Dict[str, int] = field(default_factory=lambda: {m: 0 for m in METHODS})

    def remaining_methods(self) -> list:
        """Methods still below the per-method cap (usable for another try)."""
        return [m for m in METHODS if self.attempts_by_method[m] < PER_METHOD_CAP]


@dataclass(frozen=True)
class VerifyResult:
    passed: bool
    matched_method: Optional[str] = None
    name_matched: bool = False  # internal only — never disclosed to the user (PD-12)


def compare_identity(
    record: SealedAccountRecord,
    claimed_name: str,
    claimed_factors: Dict[str, str],
) -> VerifyResult:
    """One strict local comparison against the sealed record.

    ``claimed_factors`` maps method -> claimed value (dob values in canonical
    ISO form).  Comparison consumes no attempt by itself; the caller charges
    counters via :func:`register_failure` only when this returns not-passed.
    """
    name_ok = record.matches_full_name(claimed_name)
    matched: Optional[str] = None
    for method, value in claimed_factors.items():
        if value is None:
            continue
        if method == "dob" and record.matches_dob(value):
            matched = "dob"
        elif method == "aadhaar" and record.matches_aadhaar_last4(value):
            matched = "aadhaar"
        elif method == "pincode" and record.matches_pincode(value):
            matched = "pincode"
        if matched:
            break
    return VerifyResult(passed=name_ok and matched is not None, matched_method=matched, name_matched=name_ok)


def choose_primary_factor(claimed_factors: Dict[str, str], chosen: Optional[str]) -> str:
    """Which method a failed attempt is charged to: the explicitly chosen
    method when it carries a value, else the first populated one in the
    canonical order dob > aadhaar > pincode."""
    if chosen and claimed_factors.get(chosen):
        return chosen
    for method in METHODS:
        if claimed_factors.get(method):
            return method
    return chosen or "dob"


@dataclass(frozen=True)
class FailureCharge:
    method: str
    method_failures: int
    attempts_total: int
    locked_out: bool
    lock_reason: Optional[str] = None  # "method_cap" | "global_cap"


def register_failure(counters: VerificationCounters, method: str) -> FailureCharge:
    """Charge one failed attempt to ``method`` and evaluate lockout (PD-3)."""
    counters.attempts_by_method[method] = counters.attempts_by_method.get(method, 0) + 1
    counters.attempts_total += 1
    if counters.attempts_by_method[method] >= PER_METHOD_CAP:
        return FailureCharge(method, counters.attempts_by_method[method], counters.attempts_total, True, "method_cap")
    if counters.attempts_total >= GLOBAL_CAP:
        return FailureCharge(method, counters.attempts_by_method[method], counters.attempts_total, True, "global_cap")
    return FailureCharge(method, counters.attempts_by_method[method], counters.attempts_total, False)


def method_available(counters: VerificationCounters, method: str) -> bool:
    return counters.attempts_by_method.get(method, 0) < PER_METHOD_CAP
