"""Conversation state machine: states and the allowed transition table.

Implements FR-1/FR-2: transitions are decided only by deterministic code.
The table mirrors BRD 10.2, plus two global rules:

* any non-terminal state may close to ``CLOSED`` (user-requested stop, FR-5b)
* any non-terminal state may close to ``CLOSED_FAILED`` (terminal failures:
  retry caps, repeated transport errors)
"""
from __future__ import annotations

from enum import Enum


class State(str, Enum):
    GREETING = "GREETING"
    COLLECT_ACCOUNT_ID = "COLLECT_ACCOUNT_ID"
    CONFIRM_ACCOUNT_ID = "CONFIRM_ACCOUNT_ID"
    ACCOUNT_LOOKUP = "ACCOUNT_LOOKUP"
    COLLECT_IDENTITY = "COLLECT_IDENTITY"
    CONFIRM_DETAILS = "CONFIRM_DETAILS"
    VERIFY = "VERIFY"
    SHOW_BALANCE = "SHOW_BALANCE"
    COLLECT_AMOUNT = "COLLECT_AMOUNT"
    COLLECT_CARD = "COLLECT_CARD"
    PROCESS_PAYMENT = "PROCESS_PAYMENT"
    RECAP = "RECAP"
    CLOSED = "CLOSED"
    CLOSED_FAILED = "CLOSED_FAILED"


TERMINAL_STATES = frozenset({State.CLOSED, State.CLOSED_FAILED})

# ACCOUNT_LOOKUP, VERIFY, SHOW_BALANCE, PROCESS_PAYMENT and RECAP are transient:
# the agent passes through them synchronously inside a single turn and they
# never own a user turn (see the handler table in backend/agent.py).

#: Edges from BRD 10.2 (state diagram).  Global closes are handled in
#: :func:`can_transition` rather than repeated on every row.
_DIAGRAM_EDGES: dict[State, frozenset[State]] = {
    State.GREETING: frozenset({State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID}),
    State.COLLECT_ACCOUNT_ID: frozenset({State.CONFIRM_ACCOUNT_ID}),
    State.CONFIRM_ACCOUNT_ID: frozenset({State.COLLECT_ACCOUNT_ID, State.ACCOUNT_LOOKUP}),
    State.ACCOUNT_LOOKUP: frozenset({State.COLLECT_IDENTITY, State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID}),
    State.COLLECT_IDENTITY: frozenset({State.CONFIRM_DETAILS}),
    State.CONFIRM_DETAILS: frozenset({State.COLLECT_IDENTITY, State.VERIFY}),
    State.VERIFY: frozenset({State.SHOW_BALANCE, State.COLLECT_IDENTITY}),
    State.SHOW_BALANCE: frozenset({State.COLLECT_AMOUNT, State.RECAP}),
    State.COLLECT_AMOUNT: frozenset({State.COLLECT_CARD}),
    # COLLECT_CARD -> COLLECT_AMOUNT: the user may revise the amount while
    # card details are being collected ("actually make it 300").
    State.COLLECT_CARD: frozenset({State.PROCESS_PAYMENT, State.COLLECT_AMOUNT}),
    State.PROCESS_PAYMENT: frozenset({State.RECAP, State.COLLECT_CARD, State.COLLECT_AMOUNT}),
    State.RECAP: frozenset({State.CLOSED}),
    State.CLOSED: frozenset(),
    State.CLOSED_FAILED: frozenset(),
}

# NOTE (GREETING -> CONFIRM_ACCOUNT_ID): when the very first message already
# volunteers an account ID (BR-06) the greeting turn moves straight to the
# confirmation beat; the ID step still executes, nothing is skipped (FR-5).


def can_transition(src: State, dst: State) -> bool:
    """Return True when ``src -> dst`` is a legal edge."""
    if src in TERMINAL_STATES:
        return False
    if dst in TERMINAL_STATES:
        return True  # global stop / terminal-failure close
    return dst in _DIAGRAM_EDGES[src]


class IllegalTransition(RuntimeError):
    """Raised (and caught by the agent, IR-3) on a transition-table violation."""


def checked_transition(src: State, dst: State) -> State:
    """Validate a transition against the table; defensive guard for FR-1/FR-3."""
    if not can_transition(src, dst):
        raise IllegalTransition(f"illegal transition {src.value} -> {dst.value}")
    return dst
