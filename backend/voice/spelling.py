"""Deterministic spelling normaliser for the voice plane's *spell mode*.

Why this exists: a general ASR decoder has a language-model prior over words,
so isolated letters give it nothing to lean on and its errors are large
("G B D" -> "GBD" / "gee bee dee"), and the English letter set collapses into
acoustic clusters (B/C/D/E/G/P/T/V/Z, A/J/K, M/N, F/S/X).  Names on record
must match **exactly and case-sensitively** (FR-22/FR-23), so the voice
layer needs a way to capture a name letter by letter that is:

* deterministic (regex + lookup maps, microseconds, unit-testable),
* forgiving of everything the ASR might emit for a spoken letter
  ("bee", "be", "b", "B.", "Bravo", "B as in Boy", "B for Bombay"),
* biased towards **code words** — "X as in Y" trusts Y, because code words
  are multi-syllable and acoustically distant while bare letters are not.

The output is plain text the *unchanged* text core already understands
("my full name is Nithin Jain"), so nothing here touches ``backend/core``.

Public surface used by ``turn_manager.py``:

    SpellBuffer(mode="letters"|"digits").ingest(text) -> IngestOutcome
    SpellBuffer.assemble() / .display_words()
    looks_like_spelling(text) / is_spell_request(text) / is_plain_deny(text)
    spell_out(value) / with_spelled_readback(speakable, name, language)
    SPELL_STRINGS[language][key]
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

#: NATO / ICAO code words (plus common misspellings the ASR may emit).
NATO: Dict[str, str] = {
    "alfa": "a", "alpha": "a", "bravo": "b", "charlie": "c", "charly": "c", "delta": "d",
    "echo": "e", "foxtrot": "f", "fox": "f", "golf": "g", "hotel": "h", "india": "i",
    "juliet": "j", "juliett": "j", "juliette": "j", "kilo": "k", "lima": "l", "mike": "m",
    "november": "n", "oscar": "o", "papa": "p", "quebec": "q", "romeo": "r", "sierra": "s",
    "tango": "t", "uniform": "u", "victor": "v", "whiskey": "w", "whisky": "w",
    "xray": "x", "yankee": "y", "zulu": "z",
}

#: Informal code words — English telephony habits plus the ones Indian
#: callers reach for ("D for Delhi", "M for Mumbai", "K for Kashmir").
#: Deliberately limited to *established* code words: after an explicit
#: connector ("N as in Nithin") ANY word contributes its first letter, so
#: this table only needs the ones people say bare, and must not contain
#: everyday words that could turn ordinary speech into stray letters.
INFORMAL: Dict[str, str] = {
    "apple": "a", "america": "a", "amsterdam": "a", "andhra": "a", "assam": "a",
    "boy": "b", "ball": "b", "bombay": "b", "bangalore": "b", "bengaluru": "b", "baby": "b",
    "banana": "b", "bihar": "b", "bharat": "b",
    "cat": "c", "cow": "c", "chennai": "c", "calcutta": "c", "canada": "c", "cambridge": "c",
    "delhi": "d", "dog": "d", "david": "d", "doctor": "d", "denmark": "d", "dubai": "d",
    "edward": "e", "egg": "e", "elephant": "e", "england": "e", "eagle": "e",
    "frank": "f", "fish": "f", "fan": "f", "france": "f", "father": "f", "flower": "f", "friday": "f",
    "george": "g", "girl": "g", "goat": "g", "goa": "g", "germany": "g", "gujarat": "g", "gandhi": "g",
    "harry": "h", "henry": "h", "house": "h", "hyderabad": "h", "hari": "h", "horse": "h", "hospital": "h",
    "ice": "i", "item": "i", "indigo": "i", "italy": "i", "island": "i", "iceland": "i",
    "john": "j", "jack": "j", "jam": "j", "japan": "j", "jaipur": "j", "joker": "j", "jungle": "j",
    "king": "k", "kite": "k", "kashmir": "k", "kolkata": "k", "kerala": "k", "kenya": "k", "krishna": "k",
    "london": "l", "lion": "l", "lucknow": "l", "lucky": "l", "ladakh": "l", "lamp": "l",
    "mary": "m", "mother": "m", "monkey": "m", "mumbai": "m", "madras": "m", "mango": "m",
    "mexico": "m", "mohan": "m", "monday": "m",
    "nancy": "n", "nelly": "n", "nagpur": "n", "nepal": "n", "nation": "n", "nehru": "n", "norway": "n",
    "ocean": "o", "orange": "o", "odisha": "o", "orissa": "o", "oxford": "o", "owl": "o",
    "peter": "p", "paul": "p", "punjab": "p", "pune": "p", "patna": "p", "paris": "p",
    "parrot": "p", "pakistan": "p", "pencil": "p",
    "queen": "q", "quilt": "q",
    "robert": "r", "roger": "r", "rat": "r", "rajasthan": "r", "ram": "r", "rose": "r",
    "russia": "r", "rabbit": "r", "ravi": "r",
    "sam": "s", "sugar": "s", "sun": "s", "surat": "s", "sunday": "s", "sita": "s", "snake": "s",
    "school": "s", "spain": "s", "singapore": "s",
    "tom": "t", "tiger": "t", "tommy": "t", "tamil": "t", "table": "t", "tomato": "t",
    "taj": "t", "tokyo": "t", "toy": "t",
    "uncle": "u", "umbrella": "u", "usa": "u", "uttar": "u", "united": "u", "uganda": "u",
    "van": "v", "vijay": "v", "vikram": "v", "violin": "v", "village": "v", "vishnu": "v", "venus": "v",
    "william": "w", "water": "w", "window": "w", "west": "w", "wednesday": "w", "world": "w",
    "xmas": "x", "xerox": "x", "xylophone": "x", "xbox": "x",
    "yellow": "y", "york": "y", "yak": "y", "yamuna": "y", "yoga": "y", "young": "y",
    "zebra": "z", "zoo": "z", "zip": "z", "zone": "z", "zinc": "z",
}

#: Unambiguous letter-name spellings the ASR may emit for a spoken letter.
#: These are safe to treat as letters even *outside* spell mode (detection).
STRICT_LETTER_NAMES: Dict[str, str] = {
    "bee": "b", "cee": "c", "dee": "d", "ee": "e", "ef": "f", "eff": "f", "gee": "g", "jee": "g",
    "aitch": "h", "aich": "h", "haitch": "h", "ech": "h", "jay": "j", "kay": "k",
    "el": "l", "ell": "l", "em": "m", "en": "n", "pee": "p", "queue": "q", "kyu": "q",
    "ar": "r", "es": "s", "ess": "s", "tee": "t", "vee": "v", "doubleyou": "w", "doubleu": "w",
    "dabloo": "w", "dablu": "w", "dabalyu": "w", "dabliyu": "w", "ex": "x", "eks": "x",
    "zed": "z", "zee": "z",
}

#: Everything above plus spellings that are also ordinary English words —
#: inside spell mode they *are* letters ("be" = B, "you" = U, "are" = R).
LOOSE_LETTER_NAMES: Dict[str, str] = dict(STRICT_LETTER_NAMES)
LOOSE_LETTER_NAMES.update({
    "ay": "a", "aye": "a", "eh": "a", "be": "b", "bi": "b", "see": "c", "sea": "c", "si": "c",
    "de": "d", "di": "d", "ee": "e", "e": "e", "ji": "g", "eye": "i", "aai": "i", "jae": "j",
    "je": "j", "kae": "k", "ke": "k", "el": "l", "oh": "o", "pea": "p", "pe": "p", "pi": "p",
    "cue": "q", "que": "q", "kew": "q", "ar": "r", "are": "r", "aar": "r", "es": "s",
    "tea": "t", "ti": "t", "you": "u", "yu": "u", "yoo": "u", "ve": "v", "vi": "v",
    "why": "y", "wai": "y", "vai": "y", "zi": "z", "jed": "z", "zad": "z",
    # Devanagari renderings of English letter names (Hindi speakers spelling
    # English letters when the ASR was not forced to Latin output)
    "ए": "a", "बी": "b", "सी": "c", "डी": "d", "ई": "e", "एफ": "f", "जी": "g", "एच": "h",
    "आई": "i", "जे": "j", "के": "k", "एल": "l", "एम": "m", "एन": "n", "ओ": "o", "पी": "p",
    "क्यू": "q", "आर": "r", "एस": "s", "टी": "t", "यू": "u", "वी": "v", "डब्ल्यू": "w",
    "डबल्यू": "w", "एक्स": "x", "वाई": "y", "जेड": "z", "ज़ेड": "z",
})

DIGIT_WORDS: Dict[str, str] = {
    "zero": "0", "oh": "0", "o": "0", "nought": "0", "naught": "0",
    "one": "1", "won": "1", "two": "2", "to": "2", "too": "2", "three": "3", "tree": "3",
    "four": "4", "for": "4", "fore": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "ate": "8", "nine": "9",
    "shunya": "0", "ek": "1", "do": "2", "teen": "3", "tin": "3", "char": "4", "chaar": "4",
    "panch": "5", "paanch": "5", "chhe": "6", "chhah": "6", "che": "6", "saat": "7",
    "aath": "8", "nau": "9",
    "शून्य": "0", "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "पाँच": "5", "पांच": "5",
    "छह": "6", "छः": "6", "सात": "7", "आठ": "8", "नौ": "9",
}

# control vocabulary ---------------------------------------------------------

_WORD_BREAK = {"space", "gap", "__space__"}
_DOUBLE = {"double", "doubled", "twice"}
_TRIPLE = {"triple", "thrice"}
_CAPITAL = {"capital", "caps", "uppercase", "upper", "big", "capitals"}
_SMALL = {"small", "lowercase", "lower", "little"}
_HYPHEN = {"hyphen", "dash", "minus", "__hyphen__"}
_DOT = {"dot", "period", "fullstop", "point"}
_APOSTROPHE = {"apostrophe", "__apostrophe__"}
_DELETE = {"delete", "backspace", "undo", "remove", "erase", "__delete__"}
_RESTART = {"__restart__", "restart", "reset"}
_DONE = {"done", "finished", "finish", "complete", "completed", "over", "bas", "बस", "khatam",
         "khatm", "__done__", "end"}
_CANCEL = {"__cancel__", "cancel"}
#: "X as in Y" connectors (single-token forms; multiword forms are folded in
#: :func:`_tokenize`).  Hindi callers say "N for Nancy" and "N jaise Nancy".
_CONNECTORS = {"__asin__", "for", "like", "as", "jaise", "se", "से", "matlab", "means"}
_FILLERS = {
    "uh", "um", "umm", "hmm", "hm", "erm", "ah", "aa", "okay", "ok", "so", "and", "the",
    "is", "its", "it", "my", "spelling", "spelled", "spell", "letter", "letters", "then",
    "please", "yeah", "ya", "haan", "haa", "ji", "that", "thats", "this", "comma", "full",
    "name", "first", "next", "__first__", "of", "in", "with", "here", "goes", "yes",
    "hai", "है", "और", "फिर", "ठीक", "जी", "अच्छा", "मेरा", "नाम", "अब", "हाँ",
}

_PHRASES = [
    # order matters: longer / more specific first
    (r"\bstands? for\b", " __asin__ "),
    (r"\bas in\b", " __asin__ "),
    (r"\bis for\b", " __asin__ "),
    (r"\bdouble\s*-?\s*(?:you|u|yoo|yu)\b", " doubleyou "),
    (r"\bx\s*-\s*ray\b", " xray "),
    (r"\bfull ?stop\b", " dot "),
    (r"\b(?:next|new|second|another) (?:word|name|part)\b", " __space__ "),
    (r"\b(?:last|family|sur)\s?name\b", " __space__ "),
    (r"\bfirst name\b", " __first__ "),
    (r"\bstart (?:over|again|afresh)\b|\bfrom the (?:beginning|start|top)\b|\bbegin again\b|"
     r"\blet me (?:start|try) again\b|\bonce again from\b", " __restart__ "),
    (r"\b(?:scratch|take|cancel|delete|remove|erase|strike) that\b|\btake that back\b|"
     r"\bgo back one\b|\bone back\b", " __delete__ "),
    (r"\bthat'?s (?:it|all|my name|the name|the full name)\b|\bthat is (?:it|all|my name)\b|"
     r"\bthat'?s (?:the )?spelling\b|\bthe end\b|\bho gaya\b|\bहो गया\b|\bi'?m done\b|"
     r"\bi am done\b", " __done__ "),
    (r"\bnever ?mind\b|\bforget it\b|\bstop spelling\b|\bcancel spelling\b|\bleave it\b|"
     r"\brehne do\b|\bरहने दो\b|\bchhodo\b|\bछोड़ो\b|\bno spelling\b", " __cancel__ "),
]
_PHRASE_RES = [(re.compile(p, re.IGNORECASE), r) for p, r in _PHRASES]
#: Literal hyphens/dots/apostrophes in a *transcript* are ASR formatting
#: ("N-I-T", "n.i.t", "O'Brien" the ASR guessed) — separators, never
#: characters.  Only the spoken words "hyphen"/"dot"/"apostrophe" produce them.
_TOKEN_SPLIT_RE = re.compile(r"[\s,;:!?।/\\()\[\]{}\"“”‘’…\-'.]+")
_STRIP_PUNCT_RE = re.compile(r"^[.]+|[.]+$")
#: "N-I-T-H-I-N J-A-I-N" / "n.i.t.h.i.n" — the ASR joined the letters of one
#: word: keep that structure as word breaks around each group.
_JOINED_GROUP_RE = re.compile(r"(?<![\w-])([A-Za-z](?:[-.][A-Za-z]){1,})(?![\w-])")


@dataclass
class _Item:
    ch: str                      # a letter/digit, or one of "-", "'", ".", " " (word break)
    case: Optional[str] = None   # None (default rules) | "upper" | "lower"


@dataclass
class IngestOutcome:
    letters_added: int = 0
    controls: int = 0
    unmapped: List[str] = field(default_factory=list)
    done: bool = False
    cancel: bool = False
    restarted: bool = False

    @property
    def recognized(self) -> bool:
        """Does this utterance belong to the spell session?

        Yes when it is mostly spelling (more letters than unknown words), a
        pure control utterance ("space", "delete"), or done/cancel/restart.
        No means "this was ordinary speech" — "I was born in India" contains
        two letter-like tokens but two unknown words, so it is handed to the
        agent instead of being swallowed as "I I"."""
        if self.done or self.cancel or self.restarted:
            return True
        if self.letters_added > 0 and len(self.unmapped) < self.letters_added:
            return True
        return self.controls > 0 and self.letters_added == 0 and not self.unmapped


def _tokenize(text: str) -> List[str]:
    """Lower-case, fold multi-word phrases into single control tokens, split.
    ASR-joined letter groups ("N-I-T-H-I-N") become their letters wrapped in
    word breaks, so the ASR's own word structure survives."""
    lowered = text.strip().lower().replace("’", "'")
    for pattern, replacement in _PHRASE_RES:
        lowered = pattern.sub(replacement, lowered)
    lowered = _JOINED_GROUP_RE.sub(
        lambda m: " __space__ " + " ".join(re.split(r"[-.]", m.group(1))) + " __space__ ", lowered
    )
    return [raw for raw in _TOKEN_SPLIT_RE.split(lowered) if raw]


def _codeword_letter(token: str) -> Optional[str]:
    """Letter for a code word after an explicit connector: any alphabetic
    word contributes its first letter ("N as in Nithin"), tables first."""
    clean = _STRIP_PUNCT_RE.sub("", token)
    if not clean:
        return None
    if clean in NATO:
        return NATO[clean]
    if clean in INFORMAL:
        return INFORMAL[clean]
    if clean in LOOSE_LETTER_NAMES:
        return LOOSE_LETTER_NAMES[clean]
    if clean.isalpha() and clean.isascii():
        return clean[0]
    return None


class SpellBuffer:
    """Accumulates spelled letters (or digits) across utterances."""

    def __init__(self, mode: str = "letters") -> None:
        if mode not in ("letters", "digits"):
            raise ValueError(mode)
        self.mode = mode
        self.items: List[_Item] = []
        self.unmapped: List[str] = []
        self._pending_case: Optional[str] = None
        self._pending_repeat = 1

    # -- ingest ---------------------------------------------------------------

    def ingest(self, text: str) -> IngestOutcome:
        out = IngestOutcome()
        raw_tokens = _tokenize(text)
        # original-case tokens for the ALL-CAPS glue heuristic ("NITHIN")
        caps_set = {_STRIP_PUNCT_RE.sub("", t) for t in _TOKEN_SPLIT_RE.split(text.strip()) if t}
        expect_codeword = False
        anchor: Optional[int] = None  # index of the letter an "X as in Y" refers to
        i = 0
        while i < len(raw_tokens):
            tok = _STRIP_PUNCT_RE.sub("", raw_tokens[i])
            i += 1
            if not tok:
                continue

            if expect_codeword:
                expect_codeword = False
                letter = _codeword_letter(tok) if self.mode == "letters" else None
                if letter is not None:
                    if anchor is not None and anchor < len(self.items) and self.items[anchor].ch.isalpha():
                        self.items[anchor].ch = letter          # trust the code word
                    else:
                        self._append(letter, out)
                    anchor = None
                    continue
                # not a usable code word: fall through and treat normally

            if tok in _CONNECTORS:
                if self.mode == "letters" and self.items and self.items[-1].ch.isalpha():
                    expect_codeword = True
                    anchor = len(self.items) - 1
                    out.controls += 1
                    continue
                if self.mode == "letters" and tok == "__asin__":
                    expect_codeword = True
                    anchor = None
                    out.controls += 1
                    continue
                if self.mode == "digits" and tok in DIGIT_WORDS:  # "for" -> 4
                    self._append(DIGIT_WORDS[tok], out)
                    continue
                continue  # bare connector without a letter before it: filler

            if tok in _CANCEL:
                out.cancel = True
                out.controls += 1
                break
            if tok in _DONE:
                out.done = True
                out.controls += 1
                continue
            if tok in _RESTART:
                self.clear()
                out.restarted = True
                out.controls += 1
                continue
            if tok in _DELETE:
                self._delete_last()
                out.controls += 1
                continue
            if tok in _WORD_BREAK:
                self._word_break()
                out.controls += 1
                continue
            if tok == "__first__":
                if self.items:  # "first name ... " after letters exist = new word
                    self._word_break()
                    out.controls += 1
                continue
            if tok in _DOUBLE:
                self._pending_repeat = 2
                out.controls += 1
                continue
            if tok in _TRIPLE:
                self._pending_repeat = 3
                out.controls += 1
                continue
            if self.mode == "letters":
                if tok in _CAPITAL:
                    self._pending_case = "upper"
                    out.controls += 1
                    continue
                if tok in _SMALL:
                    self._pending_case = "lower"
                    out.controls += 1
                    continue
                if tok in _HYPHEN:
                    self._append_punct("-")
                    out.controls += 1
                    continue
                if tok in _DOT:
                    self._append_punct(".")
                    out.controls += 1
                    continue
                if tok in _APOSTROPHE:
                    self._append_punct("'")
                    out.controls += 1
                    continue
                letter = self._letter_for(tok)
                if letter is not None:
                    self._append(letter, out)
                    continue
                # ALL-CAPS glued letters from the ASR ("NITHIN JAIN") -> split,
                # each glued token being one word
                if tok.isascii() and tok.isalpha() and len(tok) >= 2 and tok.upper() in caps_set:
                    self._word_break()
                    for ch in tok:
                        self._append(ch, out)
                    self._word_break()
                    continue
                if tok in _FILLERS:
                    continue
                # digits are not name characters: a DOB said in name spell
                # mode must read as "not spelling" and reach the agent
                out.unmapped.append(tok)
                self.unmapped.append(tok)
                continue

            # digits mode
            if tok in DIGIT_WORDS:
                self._append(DIGIT_WORDS[tok], out)
                continue
            if tok.isdigit():
                for ch in tok:
                    self._append(ch, out)
                continue
            if tok in _FILLERS or tok in _CAPITAL or tok in _SMALL:
                continue
            out.unmapped.append(tok)
            self.unmapped.append(tok)
        return out

    def _letter_for(self, tok: str) -> Optional[str]:
        if len(tok) == 1 and tok.isascii() and tok.isalpha():
            return tok
        if tok in LOOSE_LETTER_NAMES:
            return LOOSE_LETTER_NAMES[tok]
        if tok in NATO:
            return NATO[tok]
        if tok in INFORMAL:
            return INFORMAL[tok]
        return None

    def _append(self, ch: str, out: IngestOutcome) -> None:
        for _ in range(self._pending_repeat):
            self.items.append(_Item(ch, self._pending_case))
            out.letters_added += 1
        self._pending_repeat = 1
        self._pending_case = None

    def _append_punct(self, ch: str) -> None:
        if self.items and self.items[-1].ch not in (" ",):
            self.items.append(_Item(ch))

    def _word_break(self) -> None:
        if self.items and self.items[-1].ch != " ":
            self.items.append(_Item(" "))

    def _delete_last(self) -> None:
        while self.items and self.items[-1].ch == " ":
            self.items.pop()
        if self.items:
            self.items.pop()

    def clear(self) -> None:
        self.items = []
        self.unmapped = []
        self._pending_case = None
        self._pending_repeat = 1

    # -- output ---------------------------------------------------------------

    @property
    def is_empty(self) -> bool:
        return not any(it.ch.strip() for it in self.items)

    def assemble(self) -> str:
        """Final value: Title Case per word for names (records are Title Case
        and matching is case-sensitive) unless the caller said capital/small;
        plain concatenation for digits."""
        if self.mode == "digits":
            return "".join(it.ch for it in self.items if it.ch.isdigit())
        words: List[str] = []
        current = ""
        start = True
        for it in self.items:
            if it.ch == " ":
                if current:
                    words.append(current)
                current, start = "", True
                continue
            if it.ch in "-'.":
                current += it.ch
                start = it.ch in "-'"
                continue
            ch = it.ch
            if it.case == "upper":
                ch = ch.upper()
            elif it.case == "lower":
                ch = ch.lower()
            else:
                ch = ch.upper() if start else ch.lower()
            current += ch
            start = False
        if current:
            words.append(current)
        return " ".join(words)

    def display_words(self) -> List[List[str]]:
        """Captions view: [["N","I","T","H","I","N"],["J","A"]] (letters shown
        upper-case; explicit lower-case requests shown lower-case)."""
        words: List[List[str]] = [[]]
        for it in self.items:
            if it.ch == " ":
                if words[-1]:
                    words.append([])
                continue
            if it.ch in "-'.":
                words[-1].append(it.ch)
                continue
            words[-1].append(it.ch.lower() if it.case == "lower" else it.ch.upper())
        return [w for w in words if w]


# ---------------------------------------------------------------------------
# Detection helpers (used on ordinary utterances)
# ---------------------------------------------------------------------------

_SPELL_REQUEST_RE = re.compile(
    r"\bspell\w*\b|\bletter by letter\b|\bletter[- ]wise\b|\bone letter at a time\b|"
    r"\bअक्षर\b|\bस्पेल\w*|\bspelling batao\b|\bspell kar",
    re.IGNORECASE,
)


def is_spell_request(text: str) -> bool:
    return bool(_SPELL_REQUEST_RE.search(text or ""))


def looks_like_spelling(text: str) -> bool:
    """Conservative detector for unprompted spelling in *conversation* mode:
    ≥3 letter tokens (single letters, NATO words, unambiguous letter names or
    "X as in Y" constructs) forming most of the utterance.  Ordinary speech
    with a stray "a"/"i" does not qualify."""
    tokens = [_STRIP_PUNCT_RE.sub("", t) for t in _tokenize(text or "")]
    tokens = [t for t in tokens if t]
    if not tokens:
        return False
    if "__asin__" in tokens:
        return True
    letters = 0
    core = 0
    for tok in tokens:
        if len(tok) == 1 and tok.isascii() and tok.isalpha():
            letters += 1
            if tok not in ("a", "i"):
                core += 1
        elif tok in NATO or tok in STRICT_LETTER_NAMES:
            letters += 1
            core += 1
    content = [t for t in tokens if t not in _FILLERS and not t.startswith("__")]
    return letters >= 3 and core >= 2 and letters / max(1, len(content)) >= 0.6


_DENY_CORE = {"no", "nope", "nah", "wrong", "incorrect", "nahi", "nahin", "galat", "not",
              "नहीं", "नही", "गलत", "ना"}
_DENY_FILLER = {"that's", "thats", "that", "s", "is", "it's", "its", "it", "right", "correct",
                "hai", "है", "the", "this", "name", "one", "sorry", "actually", "um", "uh",
                "no", "wrong", "incorrect", "please", "was", "spelling", "isn", "isnt", "t",
                "wasn", "doesn", "didn", "मेरा", "नाम", "वो"} | _DENY_CORE


def is_plain_deny(text: str) -> bool:
    """A bare denial with no correction inside it ("no", "no that's wrong",
    "nahi galat hai").  Anything carrying new information ("no, my name is
    ...", "no, DOB is ...") is NOT plain — the agent handles those itself."""
    tokens = [t for t in _TOKEN_SPLIT_RE.split((text or "").strip().lower().replace("’", "'")) if t]
    tokens = [t.strip(".!?-") for t in tokens]
    tokens = [t for t in tokens if t]
    if not tokens or len(tokens) > 6:
        return False
    if not any(t in _DENY_CORE for t in tokens):
        return False
    if any(ch.isdigit() for ch in text):
        return False
    return all(t in _DENY_FILLER for t in tokens)


def split_with_previous_name(value: str, previous: Optional[str]) -> str:
    """Recover a forgotten "space" from the previously claimed name.

    When a caller re-spells a name without saying "space", the earlier
    (misheard) claim usually still has one word right: if the spelled string
    starts or ends with one of its words, split there.  "NITHINJAIN" with the
    earlier "Nitin Jain" -> "Nithin Jain".  Anything else is left alone."""
    if not value or " " in value or not previous:
        return value
    words = [w for w in previous.split() if len(w) >= 2]
    if len(words) < 2:
        return value
    low = value.lower()
    for word in words:
        wl = word.lower()
        if len(low) <= len(wl):
            continue
        if low.endswith(wl):
            head, tail = value[: len(value) - len(word)], value[len(value) - len(word):]
            return f"{head[0].upper()}{head[1:]} {tail[0].upper()}{tail[1:]}"
        if low.startswith(wl):
            head, tail = value[: len(word)], value[len(word):]
            return f"{head[0].upper()}{head[1:]} {tail[0].upper()}{tail[1:]}"
    return value


# ---------------------------------------------------------------------------
# TTS read-back
# ---------------------------------------------------------------------------

_LANG_STRINGS: Dict[str, Dict[str, str]] = {
    "en-IN": {
        "enter_name": (
            "Sure — let's take your full name letter by letter. Say each letter with a word, "
            "like N as in Nancy. Say 'space' between the first name and the surname, and say "
            "'done' when you finish."
        ),
        "enter_name_after_deny": (
            "Okay, let's fix it. Please spell your full name letter by letter, with a word for "
            "each letter, like N as in Nancy. Say 'space' between the names and 'done' at the end. "
            "If a different detail was wrong, just tell me the correct one."
        ),
        "enter_digits": "Sure — say the digits one at a time, and say 'done' when you finish.",
        "nothing_captured": (
            "I didn't catch any letters. Please spell it again, one letter at a time, "
            "or type it in the box below."
        ),
        "cancelled": "Okay, no problem.",
        "readback": "spelled {spelled}",
        "hyphen": "hyphen",
        "apostrophe": "apostrophe",
    },
    "hi-IN": {
        "enter_name": (
            "ठीक है — अपना पूरा नाम एक-एक अक्षर बोलकर बताइए, हर अक्षर के साथ एक शब्द, जैसे N for Nancy। "
            "पहले नाम और सरनेम के बीच 'space' बोलिए, और अंत में 'done' बोलिए।"
        ),
        "enter_name_after_deny": (
            "ठीक है, इसे सुधार लेते हैं। कृपया अपना पूरा नाम एक-एक अक्षर बोलकर बताइए, हर अक्षर के साथ "
            "एक शब्द, जैसे N for Nancy। नामों के बीच 'space' और अंत में 'done' बोलिए। "
            "अगर कोई और जानकारी गलत थी, तो बस सही जानकारी बता दीजिए।"
        ),
        "enter_digits": "ठीक है — अंक एक-एक करके बोलिए, और अंत में 'done' बोलिए।",
        "nothing_captured": (
            "मुझे कोई अक्षर सुनाई नहीं दिया। कृपया एक-एक अक्षर फिर से बोलिए, या नीचे बॉक्स में टाइप कीजिए।"
        ),
        "cancelled": "ठीक है, कोई बात नहीं।",
        "readback": "स्पेलिंग {spelled}",
        "hyphen": "हाइफ़न",
        "apostrophe": "एपोस्ट्रोफी",
    },
}


def spell_string(language: Optional[str], key: str, **fmt) -> str:
    table = _LANG_STRINGS.get(language or "en-IN") or _LANG_STRINGS["en-IN"]
    return table[key].format(**fmt)


def spell_out(value: str, language: Optional[str] = None) -> str:
    """"Nithin Jain" -> "N I T H I N, J A I N" — the form Bulbul reads as
    letters (same convention ``make_speakable`` uses for ACC IDs)."""
    table = _LANG_STRINGS.get(language or "en-IN") or _LANG_STRINGS["en-IN"]
    words = []
    for word in value.split():
        parts = []
        for ch in word:
            if ch == "-":
                parts.append(table["hyphen"])
            elif ch == "'":
                parts.append(table["apostrophe"])
            elif ch == ".":
                continue
            else:
                parts.append(ch.upper())
        words.append(" ".join(parts))
    return ", ".join(words)


def with_spelled_readback(speakable: str, name: str, language: Optional[str] = None) -> str:
    """Insert a letter-by-letter read-back of ``name`` into TTS text (captions
    keep the plain reply).  Falls back to appending a sentence when the reply
    wording doesn't contain the name verbatim."""
    if not name or not name.strip():
        return speakable
    readback = spell_string(language, "readback", spelled=spell_out(name, language))
    if name in speakable:
        out = speakable.replace(name, f"{name}, {readback},", 1)
    else:
        out = f"{speakable.rstrip()} {name}, {readback}."
    return re.sub(r",\s*([,.?!।])", r"\1", out)
