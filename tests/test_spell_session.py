"""Voice-plane spell mode end to end: TurnManager + the real Agent (rule
extractor, template replies, offline mock API) with fake STT / TTS / client.

The headline scenario is the assignment's Nithin Jain account heard by the
ASR as "Nitin Jain": the confirm beat reads the name back letter by letter,
the caller says "no", spell mode opens, the caller spells "N as in Nancy, I,
T, H, I, N, space, J, A, I, N, done", the agent receives ONE clean text turn
("my full name is Nithin Jain"), re-confirms with the corrected spelling and
verifies — with zero verification attempts consumed by the ASR error.
"""
import asyncio
from datetime import date

import pytest

from agent import Agent
from backend.core.extraction import RuleBasedExtractor
from backend.core.states import State
from backend.voice.stt_stream import CONVERSATION_STT_CONFIG, SPELL_STT_CONFIG, STTEvent
from backend.voice.turn_manager import TurnManager
from evals.mock_api import MockPaymentAPI

TODAY = date(2026, 8, 13)


# -- fakes -----------------------------------------------------------------------

class FakeSTT:
    def __init__(self):
        self.events: asyncio.Queue = asyncio.Queue()
        self.configs = []      # every configure(**fields) call, in order
        self.audio = []

    async def send_audio(self, pcm):
        self.audio.append(pcm)

    async def configure(self, **fields):
        self.configs.append(dict(fields))
        return True

    async def flush(self):
        pass

    async def close(self):
        pass


class FakeTTS:
    def __init__(self):
        self.chunks: asyncio.Queue = asyncio.Queue()
        self.spoken = []       # (tts_text, language, generation)
        self.cancels = 0

    async def speak(self, text, language, generation):
        self.spoken.append((text, language, generation))
        await self.chunks.put((generation, b"\x00\x00"))
        await self.chunks.put((generation, None))

    async def cancel(self):
        self.cancels += 1

    async def close(self):
        pass


class FakeClient:
    def __init__(self):
        self.json = []
        self.bytes = []

    async def send_json(self, payload):
        self.json.append(payload)

    async def send_bytes(self, data):
        self.bytes.append(data)

    # helpers
    def spell_statuses(self):
        return [m for m in self.json if m.get("type") == "spell"]

    def user_turns(self):
        return [m["final"] for m in self.json if m.get("type") == "captions" and m.get("final") and m.get("speaker") == "user"]

    def agent_lines(self):
        return [m["final"] for m in self.json if m.get("type") == "captions" and m.get("final") and m.get("speaker") == "agent"]


class Harness:
    """Runs a TurnManager with short timers and drives it with STT events."""

    def __init__(self, spell_auto=True):
        self.api = MockPaymentAPI()
        self.agent = Agent(api=self.api, extractor=RuleBasedExtractor(), clock=lambda: TODAY)
        self.stt = FakeSTT()
        self.tts = FakeTTS()
        self.client = FakeClient()
        self.manager = TurnManager(
            agent=self.agent, stt=self.stt, tts=self.tts, client=self.client,
            turn_pause_s=0.02, spell_idle_s=0.06, spell_auto=spell_auto, spell_readback=True,
            final_grace_s=0.08,
        )
        self._task = None

    async def __aenter__(self):
        self._task = asyncio.create_task(self.manager.run())
        await asyncio.sleep(0.01)
        return self

    async def __aexit__(self, *exc):
        await self.manager.close()
        self._task.cancel()
        try:
            await self._task
        except (asyncio.CancelledError, Exception):
            pass

    async def say(self, text, language="en-IN", settle=0.25):
        """One utterance the way the STT stream delivers it, then let the
        merge window, the agent turn and (if any) the spell idle timer run."""
        await self.stt.events.put(STTEvent("start_speech"))
        await self.stt.events.put(STTEvent("end_speech"))
        await self.stt.events.put(STTEvent("transcript", text=text, language=language, final=True))
        await asyncio.sleep(settle)

    async def say_realtime(self, text, language="en-IN", settle=0.25, final=True):
        """The realtime endpoint's shape: interims while speaking, speech_end,
        then (normally) the final a little later."""
        await self.stt.events.put(STTEvent("start_speech"))
        words = text.split()
        for cut in (max(1, len(words) // 3), max(1, (2 * len(words)) // 3)):
            await self.stt.events.put(STTEvent("transcript", text=" ".join(words[:cut]), language=language, final=False))
        await self.stt.events.put(STTEvent("end_speech"))
        await asyncio.sleep(0.01)
        if final:
            await self.stt.events.put(STTEvent("transcript", text=text, language=language, final=True))
        await asyncio.sleep(settle)

    async def reach_confirm_details(self, heard_name="Nitin Jain"):
        await self.say("Hi")
        await self.say("my account number is ACC1001")
        await self.say("yes")
        assert self.agent.state == State.COLLECT_IDENTITY
        await self.say(f"my name is {heard_name} and my date of birth is 14 May 1990")
        assert self.agent.state == State.CONFIRM_DETAILS
        assert self.agent.session.provided_name == heard_name


def run(coro):
    return asyncio.run(coro)


# -- the Nithin Jain case ------------------------------------------------------------

def test_nithin_jain_misheard_then_spelled_and_verified():
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")  # ASR heard "Nitin"

            # 1. the confirm beat's TTS spells the claimed name letter by letter
            tts_text, language, _ = h.tts.spoken[-1]
            assert "N I T I N, J A I N" in tts_text
            assert language == "en-IN"
            assert h.agent.session.counters.attempts_total == 0

            # 2. the caller rejects it -> spell mode opens automatically
            await h.say("no")
            assert h.agent.state == State.COLLECT_IDENTITY          # the core recorded the denial
            assert h.agent.session.provided_name == "Nitin Jain"      # ...without a soft-guard restart
            assert h.manager._spell is not None and h.manager._spell.field == "name"
            assert h.stt.configs[-1] == SPELL_STT_CONFIG              # verbatim / en-IN / 900 ms / prompt
            assert "letter by letter" in h.tts.spoken[-1][0]           # targeted prompt, not the generic re-ask
            assert h.client.spell_statuses()[-1]["active"] is True

            # 3. the caller spells it (one merged utterance)
            await h.say("N as in Nancy, I, T, H, I, N. space. J, A, I, N. done.")
            assert h.manager._spell is None                            # session closed
            assert h.stt.configs[-1] == CONVERSATION_STT_CONFIG        # STT restored
            assert h.client.spell_statuses()[-1]["active"] is False
            assert h.manager.last_spelled_value == "Nithin Jain"
            assert h.client.user_turns()[-1] == "my full name is Nithin Jain"   # ONE synthesized turn
            assert h.agent.state == State.CONFIRM_DETAILS
            assert h.agent.session.provided_name == "Nithin Jain"
            assert "N I T H I N, J A I N" in h.tts.spoken[-1][0]       # read back the corrected spelling
            assert h.agent.session.counters.attempts_total == 0                 # nothing cost an attempt

            # 4. confirm -> strict verification passes
            await h.say("yes")
            assert h.agent.session.verified is True
            assert h.agent.state == State.COLLECT_AMOUNT
    run(scenario())


def test_spelling_arrives_in_pieces_and_completes_on_silence():
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no")
            await h.say("N as in Nancy, I, T", settle=0.03)   # still inside the idle window
            await h.say("H, I, N", settle=0.03)
            await h.say("space, J, A, I, N", settle=0.3)      # ...then silence completes it
            assert h.manager.last_spelled_value == "Nithin Jain"
            assert h.agent.session.provided_name == "Nithin Jain"
            assert h.agent.state == State.CONFIRM_DETAILS
            # letters were shown live as they landed
            words = [s.get("words") for s in h.client.spell_statuses() if s.get("active")]
            assert [["N", "I", "T"]] in words
            assert [["N", "I", "T", "H", "I", "N"], ["J", "A", "I", "N"]] in words
    run(scenario())


def test_forgotten_space_is_recovered_from_the_earlier_claim():
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no")
            await h.say("N I T H I N J A I N done")            # no "space" said
            assert h.manager.last_spelled_value == "Nithin Jain"   # "Jain" still matched the earlier claim
            assert h.agent.session.provided_name == "Nithin Jain"
    run(scenario())


def test_unprompted_spelling_at_identity_step():
    async def scenario():
        async with Harness() as h:
            await h.say("Hi")
            await h.say("ACC1001")
            await h.say("yes")
            assert h.agent.state == State.COLLECT_IDENTITY
            await h.say("N I T H I N space J A I N")            # just starts spelling
            assert h.agent.session.provided_name == "Nithin Jain"
            assert h.client.user_turns()[-1] == "my full name is Nithin Jain"
            assert h.agent.state == State.COLLECT_IDENTITY       # now asks for a factor
            assert h.stt.configs[-1] == CONVERSATION_STT_CONFIG
    run(scenario())


def test_ordinary_speech_in_spell_mode_falls_through_to_the_agent():
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no")
            assert h.manager._spell is not None
            # the DOB was the problem, not the name: normal correction path
            await h.say("my date of birth is 14th May 1990")
            assert h.manager._spell is None
            assert h.stt.configs[-1] == CONVERSATION_STT_CONFIG
            assert h.agent.state == State.CONFIRM_DETAILS
            assert h.agent.session.provided_name == "Nitin Jain"
            assert h.client.user_turns()[-1] == "my date of birth is 14th May 1990"
    run(scenario())


def test_deny_with_correction_inside_it_is_not_intercepted():
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no, my full name is Nithin Jain")   # carries the correction itself
            assert h.manager._spell is None
            assert h.agent.session.provided_name == "Nithin Jain"
            assert h.agent.state == State.CONFIRM_DETAILS
    run(scenario())


def test_spell_request_and_button_and_cancel():
    async def scenario():
        async with Harness() as h:
            await h.say("Hi")
            await h.say("ACC1001")
            await h.say("yes")
            await h.say("let me spell my name")
            assert h.manager._spell is not None and h.manager._spell.reason == "request"
            assert "N as in Nancy" in h.tts.spoken[-1][0]
            await h.say("never mind")
            assert h.manager._spell is None
            # button toggles it on...
            await h.manager.handle_client_control({"type": "spell"})
            await asyncio.sleep(0.02)
            assert h.manager._spell is not None and h.manager._spell.reason == "button"
            assert h.stt.configs[-1]["mode"] == "verbatim"
            # ...and off again
            await h.manager.handle_client_control({"type": "spell"})
            await asyncio.sleep(0.02)
            assert h.manager._spell is None
            assert h.stt.configs[-1] == CONVERSATION_STT_CONFIG
    run(scenario())


def test_typed_fallback_is_exact_and_bypasses_stt():
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no")
            assert h.manager._spell is not None
            await h.manager.handle_client_control({"type": "text", "text": "my full name is Nithin Jain"})
            await asyncio.sleep(0.1)
            assert h.manager._spell is None                     # typing ends the spell session
            assert h.agent.session.provided_name == "Nithin Jain"
            assert h.agent.state == State.CONFIRM_DETAILS
            await h.manager.handle_client_control({"type": "text", "text": "yes"})
            await asyncio.sleep(0.1)
            assert h.agent.session.verified is True
    run(scenario())


def test_digits_spell_mode_for_pincode():
    async def scenario():
        async with Harness() as h:
            await h.say("Hi")
            await h.say("ACC1001")
            await h.say("yes")
            await h.say("my name is Nithin Jain")
            assert h.agent.state == State.COLLECT_IDENTITY
            await h.say("pincode")                               # picks the method -> asked for it
            await h.manager.handle_client_control({"type": "spell"})
            await asyncio.sleep(0.02)
            assert h.manager._spell is not None and h.manager._spell.field == "digits"
            assert h.stt.configs[-1]["mode"] == "verbatim"
            assert "digits" in h.tts.spoken[-1][0]
            await h.say("four zero zero zero zero one done")
            assert h.manager._spell is None
            assert h.client.user_turns()[-1] == "400001"
            assert h.agent.session.provided_factors["pincode"] == "400001"
            assert h.agent.state == State.CONFIRM_DETAILS
            await h.say("yes")
            assert h.agent.session.verified is True
    run(scenario())


def test_digits_spell_mode_for_dob_is_formatted_as_a_date():
    async def scenario():
        async with Harness() as h:
            await h.say("Hi")
            await h.say("ACC1001")
            await h.say("yes")
            await h.say("my name is Nithin Jain")
            await h.say("date of birth")
            await h.manager.handle_client_control({"type": "spell"})
            await asyncio.sleep(0.02)
            assert h.manager._spell is not None and h.manager._spell.field == "digits"
            await h.say("one four zero five one nine nine zero done")
            assert h.client.user_turns()[-1] == "my date of birth is 14-05-1990"
            assert h.agent.session.provided_factors["dob"] == "1990-05-14"
            assert h.agent.state == State.CONFIRM_DETAILS
    run(scenario())


def test_hindi_caller_keeps_hindi_replies_through_spell_mode():
    async def scenario():
        async with Harness() as h:
            await h.say("नमस्ते", language="hi-IN")
            await h.say("मेरा अकाउंट ACC1001 है", language="hi-IN")
            await h.say("हाँ", language="hi-IN")
            assert h.agent.state == State.COLLECT_IDENTITY
            assert h.agent.session.detected_language == "hi-IN"
            # (the STT-detected language, not the script, drives the reply language — FR-49)
            await h.say("my name is Nitin Jain and my date of birth is 14 May 1990", language="hi-IN")
            assert h.agent.state == State.CONFIRM_DETAILS
            assert h.agent.session.detected_language == "hi-IN"
            await h.say("नहीं", language="hi-IN")
            assert h.manager._spell is not None
            assert h.tts.spoken[-1][1] == "hi-IN"                # the spell prompt is in Hindi
            assert "अक्षर" in h.tts.spoken[-1][0]
            # spelled letters arrive as en-IN (STT forced to Latin) — reply stays Hindi
            await h.say("N as in Nancy I T H I N space J A I N done", language="en-IN")
            assert h.agent.session.provided_name == "Nithin Jain"
            assert h.agent.session.detected_language == "hi-IN"
            assert h.tts.spoken[-1][1] == "hi-IN"
    run(scenario())


def test_realtime_interims_never_duplicate_the_final():
    """Regression: interim + final for one utterance must yield ONE turn,
    not "my name is … my name is …"."""
    async def scenario():
        async with Harness() as h:
            await h.say_realtime("Hi")
            await h.say_realtime("my account number is ACC1001")
            await h.say_realtime("yes")
            before = len(h.client.user_turns())
            await h.say_realtime("my name is Nitin Jain and my date of birth is 14 May 1990")
            turns = h.client.user_turns()
            assert len(turns) == before + 1
            assert turns[-1] == "my name is Nitin Jain and my date of birth is 14 May 1990"
            assert h.agent.session.provided_name == "Nitin Jain"
            assert h.agent.state == State.CONFIRM_DETAILS
            # and the same holds while spelling
            await h.say_realtime("no")
            assert h.manager._spell is not None
            await h.say_realtime("N as in Nancy I T H I N space J A I N done")
            assert h.manager.last_spelled_value == "Nithin Jain"
            assert h.client.user_turns()[-1] == "my full name is Nithin Jain"
    run(scenario())


def test_interim_without_a_final_is_promoted_after_the_grace_period():
    async def scenario():
        async with Harness() as h:
            await h.say_realtime("Hi", final=False, settle=0.4)   # STT never sends the final
            assert h.client.user_turns()[-1] == "Hi"               # last interim used instead
            assert h.agent.state == State.COLLECT_ACCOUNT_ID
    run(scenario())


def test_spelled_name_survives_the_soft_guard_restart():
    """Two verbal corrections, then a spelled one: the core's 3rd-correction
    soft guard restarts collection — the voice plane re-offers the exact
    spelled name into the fresh collection instead of losing it."""
    async def scenario():
        async with Harness() as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no, my full name is Nitin Jane")     # correction 1
            await h.say("no, my full name is Nitin Jani")     # correction 2
            assert h.agent.state == State.CONFIRM_DETAILS
            await h.say("let me spell it")
            assert h.manager._spell is not None
            await h.say("N as in Nancy I T H I N space J A I N done")   # correction 3 -> soft guard
            assert h.agent.session.provided_name == "Nithin Jain"
            assert h.agent.state == State.COLLECT_IDENTITY             # fresh collection, asks a factor
            assert "Nithin Jain" in h.tts.spoken[-1][0]
            assert "afresh" not in h.tts.spoken[-1][0]
            assert h.client.user_turns().count("my full name is Nithin Jain") == 1
            await h.say("my date of birth is 14 May 1990")
            assert h.agent.state == State.CONFIRM_DETAILS
            await h.say("yes")
            assert h.agent.session.verified is True
    run(scenario())


def test_auto_entry_can_be_disabled():
    async def scenario():
        async with Harness(spell_auto=False) as h:
            await h.reach_confirm_details("Nitin Jain")
            await h.say("no")
            assert h.manager._spell is None
            assert h.agent.state == State.COLLECT_IDENTITY
    run(scenario())
