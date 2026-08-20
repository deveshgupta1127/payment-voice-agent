"""Reply-writer behavior: mode selection, fallback safety, prompt hygiene."""
from datetime import date
from decimal import Decimal

from agent import Agent
from backend.core.extraction import RuleBasedExtractor
from backend.core.reply_writer import ReplyUnavailable, build_default_reply_writer
from evals.mock_api import MockPaymentAPI


def make_agent():
    return Agent(api=MockPaymentAPI(), extractor=RuleBasedExtractor(), clock=lambda: date(2026, 8, 13))


def test_template_mode_disables_the_writer(monkeypatch):
    monkeypatch.setenv("REPLY_STYLE", "template")
    assert build_default_reply_writer() is None


def test_llm_mode_requires_a_key(monkeypatch):
    monkeypatch.setenv("REPLY_STYLE", "llm")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert build_default_reply_writer() is None  # degrades to verbatim skeletons


class FailingWriter:
    """Simulates an LLM outage mid-conversation."""

    def rewrite(self, skeleton, language, state):
        raise ReplyUnavailable("simulated outage")


def test_rewrite_failure_falls_back_to_skeleton():
    agent = make_agent()
    agent._reply_writer = FailingWriter()
    reply = agent.next("Hi")["message"]
    assert "account ID" in reply  # deterministic skeleton shipped


def test_aside_marker_never_reaches_the_user_on_fallback():
    """An aside turn's skeleton is an internal directive (ASIDE_REQUEST); if
    the rewrite fails, the plain decline must ship instead of the marker."""
    agent = make_agent()
    agent.next("Hi")
    agent.next("ACC1001")
    agent.next("yes")
    agent._reply_writer = FailingWriter()
    reply = agent.next("do you like cricket by the way?")["message"]
    assert "ASIDE_REQUEST" not in reply
    assert "full name" in reply  # steers back to the flow


def test_reply_prompt_is_static_and_recordless():
    from backend.core.reply_writer import REPLY_SYSTEM_PROMPT
    from evals.mock_api import SAMPLE_ACCOUNTS

    for data in SAMPLE_ACCOUNTS.values():
        for secret in (data["full_name"], data["dob"], data["aadhaar_last4"], data["pincode"]):
            assert secret not in REPLY_SYSTEM_PROMPT
