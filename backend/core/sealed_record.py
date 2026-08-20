"""Sealed container for the looked-up account record (PD-21 layer 2, FR-22d).

The record's secret fields (full name for matching, DOB, Aadhaar last 4,
pincode) are reachable only through boolean ``matches_*`` methods — no method
returns a secret value.  ``str``/``repr`` are masked, pickling/copying is
blocked, and the record is never serialized into an LLM prompt or template
context (layers 1 and 3 live in ``extraction.py`` / ``templates``).

Lifecycle (PD-15 / FR-22a):
  * fetched once, immediately after the account ID is confirmed
  * on successful verification -> ``drop_secrets()`` keeps only
    ``account_id`` and ``balance``
  * on lockout or session close -> ``wipe()``
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from .redaction import EgressFilter, digit_variants, dob_variants
from .validators import normalize_whitespace


class SealedAccountRecord:
    __slots__ = ("_account_id", "_full_name", "_dob", "_aadhaar_last4", "_pincode", "_balance", "_state")

    def __init__(
        self,
        *,
        account_id: str,
        full_name: str,
        dob: str,
        aadhaar_last4: str,
        pincode: str,
        balance: Decimal,
    ) -> None:
        self._account_id = account_id
        self._full_name = full_name
        self._dob = dob
        self._aadhaar_last4 = str(aadhaar_last4)
        self._pincode = str(pincode)
        self._balance = Decimal(balance).quantize(Decimal("0.01"))
        self._state = "sealed"  # sealed -> secrets_dropped -> wiped

    # -- non-secret accessors ------------------------------------------------

    @property
    def account_id(self) -> Optional[str]:
        return self._account_id

    @property
    def balance(self) -> Optional[Decimal]:
        return self._balance

    @property
    def state(self) -> str:
        return self._state

    @property
    def has_secrets(self) -> bool:
        return self._state == "sealed"

    # -- compare-only access to secrets (FR-22d) ------------------------------

    def matches_full_name(self, claimed: str) -> bool:
        """PD-1: whitespace-normalized, case-sensitive exact match."""
        if self._state != "sealed":
            return False
        return normalize_whitespace(claimed) == normalize_whitespace(self._full_name)

    def matches_dob(self, claimed_iso: str) -> bool:
        if self._state != "sealed":
            return False
        return claimed_iso == self._dob

    def matches_aadhaar_last4(self, claimed: str) -> bool:
        if self._state != "sealed":
            return False
        return claimed == self._aadhaar_last4

    def matches_pincode(self, claimed: str) -> bool:
        if self._state != "sealed":
            return False
        return claimed == self._pincode

    # -- egress guardrail wiring (PD-21 layer 4) ------------------------------

    def arm_egress_filter(self, egress: EgressFilter) -> None:
        """Push *detection variants* of the secrets into the egress filter.

        The filter consumes them for substring scanning only; nothing here
        creates a path that returns a secret to message-building code.
        """
        if self._state != "sealed":
            return
        egress.register_secret(f"name:{normalize_whitespace(self._full_name)}", {self._full_name})
        egress.register_secret(f"dob:{self._dob}", dob_variants(self._dob))
        egress.register_secret(f"aadhaar:{self._aadhaar_last4}", digit_variants(self._aadhaar_last4))
        egress.register_secret(f"pincode:{self._pincode}", digit_variants(self._pincode))

    # -- lifecycle (PD-15) -----------------------------------------------------

    def drop_secrets(self) -> None:
        """Verification succeeded: keep only account_id and balance."""
        self._full_name = None
        self._dob = None
        self._aadhaar_last4 = None
        self._pincode = None
        self._state = "secrets_dropped"

    def wipe(self) -> None:
        """Lockout / session close: destroy everything."""
        self.drop_secrets()
        self._account_id = None
        self._balance = None
        self._state = "wiped"

    # -- containment ------------------------------------------------------------

    def __str__(self) -> str:  # masked (FR-22d)
        return f"SealedAccountRecord(account_id={self._account_id}, secrets=<{self._state}>)"

    __repr__ = __str__

    def __reduce__(self):  # block pickle/deepcopy-based extraction
        raise TypeError("SealedAccountRecord cannot be serialized")

    def __iter__(self):
        raise TypeError("SealedAccountRecord is not iterable")
