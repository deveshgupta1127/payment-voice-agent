"""PII masking for logs/transcripts and the outgoing-message egress filter.

Implements PD-21 layer 4 (FR-22g) plus FR-35/FR-54 log redaction.

Design notes
------------
* The :class:`EgressFilter` holds *derived detection variants* of the account
  secrets (e.g. every common rendering of the DOB).  They are registered by
  the sealed record itself (``SealedAccountRecord.arm_egress_filter``) so no
  code path ever *returns* a secret value; the filter only consumes them and
  never emits them.  The filter is wiped together with the record.
* A value the user themselves provided this session is not a leak: PD-14
  explicitly allows echoing claimed values back for confirmation.  Callers
  therefore pass the set of canonical keys the user has claimed; only
  *unclaimed* stored secrets trigger the filter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Dict, Iterable, Optional, Set

from .validators import luhn_ok

# ---------------------------------------------------------------------------
# Log / transcript redaction (FR-35, FR-54, BR-22)
# ---------------------------------------------------------------------------

#: 13-19 digits, optionally separated by spaces/dashes (candidate PANs).
_PAN_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)")
_CVV_RE = re.compile(r"(?i)\b(cvv|cvc|security code)\b\W{0,12}\d{3,4}")
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def mask_pan(text: str) -> str:
    """Mask every Luhn-valid 13-19 digit run down to its last 4 digits."""

    def _repl(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            return f"**** {digits[-4:]}"
        return m.group(0)

    return _PAN_RE.sub(_repl, text)


def redact_for_log(text: str) -> str:
    """Best-effort scrub for anything written by loggers/harnesses.

    Card numbers -> last 4, CVVs -> ***, ISO dates -> masked.  Over-redaction
    is acceptable here; log lines never feed back into the conversation.
    """
    out = mask_pan(text)
    out = _CVV_RE.sub(lambda m: f"{m.group(1)} ***", out)
    out = _ISO_DATE_RE.sub("****-**-**", out)
    return out


def redact_for_captions(text: str) -> str:
    """Masking for user-facing live captions (BR-22): card data only.

    Claimed identity values (name, DOB the user just said) stay visible —
    PD-14 makes the user's own words safe to echo, and hiding them behind
    asterisks breaks the confirmation beat.  PANs collapse to last 4 and
    CVVs are starred; dates are NOT masked here (unlike logs).
    """
    out = mask_pan(text)
    out = _CVV_RE.sub(lambda m: f"{m.group(1)} ***", out)
    return out


# ---------------------------------------------------------------------------
# Secret variant generators (used by the sealed record to arm the filter)
# ---------------------------------------------------------------------------


def dob_variants(iso: str) -> Set[str]:
    """Common textual renderings of a YYYY-MM-DD date (FR-22g: "any common
    format")."""
    d = date.fromisoformat(iso)
    day, month, year = d.day, d.month, d.year
    month_name = d.strftime("%B")
    month_abbr = d.strftime("%b")
    variants = {
        iso,
        f"{day:02d}-{month:02d}-{year}",
        f"{day}-{month}-{year}",
        f"{day:02d}/{month:02d}/{year}",
        f"{day}/{month}/{year}",
        f"{month:02d}/{day:02d}/{year}",
        f"{day:02d}.{month:02d}.{year}",
        f"{year}/{month:02d}/{day:02d}",
        f"{year}{month:02d}{day:02d}",
        f"{day} {month_name} {year}",
        f"{day:02d} {month_name} {year}",
        f"{day} {month_abbr} {year}",
        f"{month_name} {day}, {year}",
        f"{month_name} {day} {year}",
        f"{month_abbr} {day}, {year}",
        f"{day}th {month_name} {year}",
        f"{day}st {month_name} {year}",
        f"{day}nd {month_name} {year}",
        f"{day}rd {month_name} {year}",
    }
    return {v.lower() for v in variants}


def digit_variants(value: str) -> Set[str]:
    """Variants for short digit secrets (aadhaar last 4, pincode): plain and
    space-separated ("4 3 2 1")."""
    return {value, " ".join(value)}


# ---------------------------------------------------------------------------
# Egress filter (PD-21 layer 4)
# ---------------------------------------------------------------------------


@dataclass
class EgressVerdict:
    ok: bool
    message: str
    violations: list = field(default_factory=list)


class EgressFilter:
    """Final scan applied to every outgoing message (reply, caption, TTS text).

    ``register_secret(key, variants)`` is called by the sealed record; ``key``
    is a canonical identifier such as ``"dob:1990-05-14"`` or
    ``"aadhaar:4321"``.  ``scan`` blocks a message when it contains a variant
    of a registered secret whose key is not in ``allowed_keys`` (values the
    user themselves claimed this session, PD-14).
    """

    def __init__(self) -> None:
        self._secrets: Dict[str, Set[str]] = {}

    def register_secret(self, key: str, variants: Iterable[str]) -> None:
        cleaned = {v.strip().lower() for v in variants if v and v.strip()}
        if cleaned:
            self._secrets[key] = cleaned

    def clear(self) -> None:
        """Drop all registered secrets (record wiped / secrets dropped)."""
        self._secrets.clear()

    def unregister(self, prefix: str) -> None:
        """Declassify a secret class (e.g. ``"name:"`` once verification has
        proven the user already knows it)."""
        self._secrets = {k: v for k, v in self._secrets.items() if not k.startswith(prefix)}

    def scan(self, message: str, allowed_values: Optional[Set[str]] = None) -> EgressVerdict:
        """Check an outgoing message.

        ``allowed_values`` are the *user-claimed* raw values of this session
        (lowercased) — the "user-given" tier.  A registered record secret found
        in the message is permitted only when one of its variants equals a
        claimed value (echoing the user's own words back, PD-14); matching is
        case-insensitive on both sides so "nithin jain" may be echoed even
        though the record stores "Nithin Jain".  Full PANs are always masked
        in place.  On any other hit the caller replaces the whole reply
        (FR-22g) — this filter never edits secrets into view.
        """
        allowed = {v.strip().lower() for v in (allowed_values or set()) if v and v.strip()}
        masked = mask_pan(message)
        haystack = masked.lower()
        violations = []
        for key, variants in self._secrets.items():
            if not any(v in haystack for v in variants):
                continue
            # Permitted when the user's own claim explains the hit — equal to a
            # claimed value OR contained inside one (a typo'd claim like
            # "Nithin Jainn" embeds the stored "Nithin Jain"; echoing the claim
            # is not a leak).  Digit/date claims are validated to exact shapes,
            # so this containment relaxation only ever applies to names.
            if any(v == a or v in a for v in variants for a in allowed):
                continue
            violations.append(key)
        return EgressVerdict(ok=not violations, message=masked, violations=violations)
