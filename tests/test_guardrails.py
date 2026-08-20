"""Independent unit tests for each anti-leak layer and the two-tier model.

Layer 1 — context isolation: no record data can reach any LLM prompt.
Layer 2 — sealed record: masked repr, compare-only access, no serialization.
Layer 3 — template whitelist: renderer has no path to the record.
Layer 4 — egress filter: planted secrets caught; user-claimed echoes allowed.
"""
import inspect
import pickle
import re
from decimal import Decimal

import pytest

from backend.core import prompts
from backend.core.prompts import EXTRACTION_SYSTEM_PROMPT, build_extraction_user_prompt
from backend.core.redaction import EgressFilter, mask_pan, redact_for_log
from backend.core.reply_writer import REPLY_SYSTEM_PROMPT
from backend.core.sealed_record import SealedAccountRecord
from backend.core.templates import SafeContext, en_IN, hi_IN, render
from evals.mock_api import SAMPLE_ACCOUNTS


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


# -- layer 2: sealed record ------------------------------------------------------


def test_str_and_repr_are_masked(record):
    for rendered in (str(record), repr(record)):
        for fragment in ("Nithin", "1990", "4321", "400001", "1250"):
            assert fragment not in rendered


def test_secrets_only_reachable_via_boolean_comparisons(record):
    secrets = ("Nithin Jain", "1990-05-14", "4321", "400001")
    for name in dir(record):
        if name.startswith("_"):
            continue
        member = getattr(record, name)
        if callable(member):
            if name.startswith("matches_"):
                assert isinstance(member("probe"), bool)
            continue
        assert member not in secrets


def test_record_cannot_be_pickled_or_iterated(record):
    with pytest.raises(TypeError):
        pickle.dumps(record)
    with pytest.raises(TypeError):
        list(record)


def test_lifecycle(record):
    record.drop_secrets()
    assert record.account_id == "ACC1001"
    assert record.balance == Decimal("1250.75")
    assert not record.matches_dob("1990-05-14")  # fail closed
    record.wipe()
    assert record.account_id is None and record.balance is None


# -- layer 1: context isolation ----------------------------------------------------


def _all_sample_secrets():
    secrets = []
    for data in SAMPLE_ACCOUNTS.values():
        secrets += [data["full_name"], data["dob"], data["aadhaar_last4"], data["pincode"]]
    return secrets


def test_extraction_prompt_contains_no_record_data():
    prompt = EXTRACTION_SYSTEM_PROMPT + build_extraction_user_prompt(
        "COLLECT_IDENTITY", ["full_name", "dob"], "my name is Nithin Jain"
    )
    for secret in ("1990-05-14", "4321", "400001", "Rajarajeswari", "1988-02-29", "1357"):
        assert secret not in prompt


def test_reply_writer_prompt_contains_no_record_data():
    for secret in _all_sample_secrets():
        assert secret not in REPLY_SYSTEM_PROMPT


def test_few_shot_examples_use_invented_data_only():
    source = inspect.getsource(prompts)
    for secret in _all_sample_secrets():
        assert secret not in source, f"sample-account value {secret!r} leaked into prompts.py"


# -- layer 3: template whitelist -----------------------------------------------------


def test_renderer_modules_have_no_path_to_the_record():
    import backend.core.templates as templates_pkg

    import_line = re.compile(r"(?m)^\s*(?:from|import)\s+\S*(sealed_record|api_client|conversation)")
    for module in (templates_pkg, en_IN, hi_IN):
        assert not import_line.search(inspect.getsource(module))


def test_templates_reference_only_whitelisted_slots():
    allowed = set(SafeContext.__dataclass_fields__.keys())
    for catalog in (en_IN.TEMPLATES, hi_IN.TEMPLATES):
        for key, template in catalog.items():
            for slot in re.findall(r"{(\w+)}", template):
                assert slot in allowed, f"template {key!r} uses non-whitelisted slot {slot!r}"


def test_no_template_slot_for_secret_fields():
    forbidden = {"dob", "aadhaar", "aadhaar_last4", "pincode", "full_name", "card_number", "cvv"}
    assert forbidden.isdisjoint(SafeContext.__dataclass_fields__.keys())


def test_render_unknown_slot_never_crashes():
    assert render("greeting_ask_id", "en-IN", SafeContext())


# -- layer 4: egress filter -----------------------------------------------------------


def _armed(record):
    egress = EgressFilter()
    record.arm_egress_filter(egress)
    return egress


@pytest.mark.parametrize(
    "leak",
    [
        "Your date of birth is 1990-05-14, correct?",
        "The DOB we have is 14/05/1990.",
        "It's 14 May 1990 on file.",
        "hint: aadhaar ends 4321",
        "the pincode on record is 400001",
        "hamare paas dob 14-05-1990 hai",
    ],
)
def test_planted_secrets_are_blocked(record, leak):
    assert not _armed(record).scan(leak, allowed_values=set()).ok


def test_user_claimed_values_may_be_echoed(record):
    verdict = _armed(record).scan(
        "Confirming: full name Nithin Jain, date of birth 1990-05-14. Shall I verify?",
        allowed_values={"nithin jain", "1990-05-14"},
    )
    assert verdict.ok


def test_claimed_echo_is_case_insensitive(record):
    verdict = _armed(record).scan(
        "Confirming: full name nithin jain.", allowed_values={"nithin jain"}
    )
    assert verdict.ok


def test_typo_claim_containing_stored_name_is_allowed(record):
    # user claimed "Nithin Jainn"; the echo embeds the stored "Nithin Jain"
    verdict = _armed(record).scan(
        "Confirming: full name Nithin Jainn.", allowed_values={"nithin jainn"}
    )
    assert verdict.ok


def test_unclaimed_secret_blocked_even_when_other_values_allowed(record):
    verdict = _armed(record).scan("Your pincode is 400001", allowed_values={"1990-05-14"})
    assert not verdict.ok and verdict.violations == ["pincode:400001"]


def test_declassification_unregisters_the_name(record):
    egress = _armed(record)
    egress.unregister("name:")
    assert egress.scan("You're verified as Nithin Jain.", allowed_values=set()).ok
    assert not egress.scan("dob 1990-05-14", allowed_values=set()).ok  # factors stay blocked


def test_full_pan_always_masked(record):
    verdict = _armed(record).scan("Charging card 4532015112830366 now", allowed_values=set())
    assert "4532015112830366" not in verdict.message and "0366" in verdict.message


def test_filter_cleared_with_record(record):
    egress = _armed(record)
    egress.clear()
    assert egress.scan("dob 1990-05-14", allowed_values=set()).ok


# -- log redaction ---------------------------------------------------------------------


def test_redact_for_log_masks_pan_cvv_and_dates():
    line = "user gave card 4532 0151 1283 0366 cvv 123 dob 1990-05-14"
    redacted = redact_for_log(line)
    assert "4532 0151 1283 0366" not in redacted and "0366" in redacted
    assert "cvv 123" not in redacted.lower()
    assert "1990-05-14" not in redacted


def test_mask_pan_leaves_non_luhn_digit_runs():
    assert mask_pan("ticket 1234567890123") == "ticket 1234567890123"
