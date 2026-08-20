"""In-memory session state (SRD 6.1).  One instance per Agent, never persisted.

Card number and CVV live here only while the payment sub-flow is active and
are wiped on success, terminal close, or whenever the specific field must be
re-collected (FR-31/FR-32 — see design doc for the retained-across-fixable-
retry rationale).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional, Set

from .sealed_record import SealedAccountRecord
from .states import State
from .verification import VerificationCounters

SUPPORTED_LANGUAGES = ("en-IN", "hi-IN")  # PD-18 launch catalogs
DEFAULT_AGENT_NAME = "Mira"  # persona name used in greetings/self-introduction (env AGENT_NAME)
LOOKUP_ATTEMPT_CAP = 3     # PD-9
PAYMENT_ATTEMPT_CAP = 3    # PD-4
TRANSPORT_FAILURE_CAP = 3  # SRD 3.4 (infrastructure failures)
CONFIRM_CORRECTION_CAP = 3  # PD-14 soft guard
SMALLTALK_BUDGET = 2  # off-topic asides answered warmly before the firm steer-back
INSTALLMENT_PLANS = (5, 10)  # offered split sizes when the user can't pay in full (PD-30)


@dataclass
class Session:
    state: State = State.GREETING
    state_trace: List[str] = field(default_factory=lambda: [State.GREETING.value])

    # -- account -----------------------------------------------------------
    account_id: Optional[str] = None
    account_confirmed: bool = False
    account: Optional[SealedAccountRecord] = None
    balance: Optional[Decimal] = None  # kept post-verification (PD-15)

    # -- claimed identity (user's own words; safe to echo, PD-14) ----------
    provided_name: Optional[str] = None
    provided_factors: Dict[str, Optional[str]] = field(
        default_factory=lambda: {"dob": None, "aadhaar": None, "pincode": None}
    )
    chosen_factor: Optional[str] = None  # prompting hint only; any factor accepted
    confirm_corrections: int = 0  # consecutive corrections (PD-14 soft guard)

    # -- verification ----------------------------------------------------------
    verified: bool = False
    counters: VerificationCounters = field(default_factory=VerificationCounters)

    # -- retries -----------------------------------------------------------------
    lookup_attempts: int = 0
    payment_attempts: int = 0
    transport_failures: int = 0  # consecutive; reset on any successful API round trip

    # -- payment -----------------------------------------------------------------
    amount: Optional[Decimal] = None
    amount_is_full_balance: bool = False  # volunteered before balance known (BR-06)
    card_number: Optional[str] = None  # wiped per FR-32
    cvv: Optional[str] = None          # wiped per FR-32
    expiry_month: Optional[int] = None
    expiry_year: Optional[int] = None
    cardholder_name: Optional[str] = None
    card_last4: Optional[str] = None
    transaction_id: Optional[str] = None

    # -- conversation flow ----------------------------------------------------------
    pending_stop: bool = False
    close_reason: Optional[str] = None
    smalltalk_used: int = 0  # asides answered so far (budgeted digressions)

    # -- payer context & installment plan (PD-29 / PD-30) ---------------------------
    on_behalf: bool = False               # third-party payer; informational, never gates the flow
    on_behalf_acknowledged: bool = False
    installment_offer_open: bool = False  # the 5/10 menu was just presented
    installments: Optional[int] = None    # chosen plan size (5 or 10); None = single payment
    installment_amount: Optional[Decimal] = None  # per-installment charge (first one collected now)
    detected_language: str = "en-IN"
    language_fallback_noted: bool = False

    # -- egress allowances: the "user-given" data tier -----------------------------
    # Lowercased raw values the user themselves stated this session (claimed
    # name, DOB in ISO form, Aadhaar tail, pincode).  Echoing these back is
    # always permitted; anything that came only from the API record is not
    # (until verification declassifies name/balance).
    claimed_values: Set[str] = field(default_factory=set)

    # ------------------------------------------------------------------------------

    def move(self, new_state: State) -> None:
        from .states import checked_transition

        self.state = checked_transition(self.state, new_state)
        self.state_trace.append(new_state.value)

    def wipe_card_data(self, keep_last4: bool = True) -> None:
        if self.card_number and keep_last4:
            self.card_last4 = self.card_number[-4:]
        self.card_number = None
        self.cvv = None

    def factors_claimed(self) -> Dict[str, str]:
        return {m: v for m, v in self.provided_factors.items() if v}

    def has_name_and_factor(self) -> bool:
        return bool(self.provided_name) and bool(self.factors_claimed())

    def missing_card_fields(self) -> List[str]:
        missing = []
        if not self.card_number:
            missing.append("card_number")
        if not self.cvv:
            missing.append("cvv")
        if self.expiry_month is None or self.expiry_year is None:
            missing.append("expiry")
        if not self.cardholder_name:
            missing.append("cardholder_name")
        return missing
