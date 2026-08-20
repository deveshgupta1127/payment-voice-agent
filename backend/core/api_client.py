"""Typed wrappers around the two provided REST endpoints (FR-33..FR-35).

Every call maps to a typed outcome; no exception ever propagates to the
caller.  Requests/responses pass through redaction before any logging, and
the lookup response is sealed into a :class:`SealedAccountRecord` here so raw
secrets never travel further than this module.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional, Protocol, Union

import requests

from .sealed_record import SealedAccountRecord

DEFAULT_BASE_URL = "https://se-payment-verification-api.service.external.usea2.aws.prodigaltech.com"
_TIMEOUT = (10, 10)  # connect, read (FR-33)

# -- typed outcomes -----------------------------------------------------------


@dataclass(frozen=True)
class LookupSuccess:
    record: SealedAccountRecord


@dataclass(frozen=True)
class LookupNotFound:
    pass


@dataclass(frozen=True)
class PaymentSuccess:
    transaction_id: str


@dataclass(frozen=True)
class PaymentDeclined:
    error_code: str  # invalid_amount | insufficient_balance | invalid_card | invalid_cvv | invalid_expiry (unknown codes map here too)


@dataclass(frozen=True)
class TransportFailure:
    """Timeouts, 5xx, connection errors, malformed JSON, unexpected statuses."""

    kind: str


LookupOutcome = Union[LookupSuccess, LookupNotFound, TransportFailure]
PaymentOutcome = Union[PaymentSuccess, PaymentDeclined, TransportFailure]

#: Harness hook (FR-41): (endpoint, redacted_payload, outcome_summary) -> None
CallRecorder = Callable[[str, dict, str], None]


class PaymentAPI(Protocol):
    """Interface consumed by the agent; implemented by HTTP client and the
    eval-harness mock."""

    def lookup_account(self, account_id: str) -> LookupOutcome: ...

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
    ) -> PaymentOutcome: ...


class HttpPaymentAPI:
    def __init__(
        self,
        base_url: Optional[str] = None,
        session: Optional[requests.Session] = None,
        recorder: Optional[CallRecorder] = None,
    ) -> None:
        self._base_url = (base_url or os.environ.get("PAYMENT_API_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self._session = session or requests.Session()
        self._recorder = recorder

    # -- internals -------------------------------------------------------------

    def _post(self, path: str, payload: dict) -> Union[tuple, TransportFailure]:
        """POST JSON; return (status_code, parsed_body) or TransportFailure."""
        try:
            response = self._session.post(f"{self._base_url}{path}", json=payload, timeout=_TIMEOUT)
        except requests.Timeout:
            return TransportFailure("timeout")
        except requests.RequestException:
            return TransportFailure("connection_error")
        if response.status_code >= 500:
            return TransportFailure(f"server_error_{response.status_code}")
        try:
            body = response.json()
            if not isinstance(body, dict):
                return TransportFailure("malformed_json")
        except (json.JSONDecodeError, ValueError):
            return TransportFailure("malformed_json")
        return response.status_code, body

    def _record(self, endpoint: str, redacted_payload: dict, outcome: str) -> None:
        if self._recorder is not None:
            self._recorder(endpoint, redacted_payload, outcome)

    # -- lookup (SRD 3.2) --------------------------------------------------------

    def lookup_account(self, account_id: str) -> LookupOutcome:
        result = self._post("/api/lookup-account", {"account_id": account_id})
        if isinstance(result, TransportFailure):
            self._record("lookup-account", {"account_id": account_id}, f"transport:{result.kind}")
            return result
        status, body = result
        if status == 200:
            try:
                record = SealedAccountRecord(
                    account_id=str(body["account_id"]),
                    full_name=str(body["full_name"]),
                    dob=str(body["dob"]),
                    aadhaar_last4=str(body["aadhaar_last4"]),
                    pincode=str(body["pincode"]),
                    balance=Decimal(str(body["balance"])),
                )
            except (KeyError, InvalidOperation, TypeError):
                self._record("lookup-account", {"account_id": account_id}, "transport:bad_schema")
                return TransportFailure("bad_schema")
            self._record("lookup-account", {"account_id": account_id}, "success")
            return LookupSuccess(record)
        if status == 404 or body.get("error_code") == "account_not_found":
            self._record("lookup-account", {"account_id": account_id}, "account_not_found")
            return LookupNotFound()
        self._record("lookup-account", {"account_id": account_id}, f"transport:unexpected_{status}")
        return TransportFailure(f"unexpected_status_{status}")

    # -- payment (SRD 3.3) ---------------------------------------------------------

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
        payload = {
            "account_id": account_id,
            "amount": float(amount.quantize(Decimal("0.01"))),
            "payment_method": {
                "type": "card",
                "card": {
                    "cardholder_name": cardholder_name,
                    "card_number": card_number,
                    "cvv": cvv,
                    "expiry_month": int(expiry_month),
                    "expiry_year": int(expiry_year),
                },
            },
        }
        redacted = {
            "account_id": account_id,
            "amount": payload["amount"],
            "card_last4": card_number[-4:],
            "expiry": f"{expiry_month:02d}/{expiry_year}",
        }
        result = self._post("/api/process-payment", payload)
        if isinstance(result, TransportFailure):
            self._record("process-payment", redacted, f"transport:{result.kind}")
            return result
        status, body = result
        if status == 200 and body.get("success") is True and body.get("transaction_id"):
            self._record("process-payment", redacted, "success")
            return PaymentSuccess(str(body["transaction_id"]))
        error_code = str(body.get("error_code") or "")
        if error_code:
            self._record("process-payment", redacted, f"declined:{error_code}")
            return PaymentDeclined(error_code)
        self._record("process-payment", redacted, f"transport:unexpected_{status}")
        return TransportFailure(f"unexpected_status_{status}")
