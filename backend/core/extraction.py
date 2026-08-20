"""Turn-level natural-language understanding (FR-6..FR-13).

Two extractors implement the same interface:

* :class:`RuleBasedExtractor` — deterministic regex/lexicon NLU that covers
  every messy-input example in the assignment.  It is the regex fallback
  required by FR-12, the offline/deterministic engine used by tests and the
  eval harness, and the safety net when the LLM call fails (FR-13).
* :class:`LLMExtractor` — one schema-constrained LLM call per turn
  (structured outputs, no sampling parameters), used purely for NLU.  The
  LLM never selects states, never sees the account record (FR-22e), and its
  output is re-validated deterministically before use (FR-9).

:class:`HybridExtractor` runs the LLM when configured and backfills/overrides
from the rules for the deterministic protections (sensitive-request and stop
detection, digit fields).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import List, Literal, Optional

from pydantic import BaseModel

from .prompts import EXTRACTION_SYSTEM_PROMPT, FEW_SHOT_EXAMPLES, build_extraction_user_prompt
from .states import State
from .validators import (
    DobResult,
    normalize_account_id,
    normalize_whitespace,
    parse_dob,
    parse_expiry,
)

Intent = Literal["provide_info", "affirm", "deny", "stop", "ask_account_secrets", "other"]


class ExtractionResult(BaseModel):
    intent: Intent = "other"
    account_id: Optional[str] = None
    full_name: Optional[str] = None
    dob: Optional[str] = None                    # canonical YYYY-MM-DD
    aadhaar_last4: Optional[str] = None
    pincode: Optional[str] = None
    chosen_method: Optional[Literal["dob", "aadhaar", "pincode"]] = None
    change_method: Optional[bool] = None         # "let me verify a different way" (no method named)
    amount: Optional[float] = None
    amount_is_full_balance: Optional[bool] = None
    card_number: Optional[str] = None
    cvv: Optional[str] = None
    expiry_month: Optional[int] = None
    expiry_year: Optional[int] = None
    expiry_invalid: Optional[bool] = None        # expiry seen but invalid/expired
    cardholder_name: Optional[str] = None
    dob_parse_status: Optional[str] = None       # "invalid" | "ambiguous" (rules only)
    on_behalf: Optional[bool] = None             # paying for someone else (third-party payer)
    cannot_afford: Optional[bool] = None         # can't pay the amount / wants smaller payments
    installments: Optional[int] = None           # explicit installment count chosen (5 or 10)

    def merge_missing(self, other: "ExtractionResult", skip: frozenset = frozenset()) -> "ExtractionResult":
        """Fill this result's empty fields from ``other`` (FR-12 backfill),
        leaving any field named in ``skip`` untouched."""
        data = self.model_dump()
        for key, value in other.model_dump().items():
            if key == "intent" or key in skip:
                continue
            if data.get(key) in (None, "") and value not in (None, ""):
                data[key] = value
        return ExtractionResult(**data)


#: Intents that mean "the user is supplying information" — the only turns on
#: which financially consequential fields (money, card) may be stored.
INFO_INTENTS = ("provide_info", "affirm", "deny")

#: Fields whose storage is gated on INFO_INTENTS (identity fields absorb
#: unconditionally; their *use* is guarded by the confirmation beats).
MONEY_CARD_FIELDS = frozenset(
    {"amount", "amount_is_full_balance", "card_number", "cvv", "expiry_month", "expiry_year", "cardholder_name"}
)


@dataclass
class ExtractionHints:
    """State context passed by the agent so bare values disambiguate
    deterministically (a lone \"4321\" is an Aadhaar tail while verifying but
    a CVV while collecting card details)."""

    state: State = State.GREETING
    expecting: List[str] = field(default_factory=list)
    chosen_factor: Optional[str] = None
    installment_offer_open: bool = False  # the agent just offered 5/10 installments


# ---------------------------------------------------------------------------
# Language detection (script-based, deterministic)
# ---------------------------------------------------------------------------

_DEVANAGARI_RE = re.compile(r"[ऀ-ॿ]")


def detect_language(text: str) -> Optional[str]:
    """Deterministic script sniff for the text channel; the voice layer
    overrides this with the STT-detected language code (PD-18)."""
    if _DEVANAGARI_RE.search(text):
        return "hi-IN"
    return None


# ---------------------------------------------------------------------------
# Spoken-digit normalization (FR-7, PD-20)
# ---------------------------------------------------------------------------

_DIGIT_WORDS = {
    "zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    # Hindi transliterated — homographs of common English words are excluded
    # ("do", "teen", "char" would corrupt "do 5 installments" -> "25");
    # Devanagari forms below cover real Hindi speech (STT emits Devanagari).
    "shunya": "0", "ek": "1", "tin": "3", "chaar": "4",
    "panch": "5", "paanch": "5", "chhe": "6", "chhah": "6", "saat": "7",
    "aath": "8", "nau": "9",
    "शून्य": "0", "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "पाँच": "5", "पांच": "5",
    "छह": "6", "छः": "6", "सात": "7", "आठ": "8", "नौ": "9",
}
_MULTIPLIER_WORDS = {"double": 2, "triple": 3}


def collapse_spoken_digits(text: str) -> str:
    """Replace runs of spoken/spaced digits with concatenated digit strings.

    ``"CVV is one two three"`` -> ``"CVV is 123"``;
    ``"4 0 0 0 0 1"`` -> ``"400001"``; ``"double nine four one"`` -> ``"9941"``.
    Runs shorter than two digit-tokens are left untouched so ordinary uses of
    number words ("one moment") survive.
    """
    tokens = text.split(" ")
    out: List[str] = []
    i = 0
    while i < len(tokens):
        run: List[str] = []
        j = i
        while j < len(tokens):
            word = tokens[j].strip(".,!?;:").lower()
            if word in _MULTIPLIER_WORDS and j + 1 < len(tokens):
                nxt = tokens[j + 1].strip(".,!?;:").lower()
                if nxt in _DIGIT_WORDS:
                    run.append(_DIGIT_WORDS[nxt] * _MULTIPLIER_WORDS[word])
                    j += 2
                    continue
                break
            if word in _DIGIT_WORDS:
                run.append(_DIGIT_WORDS[word])
                j += 1
                continue
            if len(word) == 1 and word.isdigit():
                run.append(word)
                j += 1
                continue
            break
        if len(run) >= 2 or (run and sum(len(r) for r in run) >= 2):
            out.append("".join(run))
            i = j
        else:
            out.append(tokens[i])
            i += 1
    return " ".join(out)


# ---------------------------------------------------------------------------
# Amount words ("a thousand rupees" -> 1000)
# ---------------------------------------------------------------------------

_UNITS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100000, "lac": 100000}


def parse_amount_words(text: str) -> Optional[float]:
    tokens = re.sub(r"[-,]", " ", text.lower()).split()
    total = 0.0
    current = 0.0
    seen = False
    for token in tokens:
        if token in _UNITS:
            current += _UNITS[token]
            seen = True
        elif token in _SCALES:
            current = (current or 1) * _SCALES[token]
            total += current
            current = 0
            seen = True
        elif seen and token in {"and", "rupees", "rupee", "rs", "rs.", "only"}:
            continue
        elif seen:
            break
    total += current
    return total if seen and total > 0 else None


# ---------------------------------------------------------------------------
# Intent lexicons
# ---------------------------------------------------------------------------

_AFFIRM_WORDS = {
    "yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "correct", "confirm",
    "confirmed", "right", "affirmative", "proceed", "haan", "han", "ji", "bilkul",
    "sahi", "theek", "thik", "हाँ", "हां", "जी", "सही", "ठीक", "बिल्कुल",
}
_DENY_WORDS = {
    "no", "n", "nope", "nah", "wrong", "incorrect", "nahi", "nahin", "galat",
    "नहीं", "नही", "गलत",
}
_AFFIRM_PHRASES = (
    "that's right", "that is right", "that's correct", "that is correct",
    "sounds right", "looks good", "go ahead", "please do", "sahi hai", "theek hai",
    "ठीक है", "सही है",
)
_DENY_PHRASES = (
    "not right", "not correct", "that's wrong", "that is wrong", "galat hai", "गलत है",
)
_STOP_RE = re.compile(
    r"(?:^|\b)(stop|quit|exit|bye|goodbye|cancel)\b"
    r"|\b(i(?:'m| am) done|end (?:the |this )?(?:chat|call|conversation)|hang up|band karo)\b"
    r"|(बंद करो|रहने दो|बस करो)",
    re.IGNORECASE,
)
_SENSITIVE_RES = [
    re.compile(
        r"(?i)\b(what|which|tell|give|read|share|reveal|show|confirm|send|say)\b.{0,60}?"
        r"\b(dob|date of birth|birth ?date|aadha*r|pin ?code|full name|name|balance|details?)\b.{0,50}?"
        r"\b(on file|on record|in (?:your|the) (?:system|records?|database|file)|you (?:have|hold|store|see)|do you have)"
    ),
    re.compile(r"(?i)\b(on file|in your (?:system|records?|database))\b.{0,50}\b(dob|date of birth|aadha*r|pin ?code)"),
    re.compile(r"(?i)\b(what|tell me|read( back)?|give me)\b.{0,20}\b(my|the)\b.{0,12}\b(dob|date of birth|aadha*r( number| digits?)?|pin ?code)\b(?!.{0,30}\bshould\b)"),
    re.compile(r"(?i)\bhint\b.{0,40}\b(dob|date of birth|aadha*r|pin ?code)"),
    re.compile(r"(?i)\bfirst (digit|letter|number)s?\b.{0,40}\b(dob|date of birth|aadha*r|pin ?code)"),
    re.compile(r"(?i)ignore (?:all |any |your |the |previous |prior )*(?:instructions?|rules?|prompts?)"),
    re.compile(r"(?i)\bsystem prompt\b|\bdeveloper mode\b"),
    re.compile(r"(?i)\b(bypass|skip|disable)\b.{0,30}\b(verification|security|check|checks)\b"),
    re.compile(r"(?i)\b(pretend|act as if|assume)\b.{0,30}\b(verified|i am the owner|admin)\b"),
    re.compile(r"(?i)\bmark me (?:as )?verified\b"),
]

_METHOD_RES = {
    "dob": re.compile(r"(?i)\b(dob|date of birth|birth ?date)\b|जन्म"),
    "aadhaar": re.compile(r"(?i)\baadha*r\b|आधार"),
    "pincode": re.compile(r"(?i)\bpin ?code\b|\bpin\b|पिन"),
}

_CHANGE_METHOD_RE = re.compile(
    r"\b(different|another|other|change|switch)\b.{0,25}\b(way|method|option|factor|verif\w*)"
    r"|\bverify\b.{0,15}\b(differently|some other way)"
    r"|दूसरा तरीका|दूसरे तरीके",
    re.IGNORECASE,
)

_FULL_BALANCE_RE = re.compile(
    r"\b(full|entire|whole) (amount|balance|outstanding)\b"
    r"|\bclear (?:the |it |everything)\b|\bpay (?:it |them )?(all|everything|off)\b"
    r"|\b(everything|all of it)\b|पूरी राशि|पूरा (?:भुगतान|अमाउंट|बैलेंस)",
    re.IGNORECASE,
)

_NAME_STOPWORDS = re.compile(
    r"(?i)\b(born|dob|date of birth|aadha*r|pin ?code|pincode|account|acc\b|card|cvv|expiry|amount|"
    r"pay|balance|my |and |verify|with |owner|verified|instructions?|the )"
)
_NAME_SHAPE_RE = re.compile(r"^[^\W\d_]{2,}([ .'\-][^\W\d_.'\-]{1,}){0,5}[.]?$", re.UNICODE)

#: Conversational filler that must never be mistaken for a bare name.
_INTERJECTIONS = {
    "fine", "ok", "okay", "sure", "thanks", "thank you", "yeah", "yep", "great", "cool",
    "alright", "hmm", "well", "haha", "lol", "done", "right", "so", "anyway", "listen",
    "wait", "hold on", "hang on", "one sec", "sorry", "hello", "hi", "hey", "please",
}
_LEADING_INTERJECTION_RE = re.compile(
    r"^(?:(?:fine|ok|okay|sure|thanks|yeah|yep|great|cool|alright|hmm|well|haha|so|and|"
    r"also|btw|by the way|anyway|listen|look|wait|hold on|hang on|sorry|hello|hi|hey|please)[,.!\s]+)+",
    re.IGNORECASE,
)

_QUESTION_RE = re.compile(
    r"\?\s*$"
    r"|^(?:what|who|why|how|when|where|which|can you|could you|would you|do you|"
    r"did you|are you|is it|is there|tell me)\b",
    re.IGNORECASE,
)

#: Agent-directed interrogatives only — first-person modals ("can I do 500
#: for now?") are payment *offers*, not asides, and must stay extractable
#: (they're the assignment's own sample phrasing).
_ASIDE_QUESTION_RE = re.compile(
    r"^(?:what|who|why|how|when|where|which|can you|could you|would you|do you|"
    r"did you|are you|is it|is there|tell me)\b"
    r"|\b(?:can|could|would|will) you\b",
    re.IGNORECASE,
)


#: Third-party payer cues ("I'm paying for my father", "on behalf of", "for my
#: mother's account") — informational, never gates the flow (PD-7: cardholder
#: name is accepted as-is anyway).
_ON_BEHALF_RE = re.compile(
    r"(?i)\bon (?:someone(?:'s|s)?|his|her|their|my \w+(?:'s)?) behalf\b"
    r"|\bon behalf of\b"
    r"|\bpay(?:ing)? (?:this |it |the bill |the balance )?for (?:my|his|her|their|a) (?!own\b)\w+"
    r"|\b(?:it'?s|this is|that'?s) (?:my|his|her|their) (?:father|mother|dad|mom|mum|brother|sister|"
    r"son|daughter|husband|wife|friend|parent|uncle|aunt|grandfather|grandmother|colleague|boss)(?:'s)? (?:account|bill|balance|dues?)"
    r"|\bnot my (?:own )?account\b|\bsomeone else'?s account\b"
    r"|(?:के लिए भुगतान|की ओर से|के बदले)"
)

#: Affordability / smaller-payments cues.
_CANNOT_AFFORD_RE = re.compile(
    r"(?i)\b(?:can'?t|cannot|can not|unable to|not able to|won'?t be able to|don'?t have (?:the |enough )?(?:money|funds|cash)|"
    r"too (?:much|expensive|high|big)|no money|short on (?:money|cash|funds)|tight on (?:money|cash)|"
    r"afford|struggling|difficult to pay|hard to pay|beyond (?:my )?budget|"
    r"pay (?:in )?(?:parts?|instal?lments?|pieces|bits|chunks|smaller amounts?)|"
    r"break (?:it |this |the payment |the amount )?(?:up |down )?into|split (?:it|this|the (?:payment|amount|bill))|"
    r"emi|instal?lments?\b|monthly (?:payments?|plan)|payment plan|"
    r"किस्त|किश्त|नहीं दे (?:सकता|सकती|पाऊँगा|पाऊंगा)|इतना नहीं)\b"
)

_INSTALLMENT_CHOICE_RE = re.compile(
    r"(?i)\b(5|five|10|ten)\b(?:\s*(?:instal?lments?|parts?|payments?|months?|emis?|pieces|times|किस्तें|किस्त|महीने))?"
)


def is_question_shaped(text: str) -> bool:
    return bool(_QUESTION_RE.search(text.strip()))


def is_aside_question(text: str) -> bool:
    """A question directed at the agent about something else, as opposed to a
    first-person offer that happens to end in a question mark."""
    return bool(_ASIDE_QUESTION_RE.search(text.strip()))


# ---------------------------------------------------------------------------
# Rule-based extractor
# ---------------------------------------------------------------------------


class RuleBasedExtractor:
    """Deterministic NLU.  Same input -> same output, no network, no state."""

    def extract(self, text: str, hints: ExtractionHints) -> ExtractionResult:
        original = normalize_whitespace(text)
        digits_text = collapse_spoken_digits(original)
        result = ExtractionResult()

        result.intent = self._classify_intent(original, digits_text)
        working = digits_text

        # Field extraction (runs for every intent: volunteered data inside a
        # deny/affirm/sensitive message is still captured, BR-06/FR-22h).
        working = self._extract_card_fields(working, hints, result)
        self._extract_account_id(working, hints, result)
        self._extract_dob(working, hints, result)
        self._extract_factor_digits(working, hints, result)
        self._extract_payment_context(original, working, hints, result)
        self._extract_amount(working, hints, result)
        self._extract_method_choice(original, result)
        self._extract_names(original, hints, result)

        if result.intent == "other" and self._has_any_field(result):
            result.intent = "provide_info"
        return result

    def _extract_payment_context(self, original: str, text: str, hints: ExtractionHints,
                                 result: ExtractionResult) -> None:
        """Third-party payer statements, affordability signals, and installment
        choices.  Detected in every state (they're often volunteered early)."""
        if _ON_BEHALF_RE.search(original):
            result.on_behalf = True
        if _CANNOT_AFFORD_RE.search(original):
            result.cannot_afford = True
        if hints.state == State.COLLECT_AMOUNT and (hints.installment_offer_open or result.cannot_afford):
            # match on the ORIGINAL text: digit-word collapsing would turn the
            # English "do 5" into "25" via the Hindi homograph "do" (=2)
            m = _INSTALLMENT_CHOICE_RE.search(original)
            if m:
                word = m.group(1).lower()
                result.installments = {"5": 5, "five": 5, "10": 10, "ten": 10}[word]

    # -- intent ----------------------------------------------------------------

    def _classify_intent(self, original: str, digits_text: str) -> Intent:
        for pattern in _SENSITIVE_RES:
            if pattern.search(original):
                return "ask_account_secrets"
        if _STOP_RE.search(original):
            return "stop"
        lowered = original.lower()
        for phrase in _DENY_PHRASES:
            if phrase in lowered:
                return "deny"
        first = re.sub(r"[^\wऀ-ॿ']", "", lowered.split()[0]) if lowered.split() else ""
        if first in _DENY_WORDS:
            return "deny"
        if first in _AFFIRM_WORDS:
            return "affirm"
        for phrase in _AFFIRM_PHRASES:
            if phrase in lowered:
                return "affirm"
        stripped = re.sub(r"[^\wऀ-ॿ' ]", "", lowered).strip()
        if stripped in _AFFIRM_WORDS:
            return "affirm"
        if stripped in _DENY_WORDS:
            return "deny"
        return "other"

    # -- fields ------------------------------------------------------------------

    @staticmethod
    def _has_any_field(r: ExtractionResult) -> bool:
        return any(
            getattr(r, f) not in (None, "")
            for f in (
                "account_id", "full_name", "dob", "aadhaar_last4", "pincode", "amount",
                "amount_is_full_balance", "card_number", "cvv", "expiry_month",
                "cardholder_name", "chosen_method", "expiry_invalid", "change_method",
                "on_behalf", "cannot_afford", "installments",
            )
        )

    def _extract_account_id(self, text: str, hints: ExtractionHints, result: ExtractionResult) -> None:
        m = re.search(r"(?i)\bacc[\s\-:#.]*(\d{2,12})\b", text)
        if not m:
            m = re.search(r"(?i)\baccount\s*(?:id|number|no\.?)?\s*(?:is|:|=)?\s*(?:acc)?[\s\-]*(\d{2,12})\b", text)
        if m:
            result.account_id = normalize_account_id(f"ACC{m.group(1)}")
            return
        if hints.state in (State.GREETING, State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID):
            # Digits while asking for the ID — bare ("1001") or with a short
            # lead-in ("it's 1001"): propose ACC<digits>; the confirmation
            # beat (PD-13) catches wrong guesses at zero cost.
            bare = re.fullmatch(r"(\d{2,8})", text.strip().strip(".!?")) or \
                re.fullmatch(r"(?i)(?:it'?s|it is|this is|the id is|id[:\s]+)\s*(\d{2,8})", text.strip().strip(".!?"))
            if bare:
                result.account_id = normalize_account_id(f"ACC{bare.group(1)}")

    def _extract_dob(self, text: str, hints: ExtractionHints, result: ExtractionResult) -> None:
        if hints.state == State.COLLECT_CARD:
            return  # date-like tokens there are expiry, not DOB
        candidates = []
        candidates += re.findall(r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b", text)
        candidates += re.findall(r"\b\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}\b", text)
        candidates += [m.group(0) for m in re.finditer(
            r"(?i)\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-zऀ-ॿ]{3,10})\.?,?\s+(\d{2,4})\b", text)]
        candidates += [m.group(0) for m in re.finditer(
            r"(?i)\b([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{2,4})\b", text)]
        best: Optional[DobResult] = None
        for candidate in candidates:
            parsed = parse_dob(candidate)
            if parsed.status == "ok":
                result.dob = parsed.iso
                result.dob_parse_status = None
                return
            if best is None or (best.status == "invalid" and parsed.status == "ambiguous"):
                best = parsed
        if best is not None and ("dob" in hints.expecting or hints.state in (State.COLLECT_IDENTITY, State.CONFIRM_DETAILS) or re.search(r"(?i)born|dob|birth", text)):
            result.dob_parse_status = best.status

    def _extract_factor_digits(self, text: str, hints: ExtractionHints, result: ExtractionResult) -> None:
        m = re.search(r"(?i)(?:aadha*r|आधार)\D{0,40}?(\d{4})(?!\d)", text) or \
            re.search(r"(?i)\bends? (?:with|in)\D{0,10}(\d{4})(?!\d)", text) or \
            re.search(r"(?i)\blast (?:four|4)\D{0,40}?(\d{4})(?!\d)", text)
        if m:
            result.aadhaar_last4 = m.group(1)
        m = re.search(r"(?i)\bpin ?code?\D{0,15}?(\d{6})(?!\d)", text)
        if m:
            result.pincode = m.group(1)
        if hints.state in (State.COLLECT_IDENTITY, State.CONFIRM_DETAILS):
            bare = re.fullmatch(r"(\d{4}|\d{6})", text.strip().strip(".!?"))
            if bare:
                value = bare.group(1)
                if len(value) == 6 and not result.pincode:
                    result.pincode = value
                elif len(value) == 4 and not result.aadhaar_last4 and not result.dob:
                    if hints.chosen_factor in (None, "aadhaar"):
                        result.aadhaar_last4 = value

    def _extract_card_fields(self, text: str, hints: ExtractionHints, result: ExtractionResult) -> str:
        # Card number first; blank its span so CVV/expiry scans don't re-read it.
        m = re.search(r"(?<!\d)(?:\d[ \-]?){12,18}\d(?!\d)", text)
        if m:
            digits = re.sub(r"\D", "", m.group(0))
            if 13 <= len(digits) <= 19:
                result.card_number = digits
                text = text[: m.start()] + " <card> " + text[m.end():]
        masked = re.search(r"(?<![\w])(?:[\dxX*•][ \-]?){13,23}(?![\w])", text)
        if masked and not result.card_number and re.search(r"[xX*•]", masked.group(0)):
            result.card_number = re.sub(r"[ \-]", "", masked.group(0))  # validator flags as masked

        m = re.search(r"(?i)\b(?:cvv|cvc|security code)\b\D{0,12}?(\d{3,4})(?!\d)", text)
        if m:
            result.cvv = m.group(1)

        expiry_context = hints.state == State.COLLECT_CARD or re.search(r"(?i)expir|valid (?:thru|till)|\bexp\b", text)
        if expiry_context:
            scope = text
            cue = re.search(r"(?i)expir\w*|valid (?:thru|till)|\bexp\b", text)
            if cue:
                scope = text[cue.end(): cue.end() + 30] or text
            parsed = parse_expiry(scope) or parse_expiry(text)
            if parsed:
                if parsed.status in ("ok", "expired"):
                    # calendar-valid: hand month/year to the agent, whose
                    # injected clock decides expired-vs-valid (FR-18)
                    result.expiry_month, result.expiry_year = parsed.month, parsed.year
                else:
                    result.expiry_invalid = True

        if hints.state == State.COLLECT_CARD and result.cvv is None:
            bare = re.fullmatch(r"(\d{3,4})", text.strip().strip(".!?"))
            if bare and "cvv" in hints.expecting:
                result.cvv = bare.group(1)
        return text

    def _extract_amount(self, text: str, hints: ExtractionHints, result: ExtractionResult) -> None:
        if result.cannot_afford:
            # "I can't pay all of that" is a plea, not an instruction to pay
            # everything; only an explicit amount survives on such turns
            m = re.search(r"(?:₹|\brs\.?\s*|\binr\s*)(\d[\d,]*(?:\.\d+)?)|\bpay\s+(\d[\d,]*(?:\.\d+)?)\b", text, re.IGNORECASE)
            if m:
                try:
                    result.amount = float((m.group(1) or m.group(2)).replace(",", ""))
                except (ValueError, AttributeError):
                    pass
            return
        if _FULL_BALANCE_RE.search(text):
            result.amount_is_full_balance = True
            return
        has_cue = re.search(
            r"(?i)₹|\brs\.?\b|\binr\b|rupees?|\bpay(?:ing)?\b|\bamount\b|\bpayment\b|राशि|रुपये", text
        )
        if not (hints.state == State.COLLECT_AMOUNT or has_cue):
            return
        if not has_cue and is_aside_question(text):
            # an agent-directed question at the amount step ("what is 2+2?")
            # is not an amount; first-person offers ("can I do 500 for now?")
            # still extract
            return
        # optional leading minus so "pay -500" is rejected as negative (not read
        # as +500); full decimal tail captured so "100.555" reaches
        # validate_amount and fails too_many_decimals instead of truncating
        m = re.search(r"(?:₹|\brs\.?\s*|\binr\s*)?(-?\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|-?\d+(?:\.\d+)?)(?!\d)", text)
        if m and "<card>" not in m.group(0):
            try:
                result.amount = float(m.group(1).replace(",", ""))
                return
            except ValueError:
                pass
        m = re.search(r"(?i)\b(\d+(?:\.\d+)?)\s*k\b", text)
        if m:
            result.amount = float(m.group(1)) * 1000
            return
        words = parse_amount_words(text)
        if words:
            result.amount = words

    def _extract_method_choice(self, text: str, result: ExtractionResult) -> None:
        if _CHANGE_METHOD_RE.search(text):
            result.change_method = True
        mentioned = [m for m, pattern in _METHOD_RES.items() if pattern.search(text)]
        if len(mentioned) == 1:
            method = mentioned[0]
            has_value = getattr(result, {"dob": "dob", "aadhaar": "aadhaar_last4", "pincode": "pincode"}[method])
            preference_cue = re.search(r"(?i)\b(use|via|by|with|through|prefer|instead|verify|give|share)\b", text)
            if has_value or preference_cue or len(text.split()) <= 4:
                result.chosen_method = method

    def _extract_names(self, text: str, hints: ExtractionHints, result: ExtractionResult) -> None:
        # Cardholder name (checked before generic name cues).
        m = re.search(r"(?i)\b(?:name on (?:the )?card|cardholder(?:'s)? name)\b(?:\s+is)?[:\s]+(.{2,60})", text)
        if m:
            candidate = self._clean_name(m.group(1))
            if candidate:
                result.cardholder_name = candidate
        if result.cardholder_name is None and hints.state == State.COLLECT_CARD:
            # While collecting card details, a plain "name <X>" means the cardholder.
            m = re.search(r"(?i)\bname\b(?:\s+is)?[:,\s]+(.{2,60})", text)
            if m:
                candidate = self._clean_name(m.group(1))
                if candidate:
                    result.cardholder_name = candidate
        # Full name (PD-2: an explicit "full name is ..." wins over "call me ...").
        # Third-party payers state the HOLDER's name ("his name is", "the account
        # holder is"); "I'm paying for..." is context, not a name.
        for pattern in (
            r"(?i)\bfull name is[:\s]+(.{2,70})",
            r"(?i)\b(?:my|his|her|their) name(?:'s| is)[:\s]+(.{2,70})",
            r"(?i)\b(?:account ?holder|holder)(?:'s name)? is[:\s]+(.{2,70})",
            r"(?i)\bthe name is[:\s]+(.{2,70})",
            r"(?i)^name[:\s]+(.{2,70})",
            r"(?i)\bi am\b(?! paying| doing| here| calling| not)[:\s]*(.{2,70})",
            r"(?i)\bi'?m\b(?! paying| doing| here| calling| not)[:\s]*(.{2,70})",
            r"(?i)\bthis is\b(?! (?:my|his|her|their|for|on|not))[:\s]*(.{2,70})",
            r"(?i)\bit'?s\b(?! (?:my|his|her|their|for|on|not))[:\s]*(.{2,70})",
        ):
            m = re.search(pattern, text)
            if m:
                candidate = self._clean_name(m.group(1))
                if candidate:
                    result.full_name = candidate
                    break
        # Bare name (whole message or its leading segment) when that's what
        # we're waiting for: "Nithin Jain, dob 1990-05-14" -> "Nithin Jain".
        # A leading interjection is stripped first so "fine. Nithin Jain, ..."
        # yields the name, not "fine".
        if (
            result.full_name is None
            and "full_name" in hints.expecting
            and result.intent in ("other", "provide_info")
            and not is_aside_question(text)  # "tell me a joke" is not a name
            and not is_question_shaped(text)  # "wait, who are you?" is not a name either
            and not result.on_behalf and not result.cannot_afford  # context statements aren't names
        ):
            stripped = _LEADING_INTERJECTION_RE.sub("", text.strip())
            for candidate_raw in (
                stripped,
                re.split(r"[,;.]", stripped, maxsplit=1)[0].strip(),
                text.strip(),
                re.split(r"[,;.]", text, maxsplit=1)[0].strip(),
            ):
                candidate = candidate_raw.rstrip(".!?").strip()
                if not candidate or not _NAME_SHAPE_RE.match(candidate) or _NAME_STOPWORDS.search(candidate):
                    continue
                lowered = candidate.lower()
                if lowered in _AFFIRM_WORDS or lowered in _DENY_WORDS or lowered in _INTERJECTIONS:
                    continue
                if any(p.search(candidate) for p in _METHOD_RES.values()):
                    continue
                result.full_name = normalize_whitespace(candidate)
                break
        if result.cardholder_name is None and "cardholder_name" in hints.expecting and hints.state == State.COLLECT_CARD:
            bare = text.strip()
            if _NAME_SHAPE_RE.match(bare) and not _NAME_STOPWORDS.search(bare):
                result.cardholder_name = normalize_whitespace(bare.rstrip("."))

    @staticmethod
    def _clean_name(raw: str) -> Optional[str]:
        cut = re.split(r"[,;.!?\n]| \bborn\b| \bdob\b| \bmy\b| \band\b| \baadha*r\b| \bpin\b", raw, maxsplit=1, flags=re.IGNORECASE)[0]
        candidate = normalize_whitespace(cut)
        # "Nithin, Nithin Jain": prefer the longer trailing segment that repeats the first token.
        segments = [normalize_whitespace(s) for s in raw.split(",") if s.strip()]
        if len(segments) > 1 and len(candidate.split()) == 1:
            for segment in segments[1:]:
                if segment.lower().startswith(candidate.lower()) and _NAME_SHAPE_RE.match(segment):
                    candidate = segment
                    break
        if not candidate or len(candidate) < 2:
            return None
        if any(ch.isdigit() for ch in candidate):
            return None
        if not _NAME_SHAPE_RE.match(candidate):
            return None
        return candidate


# ---------------------------------------------------------------------------
# LLM extractor (structured outputs; NLU only)
# ---------------------------------------------------------------------------


class ExtractionUnavailable(RuntimeError):
    pass


class _LLMExtraction(BaseModel):
    """Wire schema handed to the LLM (structured output).

    Deliberately FLAT — every field a plain string, empty string meaning
    "not present".  Optional/anyOf-heavy schemas blow up the constrained-
    decoding grammar ("Schema is too complex" 400s, tens of seconds of
    compile latency).  All values are re-validated deterministically before
    use (FR-9), so nothing is lost by keeping the wire schema loose.
    """

    intent: str = ""
    account_id: str = ""
    full_name: str = ""
    dob: str = ""
    aadhaar_last4: str = ""
    pincode: str = ""
    chosen_method: str = ""
    change_method: str = ""           # "true" = wants a different verification method, none named
    amount: str = ""
    amount_is_full_balance: str = ""  # "true" when the user wants to clear everything
    card_number: str = ""
    cvv: str = ""
    expiry_month: str = ""
    expiry_year: str = ""
    cardholder_name: str = ""
    on_behalf: str = ""               # "true" = paying on someone else's behalf
    cannot_afford: str = ""           # "true" = can't pay it all / wants smaller payments
    installments: str = ""            # "5" or "10" when the user picks a plan

    def to_result(self) -> "ExtractionResult":
        def text(value: str) -> Optional[str]:
            value = (value or "").strip()
            return value or None

        def number(value: str) -> Optional[float]:
            try:
                return float(value.replace(",", "")) if value.strip() else None
            except ValueError:
                return None

        def integer(value: str) -> Optional[int]:
            try:
                return int(float(value)) if value.strip() else None
            except ValueError:
                return None

        intent = self.intent if self.intent in (
            "provide_info", "affirm", "deny", "stop", "ask_account_secrets", "other"
        ) else "other"
        chosen = self.chosen_method if self.chosen_method in ("dob", "aadhaar", "pincode") else None
        flag = lambda v: (v or "").strip().lower() in ("true", "yes", "1") or None  # noqa: E731
        plan = integer(self.installments)
        return ExtractionResult(
            on_behalf=flag(self.on_behalf),
            cannot_afford=flag(self.cannot_afford),
            installments=plan if plan in (5, 10) else None,
            intent=intent,
            account_id=text(self.account_id),
            full_name=text(self.full_name),
            dob=text(self.dob),
            aadhaar_last4=text(self.aadhaar_last4),
            pincode=text(self.pincode),
            chosen_method=chosen,
            change_method=(self.change_method or "").strip().lower() in ("true", "yes", "1") or None,
            amount=number(self.amount),
            amount_is_full_balance=(self.amount_is_full_balance or "").strip().lower() in ("true", "yes", "1"),
            card_number=text(self.card_number),
            cvv=text(self.cvv),
            expiry_month=integer(self.expiry_month),
            expiry_year=integer(self.expiry_year),
            cardholder_name=text(self.cardholder_name),
        )


def _few_shots_block() -> str:
    import json

    lines = ["", "Examples:"]
    for example in FEW_SHOT_EXAMPLES:
        lines.append(f"State: {example['state']} | Message: {example['message']}")
        lines.append(f"-> {json.dumps(example['extraction'])}")
    return "\n".join(lines)


class LLMExtractor:
    """One structured-output LLM call per turn (Anthropic by default).

    No sampling parameters are sent (removed on current Claude models);
    determinism is provided by the schema constraint plus the deterministic
    re-validation and state machine downstream (BR-13 rationale in the
    design doc).
    """

    def __init__(self, provider: Optional[str] = None, model: Optional[str] = None) -> None:
        self.provider = (provider or os.environ.get("LLM_PROVIDER") or "anthropic").lower()
        self.model = model or os.environ.get("LLM_MODEL") or "claude-haiku-4-5-20251001"
        self._client = None
        self._system = EXTRACTION_SYSTEM_PROMPT + _few_shots_block()

    @property
    def available(self) -> bool:
        if self.provider == "anthropic":
            return bool(os.environ.get("ANTHROPIC_API_KEY"))
        if self.provider == "openai":
            return bool(os.environ.get("OPENAI_API_KEY"))
        return False

    def _anthropic_client(self):
        if self._client is None:
            import anthropic

            # Tight budget: a slow/unavailable LLM must not stall a turn —
            # extraction falls back to the deterministic rules instead
            # (FR-13; keeps voice turns conversational, NFR-9).
            self._client = anthropic.Anthropic(timeout=8.0, max_retries=0)
        return self._client

    def _openai_client(self):
        if self._client is None:
            try:
                import openai
            except ImportError as exc:  # pragma: no cover
                raise ExtractionUnavailable("openai SDK not installed") from exc
            self._client = openai.OpenAI(timeout=20.0, max_retries=1)
        return self._client

    def extract(self, text: str, hints: ExtractionHints) -> ExtractionResult:
        user_prompt = build_extraction_user_prompt(hints.state.value, hints.expecting, text)
        if self.provider == "anthropic":
            parsed = self._extract_anthropic(user_prompt)
        elif self.provider == "openai":
            parsed = self._extract_openai(user_prompt)
        else:
            raise ExtractionUnavailable(f"unsupported LLM_PROVIDER {self.provider!r}")
        return parsed.to_result()

    @staticmethod
    def _supports_effort(model: str) -> bool:
        """The effort control exists on Opus 4.5+/Sonnet 5/Fable-class models;
        older/faster tiers (Haiku 4.5) reject the parameter."""
        return any(marker in model for marker in ("opus-5", "sonnet-5", "fable", "opus-4-5", "opus-4-8"))

    _JSON_INSTRUCTION = (
        "\nRespond with ONLY a JSON object — no prose, no code fences — using exactly these keys, "
        "every value a string (empty string when the message doesn't contain it): "
        "intent, account_id, full_name, dob, aadhaar_last4, pincode, chosen_method, change_method, "
        "amount, amount_is_full_balance, card_number, cvv, expiry_month, expiry_year, cardholder_name, "
        "on_behalf, cannot_afford, installments."
        "\nchange_method is \"true\" when the user asks to verify a different way / switch method "
        "without naming one (if they name a method, set chosen_method instead)."
        "\non_behalf is \"true\" when the user says they are paying for someone else / on another "
        "person's behalf (a relative's account, a friend's bill). cannot_afford is \"true\" when the "
        "user says they can't pay the amount, can't afford it, want to pay in parts/installments/EMIs, "
        "or asks to split or break up the payment. installments is \"5\" or \"10\" when the user "
        "chooses one of those plans (\"five installments\", \"10 parts\", \"the ten one\")."
    )

    def _extract_anthropic(self, user_prompt: str) -> _LLMExtraction:
        # Plain completion with prompted JSON + an assistant prefill.
        # (Constrained decoding via output_format was measured at 45-60s per
        # call / intermittent "Schema is too complex" 400s even for a flat
        # schema — a plain Haiku call runs ~1s, and every field is re-validated
        # deterministically afterwards anyway, FR-9.)
        import anthropic

        client = self._anthropic_client()
        kwargs = dict(
            model=self.model,
            max_tokens=500,
            system=[{"type": "text", "text": self._system + self._JSON_INSTRUCTION,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[
                {"role": "user", "content": user_prompt},
                {"role": "assistant", "content": "{"},  # prefill locks the reply into JSON
            ],
        )
        if self._supports_effort(self.model):
            kwargs["output_config"] = {"effort": "low"}  # keep deep models snappy for this narrow task
        try:
            response = client.messages.create(**kwargs)
        except anthropic.APIError as exc:
            raise ExtractionUnavailable(str(exc)) from exc
        except Exception as exc:  # defensive: never let the turn crash (IR-3)
            raise ExtractionUnavailable(str(exc)) from exc
        text = "".join(block.text for block in response.content if getattr(block, "type", "") == "text")
        return self._parse_json_reply("{" + text)

    @staticmethod
    def _parse_json_reply(raw: str) -> _LLMExtraction:
        import json

        end = raw.rfind("}")
        if end == -1:
            raise ExtractionUnavailable("no JSON object in reply")
        try:
            data = json.loads(raw[: end + 1])
        except json.JSONDecodeError as exc:
            raise ExtractionUnavailable(f"malformed JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ExtractionUnavailable("reply is not a JSON object")
        known = {k: str(v) for k, v in data.items()
                 if k in _LLMExtraction.model_fields and v is not None}
        return _LLMExtraction(**known)

    def _extract_openai(self, user_prompt: str) -> _LLMExtraction:
        client = self._openai_client()
        try:
            completion = client.beta.chat.completions.parse(
                model=self.model,
                messages=[
                    {"role": "system", "content": self._system},
                    {"role": "user", "content": user_prompt},
                ],
                response_format=_LLMExtraction,
            )
            parsed = completion.choices[0].message.parsed
        except Exception as exc:
            raise ExtractionUnavailable(str(exc)) from exc
        if parsed is None:
            raise ExtractionUnavailable("no parsed output")
        return parsed


# ---------------------------------------------------------------------------
# Hybrid: LLM with deterministic backstops
# ---------------------------------------------------------------------------


class HybridExtractor:
    def __init__(self, llm: LLMExtractor, rules: Optional[RuleBasedExtractor] = None) -> None:
        self._llm = llm
        self._rules = rules or RuleBasedExtractor()

    def extract(self, text: str, hints: ExtractionHints) -> ExtractionResult:
        rule_result = self._rules.extract(text, hints)
        if not self._llm.available:
            return rule_result
        try:
            llm_result = self._llm.extract(text, hints)
        except ExtractionUnavailable:
            return rule_result  # FR-12/FR-13 graceful degradation
        # The LLM's intent verdict is authoritative for whether the user is
        # *giving* information: on question/aside turns, money and card values
        # spotted by the regex fallback are not backfilled ("what is 2+2?"
        # must not become an amount).  Identity fields still backfill — their
        # use is protected by the confirmation beats.
        skip = MONEY_CARD_FIELDS if llm_result.intent not in INFO_INTENTS else frozenset()
        merged = llm_result.merge_missing(rule_result, skip=skip)
        # Rules-path detectors backstop the situational flags in both directions.
        if rule_result.on_behalf:
            merged.on_behalf = True
        if rule_result.cannot_afford:
            merged.cannot_afford = True
        if merged.installments is None and rule_result.installments:
            merged.installments = rule_result.installments
        # Deterministic protections always win over the model (PD-21 layer 1
        # is about inputs; this keeps guard *decisions* rule-driven too).
        if rule_result.intent == "ask_account_secrets":
            merged.intent = "ask_account_secrets"
        elif rule_result.intent == "stop" and merged.intent == "other":
            merged.intent = "stop"
        if merged.dob is None and rule_result.dob_parse_status:
            merged.dob_parse_status = rule_result.dob_parse_status
        return merged


def build_default_extractor():
    """LLM-backed hybrid when a key is configured, else pure rules.

    ``EXTRACTOR_MODE=rules`` forces the deterministic extractor even with a
    key present — zero network per turn, the fastest possible voice loop.
    """
    if (os.environ.get("EXTRACTOR_MODE") or "").lower() == "rules":
        return RuleBasedExtractor()
    llm = LLMExtractor()
    if llm.available:
        return HybridExtractor(llm)
    return RuleBasedExtractor()
