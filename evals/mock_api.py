"""Offline simulator of the provided payment/lookup API.

Faithful to the documented server behavior: validates card format, CVV,
expiry and balance — never identity — and does not persist balance updates.
Deterministic transaction IDs keep repeat eval runs byte-identical.

Test/eval hooks:
  * ``fail_next("lookup"|"payment", n)``   -> next n calls return TransportFailure
  * ``force_payment_errors.append(code)``  -> next payment returns that decline
  * ``calls``                              -> ordered log of (endpoint, redacted payload)
  * ``on_call``                            -> callback fired before each call is answered
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from backend.core.api_client import (
    LookupNotFound,
    LookupOutcome,
    LookupSuccess,
    PaymentDeclined,
    PaymentOutcome,
    PaymentSuccess,
    TransportFailure,
)
from backend.core.sealed_record import SealedAccountRecord
from backend.core.validators import luhn_ok

#: Sample accounts from the assignment.
SAMPLE_ACCOUNTS: Dict[str, dict] = {
    "ACC1001": {
        "full_name": "Nithin Jain", "dob": "1990-05-14",
        "aadhaar_last4": "4321", "pincode": "400001", "balance": Decimal("1250.75"),
    },
    "ACC1002": {
        "full_name": "Rajarajeswari Balasubramaniam", "dob": "1985-11-23",
        "aadhaar_last4": "9876", "pincode": "400002", "balance": Decimal("540.00"),
    },
    "ACC1003": {
        "full_name": "Priya Agarwal", "dob": "1992-08-10",
        "aadhaar_last4": "2468", "pincode": "400003", "balance": Decimal("0.00"),
    },
    "ACC1004": {
        "full_name": "Rahul Mehta", "dob": "1988-02-29",  # intentional leap-year DOB
        "aadhaar_last4": "1357", "pincode": "400004", "balance": Decimal("3200.50"),
    },
}


@dataclass
class MockPaymentAPI:
    today: date = field(default_factory=lambda: date(2026, 8, 13))
    accounts: Dict[str, dict] = field(default_factory=lambda: dict(SAMPLE_ACCOUNTS))
    calls: List[tuple] = field(default_factory=list)
    force_payment_errors: List[str] = field(default_factory=list)
    on_call: Optional[Callable[[str], None]] = None
    _fail_lookup: int = 0
    _fail_payment: int = 0
    _txn_counter: int = 0

    def fail_next(self, endpoint: str, n: int = 1) -> None:
        if endpoint == "lookup":
            self._fail_lookup += n
        else:
            self._fail_payment += n

    # ------------------------------------------------------------------------

    def lookup_account(self, account_id: str) -> LookupOutcome:
        if self.on_call:
            self.on_call("lookup-account")
        self.calls.append(("lookup-account", {"account_id": account_id}))
        if self._fail_lookup > 0:
            self._fail_lookup -= 1
            return TransportFailure("simulated")
        data = self.accounts.get(account_id)
        if data is None:
            return LookupNotFound()
        return LookupSuccess(
            SealedAccountRecord(
                account_id=account_id,
                full_name=data["full_name"],
                dob=data["dob"],
                aadhaar_last4=data["aadhaar_last4"],
                pincode=data["pincode"],
                balance=data["balance"],
            )
        )

    def process_payment(
        self,
        *,
        account_id: str,
        amount: Decimal,
        cardholder_name: str,
        card_number: str,
        cvv: str,
        expiry_month: int,
        expiry_year: int,
    ) -> PaymentOutcome:
        if self.on_call:
            self.on_call("process-payment")
        self.calls.append(
            (
                "process-payment",
                {
                    "account_id": account_id,
                    "amount": float(amount) if amount is not None else None,
                    "card_last4": card_number[-4:] if card_number else None,
                },
            )
        )
        if self._fail_payment > 0:
            self._fail_payment -= 1
            return TransportFailure("simulated")
        if self.force_payment_errors:
            return PaymentDeclined(self.force_payment_errors.pop(0))

        # Documented server-side validation order (amount -> card -> balance).
        if amount is None or amount <= 0 or -Decimal(str(amount)).as_tuple().exponent > 2:
            return PaymentDeclined("invalid_amount")
        digits = str(card_number or "")
        if not digits.isdigit() or not 13 <= len(digits) <= 19 or not luhn_ok(digits):
            return PaymentDeclined("invalid_card")
        expected_cvv_len = 4 if digits.startswith(("34", "37")) else 3
        if not str(cvv or "").isdigit() or len(str(cvv)) != expected_cvv_len:
            return PaymentDeclined("invalid_cvv")
        if not 1 <= int(expiry_month) <= 12 or (int(expiry_year), int(expiry_month)) < (self.today.year, self.today.month):
            return PaymentDeclined("invalid_expiry")
        data = self.accounts.get(account_id)
        balance = data["balance"] if data else Decimal("0")
        if Decimal(str(amount)) > balance:  # balance is never persisted
            return PaymentDeclined("insufficient_balance")
        self._txn_counter += 1
        return PaymentSuccess(f"txn_mock_{self._txn_counter:06d}")
