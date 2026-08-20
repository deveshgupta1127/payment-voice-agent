"""Deterministic spelling normaliser (backend/voice/spelling.py).

Every case is a plausible ASR rendering of someone spelling a value aloud;
the normaliser must resolve all of them to the same characters, trust code
words over bare letters, honour control words, and — just as important —
recognise ordinary speech as *not* spelling so it reaches the agent.
"""
import pytest

from backend.voice.spelling import (
    SpellBuffer,
    is_plain_deny,
    is_spell_request,
    looks_like_spelling,
    spell_out,
    spell_string,
    with_spelled_readback,
)


def spelled(text: str, mode: str = "letters") -> str:
    buffer = SpellBuffer(mode)
    buffer.ingest(text)
    return buffer.assemble()


# -- the Nithin Jain case in every rendering the ASR might produce ------------

@pytest.mark.parametrize(
    "transcript",
    [
        "N as in Nancy, I, T, H, I, N. space. J, A, I, N. done.",
        "en as in nancy eye tee aitch eye en space jay ay eye en",
        "N for Nancy I for India T for Tango H for Hotel I N next word J for Japan A for Apple I N",
        "November India Tango Hotel India November space Juliet Alpha India November",
        "N-I-T-H-I-N J-A-I-N",                 # ASR joined the letters of each word
        "n.i.t.h.i.n j.a.i.n",
        "NITHIN JAIN",                          # ASR glued each word in caps
        "N. I. T. H. I. N. space J. A. I. N.",
        "capital N I T H I N space capital J A I N",
        "N as in Nithin, I, T, H, I, N, last name J as in Jain, A, I, N",
        "एन आई टी एच आई एन space जे ए आई एन",       # Devanagari letter names
        "n i t h i n space j a i n",
        "uh N, um, I... T H I N, okay, space, J A I N, that's it",
    ],
)
def test_nithin_jain_renderings(transcript):
    assert spelled(transcript) == "Nithin Jain"


def test_code_word_wins_over_bare_letter():
    # the whole point of "X as in Y": B/D are acoustically confusable, Delta is not
    assert spelled("B as in Delta") == "D"
    assert spelled("P for Tango, E as in Echo") == "Te"
    assert spelled("N as in Nancy") == "N"           # agreement is a no-op


def test_any_word_after_a_connector_contributes_its_first_letter():
    assert spelled("N as in Nithin, J like Jain") == "Nj"
    assert spelled("R for Rajarajeswari") == "R"


def test_long_indian_names():
    assert spelled("R A J A R A J E S W A R I space B A L A S U B R A M A N I A M") == \
        "Rajarajeswari Balasubramaniam"
    assert spelled("P R I Y A next word A G A R W A L") == "Priya Agarwal"


def test_control_words():
    assert spelled("double L O Y D") == "Lloyd"
    assert spelled("triple A") == "Aaa"
    assert spelled("R O Y hyphen C H O W D H U R Y") == "Roy-Chowdhury"
    assert spelled("O apostrophe B R I E N") == "O'Brien"
    assert spelled("capital M small c capital D") == "McD"
    assert spelled("N I T H I M delete N") == "Nithin"
    assert spelled("N I X scratch that T") == "Nit"
    assert spelled("A B C start over N I T") == "Nit"
    assert spelled("double you A double L") == "Wall"
    assert spelled("x-ray") == "X"


def test_done_cancel_restart_flags():
    buffer = SpellBuffer()
    outcome = buffer.ingest("N I T done")
    assert outcome.done and outcome.recognized and buffer.assemble() == "Nit"
    outcome = SpellBuffer().ingest("never mind")
    assert outcome.cancel and outcome.recognized
    buffer = SpellBuffer()
    buffer.ingest("A B")
    outcome = buffer.ingest("start over")
    assert outcome.restarted and buffer.is_empty
    outcome = SpellBuffer().ingest("space")
    assert outcome.recognized and outcome.controls == 1


def test_accumulates_across_utterances_and_shows_words():
    buffer = SpellBuffer()
    buffer.ingest("N I T")
    buffer.ingest("H I N")
    buffer.ingest("space J A")
    buffer.ingest("I N")
    assert buffer.assemble() == "Nithin Jain"
    assert buffer.display_words() == [["N", "I", "T", "H", "I", "N"], ["J", "A", "I", "N"]]


# -- ordinary speech must NOT read as spelling ---------------------------------

@pytest.mark.parametrize(
    "transcript",
    [
        "my name is Nithin Jain",
        "my date of birth is 14 May 1990",
        "14 May 1990",
        "I was born in India",       # two letter-like tokens, two real words
        "yes",
        "actually the pincode is 400001",
        "can you repeat that please",
    ],
)
def test_ordinary_speech_is_not_recognized_as_spelling(transcript):
    buffer = SpellBuffer()
    outcome = buffer.ingest(transcript)
    assert not outcome.recognized


def test_digits_mode():
    assert spelled("four five three two zero one five one double one two eight three zero three six six",
                   "digits") == "45320151112830366"
    assert spelled("chaar shunya shunya shunya shunya ek", "digits") == "400001"
    assert spelled("one zero zero one done", "digits") == "1001"
    buffer = SpellBuffer("digits")
    assert not buffer.ingest("my name is Nithin").recognized
    buffer = SpellBuffer("digits")
    assert buffer.ingest("4 3 2 1").recognized and buffer.assemble() == "4321"


# -- detection helpers -----------------------------------------------------------

def test_looks_like_spelling():
    assert looks_like_spelling("N I T H I N J A I N")
    assert looks_like_spelling("N as in Nancy")
    assert looks_like_spelling("November India Tango")
    assert looks_like_spelling("bee ee en")
    assert not looks_like_spelling("my name is Nithin Jain")
    assert not looks_like_spelling("I want a card")
    assert not looks_like_spelling("yes please a")
    assert not looks_like_spelling("")


def test_is_spell_request():
    assert is_spell_request("let me spell it")
    assert is_spell_request("can I spell my name")
    assert is_spell_request("I'll go letter by letter")
    assert is_spell_request("मैं अक्षर बोलता हूँ")
    assert not is_spell_request("my name is Nithin")


@pytest.mark.parametrize("text,expected", [
    ("no", True), ("No.", True), ("nope that's wrong", True), ("nahi galat hai", True),
    ("not correct", True), ("no that's not right", True), ("गलत है", True), ("wrong spelling", True),
    ("yes", False), ("no, my name is Nithin Jain", False), ("no it's 14 May", False),
    ("no the pincode is wrong its 400002", False), ("", False),
])
def test_is_plain_deny(text, expected):
    assert is_plain_deny(text) is expected


# -- TTS read-back ---------------------------------------------------------------

def test_spell_out_and_readback():
    assert spell_out("Nithin Jain") == "N I T H I N, J A I N"
    assert spell_out("Roy-Chowdhury") == "R O Y hyphen C H O W D H U R Y"
    reply = "Let me confirm before verifying: full name Nithin Jain, date of birth 1990-05-14. Shall I verify?"
    out = with_spelled_readback(reply, "Nithin Jain")
    assert "Nithin Jain, spelled N I T H I N, J A I N, date of birth" in out
    assert ",," not in out
    # name absent from the wording (LLM voicing changed it) -> appended sentence
    out = with_spelled_readback("Shall I verify with these details?", "Nithin Jain")
    assert out.endswith("Nithin Jain, spelled N I T H I N, J A I N.")
    hi = with_spelled_readback("पुष्टि करें", "Nithin Jain", "hi-IN")
    assert "स्पेलिंग N I T H I N, J A I N" in hi


def test_split_with_previous_name():
    from backend.voice.spelling import split_with_previous_name
    assert split_with_previous_name("Nithinjain", "Nitin Jain") == "Nithin Jain"
    assert split_with_previous_name("Priyaagrawal", "Priya Agarwal") == "Priya Agrawal"
    assert split_with_previous_name("Nithin Jain", "Nitin Jain") == "Nithin Jain"   # already split
    assert split_with_previous_name("Rahulmehta", "Rahul") == "Rahulmehta"        # no boundary hint
    assert split_with_previous_name("Xyz", None) == "Xyz"
    assert split_with_previous_name("Jain", "Nitin Jain") == "Jain"               # equal length: untouched


def test_prompt_strings_exist_in_both_languages():
    for language in ("en-IN", "hi-IN"):
        for key in ("enter_name", "enter_name_after_deny", "enter_digits", "nothing_captured", "cancelled"):
            assert spell_string(language, key)
    assert spell_string("ta-IN", "enter_name") == spell_string("en-IN", "enter_name")  # fallback
