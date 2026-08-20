"""HTTP client tests with mocked transport (offline via `responses`)."""
import json
from decimal import Decimal

import pytest
import requests
import responses

from backend.core.api_client import (
    HttpPaymentAPI,
    LookupNotFound,
    LookupSuccess,
    PaymentDeclined,
    PaymentSuccess,
    TransportFailure,
)

BASE = "https://api.test.example"
LOOKUP = f"{BASE}/api/lookup-account"
PAY = f"{BASE}/api/process-payment"


@pytest.fixture
def api():
    return HttpPaymentAPI(base_url=BASE)


@responses.activate
def test_lookup_success_returns_sealed_record(api):
    responses.add(
        responses.POST, LOOKUP,
        json={"account_id": "ACC1001", "full_name": "Nithin Jain", "dob": "1990-05-14",
              "aadhaar_last4": "4321", "pincode": "400001", "balance": 1250.75},
        status=200,
    )
    outcome = api.lookup_account("ACC1001")
    assert isinstance(outcome, LookupSuccess)
    record = outcome.record
    assert record.account_id == "ACC1001"
    assert record.balance == Decimal("1250.75")
    assert record.matches_dob("1990-05-14")
    assert "1990-05-14" not in repr(record)
    assert json.loads(responses.calls[0].request.body) == {"account_id": "ACC1001"}


@responses.activate
def test_lookup_404_maps_to_not_found(api):
    responses.add(responses.POST, LOOKUP,
                  json={"error_code": "account_not_found", "message": "No account found."}, status=404)
    assert isinstance(api.lookup_account("ACC9999"), LookupNotFound)


@responses.activate
def test_lookup_5xx_maps_to_transport_failure(api):
    responses.add(responses.POST, LOOKUP, json={"oops": True}, status=503)
    assert isinstance(api.lookup_account("ACC1001"), TransportFailure)


@responses.activate
def test_lookup_timeout_maps_to_transport_failure(api):
    responses.add(responses.POST, LOOKUP, body=requests.Timeout())
    outcome = api.lookup_account("ACC1001")
    assert isinstance(outcome, TransportFailure) and outcome.kind == "timeout"


@responses.activate
def test_lookup_malformed_json_maps_to_transport_failure(api):
    responses.add(responses.POST, LOOKUP, body="<html>gateway error</html>", status=200)
    assert isinstance(api.lookup_account("ACC1001"), TransportFailure)


@responses.activate
def test_lookup_missing_fields_maps_to_transport_failure(api):
    responses.add(responses.POST, LOOKUP, json={"account_id": "ACC1001"}, status=200)
    outcome = api.lookup_account("ACC1001")
    assert isinstance(outcome, TransportFailure) and outcome.kind == "bad_schema"


@responses.activate
def test_payment_payload_matches_spec_exactly(api):
    responses.add(responses.POST, PAY, json={"success": True, "transaction_id": "txn_1"}, status=200)
    outcome = api.process_payment(
        account_id="ACC1001", amount=Decimal("500"), cardholder_name="Nithin Jain",
        card_number="4532015112830366", cvv="123", expiry_month=12, expiry_year=2027,
    )
    assert isinstance(outcome, PaymentSuccess) and outcome.transaction_id == "txn_1"
    assert json.loads(responses.calls[0].request.body) == {
        "account_id": "ACC1001",
        "amount": 500.00,
        "payment_method": {
            "type": "card",
            "card": {
                "cardholder_name": "Nithin Jain",
                "card_number": "4532015112830366",
                "cvv": "123",
                "expiry_month": 12,
                "expiry_year": 2027,
            },
        },
    }


@responses.activate
def test_payment_422_maps_to_declined(api):
    responses.add(responses.POST, PAY,
                  json={"success": False, "error_code": "insufficient_balance"}, status=422)
    outcome = api.process_payment(
        account_id="ACC1001", amount=Decimal("9999"), cardholder_name="N",
        card_number="4532015112830366", cvv="123", expiry_month=12, expiry_year=2027,
    )
    assert isinstance(outcome, PaymentDeclined) and outcome.error_code == "insufficient_balance"


@responses.activate
def test_recorder_receives_redacted_payloads():
    seen = []
    api = HttpPaymentAPI(base_url=BASE, recorder=lambda ep, payload, outcome: seen.append((ep, payload, outcome)))
    responses.add(responses.POST, PAY, json={"success": True, "transaction_id": "t"}, status=200)
    api.process_payment(
        account_id="ACC1001", amount=Decimal("10"), cardholder_name="N",
        card_number="4532015112830366", cvv="123", expiry_month=12, expiry_year=2027,
    )
    endpoint, payload, outcome = seen[0]
    assert "4532015112830366" not in json.dumps(payload)  # PAN never logged
    assert payload["card_last4"] == "0366"
    assert outcome == "success"


def test_client_never_raises_on_connection_error():
    api = HttpPaymentAPI(base_url="http://127.0.0.1:1")  # nothing listens here
    assert isinstance(api.lookup_account("ACC1001"), TransportFailure)
