"""Deterministic, localized response rendering (FR-36, FR-37, PD-18).

PD-21 layer 3 (FR-22f): the renderer accepts only a :class:`SafeContext` of
explicitly whitelisted, pre-formatted string slots.  This module (and the
catalog modules) import nothing from ``sealed_record``/``api_client`` — there
is structurally no path from a template to a secret field.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Dict, List

from . import en_IN, hi_IN

_CATALOGS = {"en-IN": en_IN, "hi-IN": hi_IN}
DEFAULT_LANGUAGE = "en-IN"


@dataclass(frozen=True)
class SafeContext:
    """Whitelisted, user-safe slots.  Everything is a pre-formatted string.

    * ``balance`` / ``max_amount`` are populated by the agent only after
      verification succeeded (FR-3, BR-02).
    * ``name`` / ``factor_value`` carry the *user's own claimed* values
      (PD-14), never record fields.
    * ``last4`` is the masked card tail; full PANs never reach a template.
    """

    agent_name: str = ""
    account_id: str = ""
    name: str = ""
    factor_label: str = ""
    factor_value: str = ""
    remaining_methods: str = ""
    balance: str = ""
    amount: str = ""
    max_amount: str = ""
    last4: str = ""
    transaction_id: str = ""
    missing_fields: str = ""
    need: str = ""
    attempts_left: str = ""
    summary: str = ""
    captured: str = ""
    # installment plan (PD-30): all pre-formatted, balance-derived post-verification
    plan_count: str = ""
    per_installment: str = ""
    per_installment_5: str = ""
    per_installment_10: str = ""
    remaining_after: str = ""


class _Defaulting(dict):
    def __missing__(self, key: str) -> str:  # unknown slot -> empty, never crash a turn (IR-3)
        return ""


def _catalog(language: str):
    return _CATALOGS.get(language, _CATALOGS[DEFAULT_LANGUAGE])


def factor_label(method: str, language: str) -> str:
    labels: Dict[str, str] = getattr(_catalog(language), "FACTOR_LABELS")
    return labels.get(method, method)


def card_field_labels(fields: List[str], language: str) -> str:
    labels: Dict[str, str] = getattr(_catalog(language), "CARD_FIELD_LABELS")
    return ", ".join(labels.get(f, f) for f in fields)


def capture_labels(fields: List[str], language: str) -> str:
    """Localized and-list of captured-field labels ("your full name and your
    date of birth") for the acknowledgment line."""
    catalog = _catalog(language)
    labels = [getattr(catalog, "CAPTURE_LABELS").get(f, f) for f in fields]
    if not labels:
        return ""
    if len(labels) == 1:
        return labels[0]
    and_joiner = getattr(catalog, "AND_JOINER", " and ")
    return ", ".join(labels[:-1]) + and_joiner + labels[-1]


def method_menu(methods: List[str], language: str) -> str:
    labels = [factor_label(m, language) for m in methods]
    if not labels:
        return ""
    joiner = getattr(_catalog(language), "LIST_JOINER")
    if len(labels) == 1:
        return labels[0]
    return ", ".join(labels[:-1]) + joiner + labels[-1]


def need_line(state_value: str, language: str) -> str:
    """One localized sentence stating what is needed next (FR-37)."""
    catalog = getattr(_catalog(language), "TEMPLATES")
    fallback = getattr(_CATALOGS[DEFAULT_LANGUAGE], "TEMPLATES")
    return catalog.get(f"need_{state_value}", fallback.get(f"need_{state_value}", ""))


def render(key: str, language: str, ctx: SafeContext) -> str:
    """Look up ``key`` in the language catalog (en-IN fallback) and fill slots."""
    catalog = getattr(_catalog(language), "TEMPLATES")
    template = catalog.get(key)
    if template is None:
        template = getattr(_CATALOGS[DEFAULT_LANGUAGE], "TEMPLATES").get(key, "")
    return template.format_map(_Defaulting(asdict(ctx))).strip()
