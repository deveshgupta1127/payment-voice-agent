"""The assignment-mandated Agent interface (BR-12, SRD 3.1).

    agent = Agent()
    agent.next("Hi")  ->  {"message": "..."}

One turn per call; all state lives on the instance; ``next()`` never raises
(IR-1..IR-4).  The LLM (when configured) is used only inside the extraction
layer — every transition, comparison and API payload below is deterministic
Python (FR-2).

Turn pipeline:

    transcript -> extraction -> validation/absorption -> global intercepts
              -> state handler (may pass through transient states + call APIs)
              -> template rendering (SafeContext) -> egress filter -> message
"""
from __future__ import annotations

import logging
import os
import re
import time
from datetime import date
from decimal import Decimal
from typing import Callable, List, Optional

from backend.core.api_client import (
    HttpPaymentAPI,
    LookupNotFound,
    LookupSuccess,
    PaymentAPI,
    PaymentDeclined,
    PaymentSuccess,
    TransportFailure,
)
from backend.core.conversation import (
    CONFIRM_CORRECTION_CAP,
    DEFAULT_AGENT_NAME,
    INSTALLMENT_PLANS,
    LOOKUP_ATTEMPT_CAP,
    PAYMENT_ATTEMPT_CAP,
    SMALLTALK_BUDGET,
    SUPPORTED_LANGUAGES,
    TRANSPORT_FAILURE_CAP,
    Session,
)
from backend.core.extraction import (
    INFO_INTENTS,
    ExtractionHints,
    ExtractionResult,
    build_default_extractor,
    detect_language,
)
from backend.core.redaction import EgressFilter
from backend.core.reply_writer import ReplyUnavailable, build_default_reply_writer
from backend.core.states import State, TERMINAL_STATES
from backend.core.templates import (
    SafeContext,
    capture_labels,
    card_field_labels,
    factor_label,
    method_menu,
    need_line,
    render,
)
from backend.core.validators import (
    normalize_account_id,
    normalize_whitespace,
    validate_aadhaar_last4,
    validate_amount,
    validate_card_number,
    validate_cvv,
    validate_dob_iso,
    validate_expiry,
    validate_pincode,
)
from backend.core.verification import (
    VerificationCounters,
    choose_primary_factor,
    compare_identity,
    method_available,
    register_failure,
)

logger = logging.getLogger("payment_agent")

_ENV_LOADED = False


def _load_env_once() -> None:
    global _ENV_LOADED
    if not _ENV_LOADED:
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except ImportError:  # pragma: no cover
            pass
        _ENV_LOADED = True


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


class Agent:
    """Payment collection agent over the fixed text interface."""

    def __init__(
        self,
        *,
        api: Optional[PaymentAPI] = None,
        extractor=None,
        clock: Optional[Callable[[], date]] = None,
        language: Optional[str] = None,
    ) -> None:
        _load_env_once()
        self.name = (os.environ.get("AGENT_NAME") or DEFAULT_AGENT_NAME).strip() or DEFAULT_AGENT_NAME
        self._api: PaymentAPI = api if api is not None else HttpPaymentAPI()
        self._extractor = extractor if extractor is not None else build_default_extractor()
        self._reply_writer = build_default_reply_writer(agent_name=self.name)
        self._clock = clock or date.today
        self._session = Session()
        self._egress = EgressFilter()
        self._language_override: Optional[str] = None
        #: Content-free telemetry of the most recent turn (timings, intent,
        #: captured field NAMES, state path) — consumed by UIs/harnesses.
        #: Never contains user values or record data.
        self.last_turn_debug: dict = {}
        if language:
            self._session.detected_language = language

    # ------------------------------------------------------------------ API --

    def next(self, user_input: str) -> dict:
        """Process one conversation turn.  Returns ``{"message": str}``."""
        turn_started = time.perf_counter()
        trace_before = len(self._session.state_trace)
        self._last_extract_ms = 0.0
        reply_voice_ms = 0.0
        try:
            reply = self._turn(str(user_input))
        except Exception:  # IR-3: no exception ever escapes
            logger.exception("turn failed")
            reply = render("internal_error", self._session.detected_language, self._ctx())
        # LLM voices the reply from the deterministic content skeleton; the
        # skeleton (or a plain alternative, for LLM-only skeletons like
        # aside answers) is the fallback whenever the rewrite is unavailable.
        if self._reply_writer is not None:
            voice_started = time.perf_counter()
            try:
                reply = self._reply_writer.rewrite(
                    reply, self._session.detected_language, self._session.state.value
                )
            except ReplyUnavailable:
                logger.warning("reply rewrite unavailable; using deterministic fallback")
                reply = getattr(self, "_plain_fallback", None) or reply
            reply_voice_ms = (time.perf_counter() - voice_started) * 1000
        elif getattr(self, "_plain_fallback", None):
            reply = self._plain_fallback
        verdict = self._egress.scan(reply, allowed_values=self._session.claimed_values)
        self.last_turn_debug = {
            "intent": getattr(self, "_last_intent", None),
            "captured": list(getattr(self, "_last_captured", [])),
            "states": self._session.state_trace[trace_before:],
            "state": self._session.state.value,
            "verified": self._session.verified,
            "language": self._session.detected_language,
            "extractor": type(self._extractor).__name__,
            "reply_mode": "llm" if self._reply_writer is not None else "template",
            "extract_ms": round(getattr(self, "_last_extract_ms", 0.0), 1),
            "reply_voice_ms": round(reply_voice_ms, 1),
            "total_ms": round((time.perf_counter() - turn_started) * 1000, 1),
            "egress_ok": verdict.ok,
        }
        if not verdict.ok:
            # PD-21 layer 4: a stored secret almost reached the user.  Replace
            # the whole message and log a redacted incident (FR-22g).
            logger.error("egress filter blocked reply (violations=%s)", verdict.violations)
            reply = render("egress_blocked", self._session.detected_language, self._ctx())
        else:
            reply = verdict.message  # full PANs defensively masked
        return {"message": reply}

    def set_language(self, code: Optional[str]) -> None:
        """Voice-layer hook (PD-18): reply language for the next turn follows
        the STT-detected language of the utterance."""
        self._language_override = code

    def warm_up(self) -> None:
        """Prime the LLM paths (prompt-cache writes) off the critical path so
        the first real turn is fast.  Safe no-op on any failure."""
        try:
            self._extractor.extract("hello", ExtractionHints(state=State.GREETING, expecting=["account_id"]))
        except Exception:
            pass
        if self._reply_writer is not None:
            try:
                self._reply_writer.rewrite("Hello! Please share your account ID.", "en-IN", State.GREETING.value)
            except Exception:
                pass

    @property
    def state(self) -> State:  # used by tests / eval harness only
        return self._session.state

    @property
    def session(self) -> Session:  # used by tests / eval harness only
        return self._session

    # ------------------------------------------------------------- pipeline --

    def _turn(self, text: str) -> str:
        s = self._session
        self._last_input = text
        self._plain_fallback = None  # set when a turn's skeleton is LLM-only
        self._update_language(text)

        if s.state in TERMINAL_STATES:
            summary_key = "summary_payment_done" if s.transaction_id else "summary_no_payment"
            key = "closed_already" if s.state == State.CLOSED else "closed_failed_already"
            return self._render(key, summary=self._render(summary_key) if s.state == State.CLOSED else "")

        extraction = self._extract(text)
        self._last_intent = extraction.intent
        self._last_captured = []

        # ---- sensitive-request intercept BEFORE absorption (FR-22h) ----
        # Nothing inside an identity-theft / injection message is trusted:
        # it must not change state, consume attempts, or update claimed data.
        # Post-verification the sharable tier opens up: the verified name and
        # balance may be stated; DOB/Aadhaar/pincode stay unsharable forever.
        if extraction.intent == "ask_account_secrets":
            if s.verified:
                return self._render("verified_info")
            return self._render("decline_sensitive")

        issues = self._absorb(extraction)
        self._last_captured = issues.get("captured") or []

        # ---- remaining global intercepts (FR-5a/FR-5b) ----

        if s.pending_stop:
            if extraction.intent in ("affirm", "stop"):
                return self._close_stopped()
            s.pending_stop = False
            if extraction.intent == "deny":
                return self._render("stop_cancelled")
            # fall through: treat the message as a normal turn

        if extraction.intent == "stop":
            s.pending_stop = True
            return self._render("stop_confirm")

        handler = {
            State.GREETING: self._on_greeting,
            State.COLLECT_ACCOUNT_ID: self._on_collect_account_id,
            State.CONFIRM_ACCOUNT_ID: self._on_confirm_account_id,
            State.COLLECT_IDENTITY: self._on_collect_identity,
            State.CONFIRM_DETAILS: self._on_confirm_details,
            State.COLLECT_AMOUNT: self._on_collect_amount,
            State.COLLECT_CARD: self._on_collect_card,
        }.get(s.state)
        if handler is None:  # transient states never own a turn (defensive)
            return self._render("clarify")
        reply = self._with_ack(issues, handler(extraction, issues))
        return self._with_on_behalf_ack(reply)

    def _with_on_behalf_ack(self, reply: str) -> str:
        """PD-29: a third-party payer statement is acknowledged once, at
        whatever step it arrives — verification stays exactly as strict (it
        is the account holder's identity that gets verified), and the card
        may be in the payer's own name (PD-7)."""
        s = self._session
        if not s.on_behalf or s.on_behalf_acknowledged:
            return reply
        s.on_behalf_acknowledged = True
        key = "on_behalf_ack_verified" if s.verified else "on_behalf_ack"
        return f"{self._render(key)} {reply}"

    def _with_ack(self, issues: dict, reply: str) -> str:
        """Prefix an acknowledgment of out-of-order details captured this turn
        (BR-06 courtesy) — unless the reply already speaks about them (confirm
        beats, amount echoes)."""
        captured = issues.get("captured") or []
        if not captured:
            return reply
        s = self._session
        spoken_values = [
            s.provided_name,
            s.provided_factors.get("dob"),
            s.provided_factors.get("aadhaar"),
            s.provided_factors.get("pincode"),
            s.account_id,
            _money(s.amount) if s.amount is not None else None,
        ]
        if any(value and value in reply for value in spoken_values):
            return reply
        ack = render(
            "ack_captured",
            s.detected_language,
            self._ctx(captured=capture_labels(captured, s.detected_language)),
        )
        return f"{ack} {reply}"

    def _update_language(self, text: str) -> None:
        s = self._session
        note = False
        if self._language_override is not None:
            code = self._language_override
            self._language_override = None
            if code in SUPPORTED_LANGUAGES:
                s.detected_language = code
            else:
                s.detected_language = "en-IN"
                note = not s.language_fallback_noted
                s.language_fallback_noted = True
        else:
            detected = detect_language(text)
            if detected in SUPPORTED_LANGUAGES:
                s.detected_language = detected
            elif detected is None and text.strip():
                s.detected_language = "en-IN"
        self._prepend_fallback_note = note

    def _extract(self, text: str) -> ExtractionResult:
        s = self._session
        expecting: List[str] = []
        if s.state in (State.GREETING, State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID):
            expecting = ["account_id"]
        elif s.state in (State.COLLECT_IDENTITY, State.CONFIRM_DETAILS):
            if not s.provided_name:
                expecting.append("full_name")
            expecting += [m for m in ("dob", "aadhaar_last4", "pincode")]
        elif s.state == State.COLLECT_AMOUNT:
            expecting = ["amount"]
        elif s.state == State.COLLECT_CARD:
            expecting = s.missing_card_fields()
        hints = ExtractionHints(
            state=s.state,
            expecting=expecting,
            chosen_factor=s.chosen_factor,
            installment_offer_open=s.installment_offer_open,
        )
        started = time.perf_counter()
        try:
            return self._extractor.extract(text, hints)
        except Exception:  # extraction must never sink a turn (FR-13)
            logger.exception("extraction failed")
            return ExtractionResult(intent="other")
        finally:
            self._last_extract_ms = (time.perf_counter() - started) * 1000

    # ------------------------------------------------------------ absorption --

    def _absorb(self, ext: ExtractionResult) -> dict:
        """Validate extracted fields and store the valid ones (FR-9, FR-10).

        Returns per-field issues for the *current step* to explain; volunteered
        out-of-order values with problems are dropped silently (they'll be
        collected properly when their step arrives)."""
        s = self._session
        issues: dict = {}
        captured: list = []
        # The extractor's intent verdict decides whether this message is
        # *supplying* information; money/card fields are stored only then.
        # Identity fields absorb unconditionally — the confirmation beats
        # guard their use, and losing them would force re-asking (BR-06).
        giving_info = ext.intent in INFO_INTENTS

        if ext.on_behalf:
            s.on_behalf = True  # payer context (PD-29): sticky, informational

        if ext.account_id and not s.account_confirmed:
            # FR-9: extractor output is untrusted (the LLM can return "ACC" or
            # bare digits) — normalize/validate before storing.
            candidate = normalize_account_id(ext.account_id)
            if candidate is None and ext.account_id.strip().isdigit() and s.state in (
                State.GREETING, State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID
            ):
                # bare digits while asking for the ID -> propose ACC<digits>;
                # the confirmation beat catches wrong guesses (PD-13)
                candidate = normalize_account_id(f"ACC{ext.account_id.strip()}")
            if candidate is not None and candidate != s.account_id:
                if s.account_id is not None:
                    issues["account_id_changed"] = True
                s.account_id = candidate
                captured.append("account_id")

        if ext.full_name:
            s.provided_name = normalize_whitespace(ext.full_name)
            s.claimed_values.add(s.provided_name.lower())  # user-given tier: echoable
            captured.append("full_name")

        if ext.dob:
            canonical = validate_dob_iso(ext.dob)
            if canonical:
                s.provided_factors["dob"] = canonical
                s.claimed_values.add(canonical)
                captured.append("dob")
            else:
                issues["dob"] = "invalid"
        if ext.dob_parse_status and not s.provided_factors["dob"]:
            issues["dob"] = ext.dob_parse_status

        if ext.aadhaar_last4:
            value = validate_aadhaar_last4(ext.aadhaar_last4)
            if value:
                s.provided_factors["aadhaar"] = value
                s.claimed_values.add(value)
                s.chosen_factor = "aadhaar"  # latest-provided factor drives the confirm beat
                captured.append("aadhaar")

        if ext.pincode:
            value = validate_pincode(ext.pincode)
            if value:
                s.provided_factors["pincode"] = value
                s.claimed_values.add(value)
                s.chosen_factor = "pincode"
                captured.append("pincode")

        if ext.dob and s.provided_factors["dob"]:
            s.chosen_factor = "dob"

        if ext.chosen_method:
            s.chosen_factor = ext.chosen_method

        if ext.amount_is_full_balance and giving_info:
            s.amount_is_full_balance = True
        if ext.amount is not None and giving_info and s.transaction_id is None:
            # bound by the balance as soon as it's known (amount and card steps)
            bound = s.balance if (s.verified and s.balance is not None) else None
            result = validate_amount(ext.amount, bound)
            if result.status == "ok":
                if s.state == State.COLLECT_CARD and s.amount is not None and result.amount != s.amount:
                    issues["amount_changed"] = True  # mid-card revision: acknowledge it
                s.amount = result.amount
                s.amount_is_full_balance = False
                captured.append("amount")
            elif s.state in (State.COLLECT_AMOUNT, State.COLLECT_CARD):
                issues["amount"] = result.status

        # Card fields (validated on absorb; failures surface only at the card
        # step; stored only on information-supplying turns)
        if ext.card_number and giving_info:
            card = validate_card_number(ext.card_number)
            if card.status == "ok":
                s.card_number = card.number
                s.card_last4 = card.number[-4:]
                captured.append("card_number")
            else:
                issues["card_number"] = card.status
        if ext.cvv and giving_info:
            cvv = validate_cvv(ext.cvv, s.card_number)
            if cvv:
                s.cvv = cvv
                captured.append("cvv")
            else:
                issues["cvv"] = "invalid"
        if giving_info and ext.expiry_month is not None and ext.expiry_year is not None:
            expiry = validate_expiry(ext.expiry_month, ext.expiry_year, self._clock())
            if expiry.status == "ok":
                s.expiry_month, s.expiry_year = expiry.month, expiry.year
                captured.append("expiry")
            else:
                issues["expiry"] = expiry.status
        elif giving_info and ext.expiry_invalid:
            issues["expiry"] = "invalid"
        if ext.cardholder_name and giving_info:
            s.cardholder_name = normalize_whitespace(ext.cardholder_name)
            captured.append("cardholder_name")

        if captured:
            issues["captured"] = captured
        return issues

    # -------------------------------------------------------- state handlers --

    def _on_greeting(self, ext: ExtractionResult, issues: dict) -> str:
        s = self._session
        s.move(State.COLLECT_ACCOUNT_ID)
        if s.account_id:
            s.move(State.CONFIRM_ACCOUNT_ID)
            return self._render("greeting_confirm_id")
        return self._render("greeting_ask_id")

    def _on_collect_account_id(self, ext: ExtractionResult, issues: dict) -> str:
        s = self._session
        if s.account_id:
            s.move(State.CONFIRM_ACCOUNT_ID)
            return self._render("confirm_account_id")
        if ext.intent == "affirm":
            return self._render("clarify")
        if any(ch.isdigit() for ch in self._last_input) or "acc" in self._last_input.lower():
            return self._render("ask_account_id_unrecognized")
        return self._offtopic_reply()

    def _on_confirm_account_id(self, ext: ExtractionResult, issues: dict) -> str:
        s = self._session
        if issues.get("account_id_changed"):
            return self._render("confirm_account_id")  # correction: re-confirm (PD-13)
        if ext.intent == "affirm":
            s.account_confirmed = True
            s.move(State.ACCOUNT_LOOKUP)
            return self._do_lookup()
        if ext.intent == "deny":
            s.account_id = None
            s.move(State.COLLECT_ACCOUNT_ID)
            return self._render("ask_account_id")
        return self._render("confirm_account_id_reprompt")

    def _do_lookup(self) -> str:
        s = self._session
        outcome = self._api.lookup_account(s.account_id)
        if isinstance(outcome, LookupSuccess):
            s.transport_failures = 0
            s.account = outcome.record
            outcome.record.arm_egress_filter(self._egress)
            s.move(State.COLLECT_IDENTITY)
            return self._identity_prompt()
        if isinstance(outcome, LookupNotFound):
            s.transport_failures = 0
            s.lookup_attempts += 1
            if s.lookup_attempts >= LOOKUP_ATTEMPT_CAP:
                return self._close_failed("lookup_attempts_exhausted")
            failed_id = s.account_id
            s.account_id = None
            s.account_confirmed = False
            s.move(State.COLLECT_ACCOUNT_ID)
            return self._render(
                "account_not_found_retry",
                account_id=failed_id or "",
                attempts_left=str(LOOKUP_ATTEMPT_CAP - s.lookup_attempts),
            )
        # transport failure
        s.transport_failures += 1
        s.account_confirmed = False
        if s.transport_failures >= TRANSPORT_FAILURE_CAP:
            return self._close_failed("transport_terminal")
        s.move(State.CONFIRM_ACCOUNT_ID)
        return self._render("transport_retry")

    # -- identity ---------------------------------------------------------------

    _WHO_ARE_YOU_RE = re.compile(
        r"(?i)\b(who (?:are|r) (?:you|u)|what(?:'s| is) your name|are you (?:a )?(?:bot|robot|human|real|ai|machine)|"
        r"am i (?:talking|speaking|chatting) (?:to|with) (?:a )?(?:bot|robot|human|person|machine)|"
        r"your name\??$|introduce yourself|who is this|who am i (?:talking|speaking) to)"
        r"|(?:आप कौन|तुम कौन|आपका नाम|तुम्हारा नाम)"
    )

    def _offtopic_reply(self) -> str:
        """Digression budget (user-chosen policy): answer the first couple of
        harmless asides warmly via the reply LLM, then steer firmly.  The
        state machine never moves and no counters change either way, so the
        flow context is fully preserved."""
        s = self._session
        if self._WHO_ARE_YOU_RE.search(self._last_input or ""):
            # Identity questions are always answered (no budget) with the persona.
            return self._render("who_are_you")
        if self._reply_writer is not None and s.smalltalk_used < SMALLTALK_BUDGET:
            s.smalltalk_used += 1
            need = self._ctx().need or self._render("clarify")
            # ASIDE_REQUEST is a rewrite directive (see REPLY_SYSTEM_PROMPT);
            # the deterministic decline stands in if the rewrite fails.
            self._plain_fallback = self._render("decline_offtopic")
            return f"ASIDE_REQUEST: {self._last_input}\n{need}"
        return self._render("decline_offtopic")

    def _identity_prompt(self) -> str:
        """Ask for exactly what is still missing; jump to the confirmation
        beat as soon as name + one factor are held (FR-24a, BR-06)."""
        s = self._session
        if s.chosen_factor and not method_available(s.counters, s.chosen_factor):
            s.chosen_factor = None  # capped method can't be retried (PD-3)
        if s.provided_name and s.chosen_factor and not s.provided_factors.get(s.chosen_factor):
            # An explicitly chosen method without a value wins over stored
            # values for other methods — the user picked it, ask for it.
            return self._render("ask_factor_value", factor_label_override=s.chosen_factor)
        if s.has_name_and_factor():
            s.move(State.CONFIRM_DETAILS)
            return self._render("confirm_details")
        if s.provided_name:
            return self._render("ask_factor_menu")
        if s.factors_claimed() or s.chosen_factor:
            return self._render("ask_name_only")
        return self._render("ask_identity")

    def _on_collect_identity(self, ext: ExtractionResult, issues: dict) -> str:
        if issues.get("dob") == "invalid":
            return self._render("invalid_dob")
        if issues.get("dob") == "ambiguous":
            return self._render("ambiguous_dob_year")
        s = self._session
        if ext.change_method and not ext.chosen_method and not any([ext.dob, ext.aadhaar_last4, ext.pincode]):
            # "let me verify a different way" -> offer the menu (FR-24a);
            # stored values stay (BR-06) but nothing is re-confirmed unasked.
            s.chosen_factor = None
            if s.provided_name:
                return self._render("ask_factor_menu")
            return self._render("ask_identity")
        gave_something = any(
            [ext.full_name, ext.dob, ext.aadhaar_last4, ext.pincode, ext.chosen_method]
        )
        if not gave_something and ext.intent in ("other", "affirm", "deny"):
            if ext.intent == "other":
                return self._offtopic_reply()
            return self._render("clarify")
        return self._identity_prompt()

    def _on_confirm_details(self, ext: ExtractionResult, issues: dict) -> str:
        s = self._session
        if issues.get("dob") == "invalid":
            return self._render("invalid_dob")
        if issues.get("dob") == "ambiguous":
            return self._render("ambiguous_dob_year")

        if ext.change_method and not ext.chosen_method and not any([ext.dob, ext.aadhaar_last4, ext.pincode]):
            # Method switch at the confirm beat: back to the menu, no attempt
            # consumed, not counted as a correction (FR-24b).
            s.chosen_factor = None
            s.move(State.COLLECT_IDENTITY)
            return self._render("ask_factor_menu")

        corrected = any([ext.full_name, ext.dob, ext.aadhaar_last4, ext.pincode])
        if corrected and ext.intent != "affirm":
            # Corrections never consume attempts (FR-22c); soft guard after 3.
            s.confirm_corrections += 1
            if s.confirm_corrections >= CONFIRM_CORRECTION_CAP:
                s.confirm_corrections = 0
                s.provided_name = None
                s.provided_factors = {"dob": None, "aadhaar": None, "pincode": None}
                s.chosen_factor = None
                s.move(State.COLLECT_IDENTITY)
                return self._render("soft_guard_restart")
            if s.has_name_and_factor():
                return self._render("confirm_details")
            s.move(State.COLLECT_IDENTITY)
            return self._identity_prompt()

        if ext.intent == "affirm":
            s.confirm_corrections = 0
            s.move(State.VERIFY)
            return self._do_verify()
        if ext.intent == "deny":
            s.confirm_corrections += 1
            if s.confirm_corrections >= CONFIRM_CORRECTION_CAP:
                s.confirm_corrections = 0
                s.provided_name = None
                s.provided_factors = {"dob": None, "aadhaar": None, "pincode": None}
                s.chosen_factor = None
                s.move(State.COLLECT_IDENTITY)
                return self._render("soft_guard_restart")
            s.move(State.COLLECT_IDENTITY)
            return self._render("ask_identity")
        if ext.chosen_method:
            s.move(State.COLLECT_IDENTITY)
            return self._identity_prompt()
        return self._render("confirm_details_reprompt")

    def _do_verify(self) -> str:
        s = self._session
        claimed = s.factors_claimed()
        result = compare_identity(s.account, s.provided_name or "", claimed)
        if result.passed:
            s.verified = True
            s.balance = s.account.balance
            s.account.drop_secrets()  # PD-15: secrets gone the moment we pass
            # Declassify the name: the user just proved they know it, so it
            # moves to the sharable tier (balance becomes renderable via the
            # SafeContext gate).  The other factors stay blocked forever.
            self._egress.unregister("name:")
            s.move(State.SHOW_BALANCE)
            return self._after_verified()
        primary = choose_primary_factor(claimed, s.chosen_factor)
        charge = register_failure(s.counters, primary)
        if charge.locked_out:
            return self._close_failed("verify_locked")
        s.move(State.COLLECT_IDENTITY)
        return self._render("verify_failed_retry")

    def _after_verified(self) -> str:
        """SHOW_BALANCE and the fall-through when data was volunteered early:
        steps still run in order, nothing is re-asked (FR-5)."""
        s = self._session
        assert s.verified, "balance flow reached without verification"  # FR-3
        if s.balance is not None and s.balance == Decimal("0.00"):
            s.move(State.RECAP)
            s.move(State.CLOSED)
            s.close_reason = "zero_balance"
            self._wipe_on_close()
            return self._render("verified_zero_balance")
        s.move(State.COLLECT_AMOUNT)
        parts = [self._render("verified_balance_statement")]
        if s.amount_is_full_balance:
            s.amount = s.balance
            s.amount_is_full_balance = False
        if s.amount is not None:
            check = validate_amount(s.amount, s.balance)
            if check.status == "ok":
                s.amount = check.amount
                parts.append(self._advance_to_card())
            else:
                s.amount = None
                parts.append(self._render("amount_exceeds_balance" if check.status == "exceeds_balance" else "ask_amount"))
        else:
            parts.append(self._render("ask_amount"))
        return " ".join(p for p in parts if p)

    # -- amount / card ------------------------------------------------------------

    def _advance_to_card(self) -> str:
        """COLLECT_AMOUNT -> COLLECT_CARD; goes straight to processing when the
        card was volunteered earlier and is complete."""
        s = self._session
        s.move(State.COLLECT_CARD)
        missing = s.missing_card_fields()
        if not missing:
            return self._begin_payment()
        if len(missing) == 4:
            return self._render("amount_ok_ask_card")
        return self._render("amount_ok_statement") + " " + self._render("ask_card_missing")

    # -- installment plan (PD-30) ---------------------------------------------------

    def _installment_slice(self, plan: int) -> Decimal:
        """Per-installment amount: balance / plan, rounded to the paise;
        the first slice is what gets charged now."""
        s = self._session
        return (s.balance / Decimal(plan)).quantize(Decimal("0.01"))

    def _installments_available(self) -> bool:
        s = self._session
        # every slice must be a chargeable positive amount
        return s.balance is not None and self._installment_slice(max(INSTALLMENT_PLANS)) >= Decimal("0.01")

    def _offer_installments(self) -> str:
        s = self._session
        if not self._installments_available():
            return self._render("installments_unavailable")
        s.installment_offer_open = True
        return self._render("offer_installments")

    def _choose_installments(self, plan: int) -> str:
        s = self._session
        s.installments = plan
        s.installment_amount = self._installment_slice(plan)
        s.installment_offer_open = False
        s.amount = s.installment_amount  # the charge for THIS session (installment 1 of N)
        s.amount_is_full_balance = False
        s.move(State.COLLECT_CARD)
        chosen = self._render("installments_chosen")
        missing = s.missing_card_fields()
        if not missing:
            return self._begin_payment()
        return chosen

    def _on_collect_amount(self, ext: ExtractionResult, issues: dict) -> str:
        s = self._session

        # -- affordability -> offer a plan; plan choice -> lock the first slice --
        if ext.installments in INSTALLMENT_PLANS and (s.installment_offer_open or ext.cannot_afford):
            if not self._installments_available():
                return self._render("installments_unavailable")
            return self._choose_installments(ext.installments)
        if ext.cannot_afford and ext.amount is None and not ext.amount_is_full_balance:
            return self._offer_installments()
        if s.installment_offer_open and s.amount is None and not issues.get("amount"):
            if ext.intent in ("other", "affirm") and ext.amount is None:
                return self._render("installments_reprompt")
            if ext.intent == "deny" and ext.amount is None:
                s.installment_offer_open = False  # declined the plan: back to a plain amount ask
                return self._render("ask_amount")
        if s.installment_offer_open and (s.amount is not None or ext.amount is not None):
            s.installment_offer_open = False  # named a one-time amount instead of a plan

        if s.amount_is_full_balance:
            s.amount = s.balance
            s.amount_is_full_balance = False
        if issues.get("amount"):
            status = issues["amount"]
            key = {
                "not_positive": "amount_not_positive",
                "too_many_decimals": "amount_too_many_decimals",
                "exceeds_balance": "amount_exceeds_balance",
            }.get(status, "amount_invalid")
            return self._render(key)
        if s.amount is not None:
            check = validate_amount(s.amount, s.balance)
            if check.status == "ok":
                s.amount = check.amount
                return self._advance_to_card()
            s.amount = None
            if check.status == "exceeds_balance":
                return self._render("amount_exceeds_balance")
            key = {
                "not_positive": "amount_not_positive",
                "too_many_decimals": "amount_too_many_decimals",
            }.get(check.status, "amount_invalid")
            return self._render(key)
        if ext.intent == "other" and ext.amount is None:
            return self._offtopic_reply()
        return self._render("ask_amount")

    def _on_collect_card(self, ext: ExtractionResult, issues: dict) -> str:
        s = self._session

        # -- mid-card amount revision ("actually make it 300 / full amount") --
        amount_ack = ""
        if s.amount_is_full_balance and s.balance is not None:
            s.amount_is_full_balance = False
            if s.amount != s.balance:
                s.amount = s.balance
                amount_ack = self._render("amount_ok_statement")
        if issues.get("amount"):
            # invalid revision: hop back to the amount step so a bare number
            # next turn reads as an amount again, not as a CVV
            s.move(State.COLLECT_AMOUNT)
            key = {
                "not_positive": "amount_not_positive",
                "too_many_decimals": "amount_too_many_decimals",
                "exceeds_balance": "amount_exceeds_balance",
            }.get(issues["amount"], "amount_invalid")
            return self._render(key)
        if issues.get("amount_changed"):
            amount_ack = self._render("amount_ok_statement")

        for field, key in (
            ("card_number", None),
            ("cvv", "invalid_cvv"),
            ("expiry", None),
        ):
            issue = issues.get(field)
            if not issue:
                continue
            if field == "card_number":
                return self._render("masked_card_number" if issue == "masked" else "invalid_card_number")
            if field == "expiry":
                return self._render("expired_card" if issue == "expired" else "invalid_expiry")
            return self._render(key)

        missing = s.missing_card_fields()
        if missing:
            gave_something = bool(amount_ack) or any(
                [ext.card_number, ext.cvv, ext.expiry_month, ext.cardholder_name]
            )
            if not gave_something and ext.intent == "other":
                return self._offtopic_reply()
            ask = self._render("ask_card_missing")
            return f"{amount_ack} {ask}".strip() if amount_ack else ask

        # Amex/CVV pairing re-check now that both are known (FR-17).
        if validate_cvv(s.cvv, s.card_number) is None:
            s.cvv = None
            return self._render("invalid_cvv")
        return self._begin_payment()

    def _begin_payment(self) -> str:
        s = self._session
        assert s.verified, "payment flow reached without verification"  # FR-3 / BR-02
        s.move(State.PROCESS_PAYMENT)
        return self._do_payment()

    def _do_payment(self) -> str:
        s = self._session
        outcome = self._api.process_payment(
            account_id=s.account_id,
            amount=s.amount,
            cardholder_name=s.cardholder_name,
            card_number=s.card_number,
            cvv=s.cvv,
            expiry_month=s.expiry_month,
            expiry_year=s.expiry_year,
        )
        if isinstance(outcome, PaymentSuccess):
            s.transport_failures = 0
            s.transaction_id = outcome.transaction_id
            s.wipe_card_data()  # FR-32: PAN/CVV gone immediately after the call
            s.move(State.RECAP)
            s.move(State.CLOSED)
            s.close_reason = "paid"
            self._wipe_on_close()
            if s.installments:
                return self._render("installment_success_recap")  # first of N collected (PD-30)
            return self._render("payment_success_recap")
        if isinstance(outcome, PaymentDeclined):
            s.transport_failures = 0
            s.payment_attempts += 1
            if s.payment_attempts >= PAYMENT_ATTEMPT_CAP:
                s.wipe_card_data()
                return self._close_failed("payment_attempts_exhausted")
            code = outcome.error_code
            if code in ("insufficient_balance", "invalid_amount"):
                s.amount = None
                s.move(State.COLLECT_AMOUNT)
                return self._render(
                    "payment_declined_insufficient" if code == "insufficient_balance" else "payment_declined_invalid_amount"
                )
            s.move(State.COLLECT_CARD)
            if code == "invalid_card":
                s.card_number = None
                s.cvv = None  # a new PAN needs a matching fresh CVV
                return self._render("payment_declined_invalid_card")
            if code == "invalid_cvv":
                s.cvv = None
                return self._render("payment_declined_invalid_cvv")
            if code == "invalid_expiry":
                s.expiry_month = None
                s.expiry_year = None
                return self._render("payment_declined_invalid_expiry")
            s.card_number = None
            s.cvv = None
            return self._render("payment_declined_unknown")
        # transport failure: card data retained for one-tap retry, bounded below
        s.transport_failures += 1
        if s.transport_failures >= TRANSPORT_FAILURE_CAP:
            s.wipe_card_data()
            return self._close_failed("transport_terminal")
        s.move(State.COLLECT_CARD)
        return self._render("transport_retry")

    # ------------------------------------------------------------- lifecycle --

    def _close_stopped(self) -> str:
        s = self._session
        s.pending_stop = False
        summary_key = "summary_payment_done" if s.transaction_id else "summary_no_payment"
        summary = self._render(summary_key)
        s.move(State.CLOSED)
        s.close_reason = "user_stopped"
        self._wipe_on_close()
        return self._render("stop_close", summary=summary)

    def _close_failed(self, template_key: str) -> str:
        s = self._session
        message = self._render(template_key, attempts_left=str(PAYMENT_ATTEMPT_CAP))
        s.move(State.CLOSED_FAILED)
        s.close_reason = template_key
        self._wipe_on_close()
        return message

    def _wipe_on_close(self) -> None:
        """PD-15/BR-11: nothing sensitive survives a session close."""
        s = self._session
        s.wipe_card_data()
        if s.account is not None and s.account.has_secrets:
            s.account.wipe()
            self._egress.clear()

    # ------------------------------------------------------------- rendering --

    def _ctx(self, **overrides) -> SafeContext:
        s = self._session
        lang = s.detected_language
        remaining = [m for m in ("dob", "aadhaar", "pincode") if method_available(s.counters, m)]
        primary = choose_primary_factor(s.factors_claimed(), s.chosen_factor)
        factor_value = s.provided_factors.get(primary) or ""
        factor_label_override = overrides.pop("factor_label_override", None)
        values = {
            "agent_name": self.name,
            "account_id": s.account_id or "",
            "name": s.provided_name or "",
            "factor_label": factor_label(factor_label_override or primary, lang),
            "factor_value": factor_value,
            "remaining_methods": method_menu(remaining, lang),
            "balance": _money(s.balance) if (s.verified and s.balance is not None) else "",
            "amount": _money(s.amount) if s.amount is not None else "",
            "max_amount": _money(s.balance) if (s.verified and s.balance is not None) else "",
            "last4": s.card_last4 or "",
            "transaction_id": s.transaction_id or "",
            "missing_fields": card_field_labels(s.missing_card_fields(), lang),
            "attempts_left": "",
            "summary": "",
        }
        # installment plan slots (balance-derived; only renderable post-verification)
        if s.verified and s.balance is not None and s.balance > 0:
            values["per_installment_5"] = _money((s.balance / Decimal(5)).quantize(Decimal("0.01")))
            values["per_installment_10"] = _money((s.balance / Decimal(10)).quantize(Decimal("0.01")))
            if s.installments and s.installment_amount is not None:
                values["plan_count"] = str(s.installments)
                values["per_installment"] = _money(s.installment_amount)
                values["remaining_after"] = _money(max(s.balance - s.installment_amount, Decimal("0.00")))
        values.update(overrides)
        need_template = need_line(s.state.value, lang)
        values["need"] = need_template.format_map(_SafeDict(values))
        return SafeContext(**values)

    def _render(self, key: str, **overrides) -> str:
        lang = self._session.detected_language
        message = render(key, lang, self._ctx(**overrides))
        if getattr(self, "_prepend_fallback_note", False):
            message = render("language_fallback_note", lang, self._ctx()) + " " + message
            self._prepend_fallback_note = False
        return message


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:
        return ""
