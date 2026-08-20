"""Spell-mode test script — the "Nithin Jain" case.

Two modes:

  python scripts/spell_test_nithin.py
      OFFLINE (no key, no network).  Drives the real Agent + TurnManager with a
      fake STT/TTS/client through the whole scenario: the ASR hears "Nitin
      Jain", the confirm beat spells it back, the caller says "no", spell mode
      opens, the caller spells N-I-T-H-I-N J-A-I-N, the agent gets ONE clean
      turn ("my full name is Nithin Jain"), re-confirms and verifies.  Then
      runs the normaliser over a dozen ASR renderings of the same spelling.
      Exit code 0 = everything held.

  python scripts/spell_test_nithin.py --live [--text "..."] [--wav file.wav]
      LIVE (needs SARVAM_API_KEY in .env).  Synthesizes the spelled utterance
      with Sarvam TTS (or reads your own 16 kHz mono PCM16 WAV), streams it
      into saaras:v3-realtime twice — once with the SPELL config (verbatim /
      en-IN / 900 ms / code-word prompt) and once with the conversation
      config — prints the raw transcripts, the normalised value and PASS/FAIL
      against "Nithin Jain".  TTS-generated speech is clean audio, so treat
      this as a wire-format + bias check, not a benchmark: record yourself
      with --wav for a real signal.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import wave
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("REPLY_STYLE", "template")  # deterministic wording offline

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

from backend.voice.spelling import SpellBuffer, spell_out  # noqa: E402
from backend.voice.stt_stream import (  # noqa: E402
    CONVERSATION_STT_CONFIG,
    SPELL_STT_CONFIG,
    STTEvent,
)

EXPECTED = "Nithin Jain"
DEFAULT_SPELLING = "N as in Nancy, I, T, H, I, N. space. J, A, I, N. done."

RENDERINGS = [
    DEFAULT_SPELLING,
    "en as in nancy eye tee aitch eye en space jay ay eye en",
    "N for Nancy I for India T for Tango H for Hotel I N next word J for Japan A for Apple I N",
    "November India Tango Hotel India November space Juliet Alpha India November",
    "N-I-T-H-I-N J-A-I-N",
    "NITHIN JAIN",
    "n. i. t. h. i. n. space j. a. i. n.",
    "capital N I T H I N space capital J A I N",
    "N as in Nithin, I, T, H, I, N, last name J as in Jain, A, I, N",
    "एन आई टी एच आई एन space जे ए आई एन",
    "uh N, um, I... T H I N, okay, space, J A I N, that's it",
    "N I T H I M delete N space J A I N",     # correction mid-way
]


def banner(title: str) -> None:
    print("\n" + "=" * 72)
    print(f"  {title}")
    print("=" * 72)


# ---------------------------------------------------------------------------
# OFFLINE: end-to-end through the real Agent + TurnManager
# ---------------------------------------------------------------------------

class _FakeSTT:
    def __init__(self):
        self.events = asyncio.Queue()
        self.configs = []

    async def send_audio(self, pcm):
        pass

    async def configure(self, **fields):
        self.configs.append(dict(fields))
        return True

    async def flush(self):
        pass

    async def close(self):
        pass


class _FakeTTS:
    def __init__(self):
        self.chunks = asyncio.Queue()
        self.spoken = []

    async def speak(self, text, language, generation):
        self.spoken.append((text, language))
        print(f"      🔊 TTS ({language}): {text}")
        await self.chunks.put((generation, b"\x00\x00"))
        await self.chunks.put((generation, None))

    async def cancel(self):
        pass

    async def close(self):
        pass


class _FakeClient:
    async def send_json(self, payload):
        kind = payload.get("type")
        if kind == "captions" and payload.get("final"):
            who = "agent" if payload.get("speaker") == "agent" else "user →agent"
            print(f"      💬 caption [{who}]: {payload['final']}")
        elif kind == "spell":
            if payload.get("active"):
                words = " · ".join("".join(w) for w in payload.get("words", [])) or "(listening…)"
                print(f"      🔤 spell panel [{payload.get('field')}]: {words}")
            else:
                print("      🔤 spell panel: closed")

    async def send_bytes(self, data):
        pass


async def _offline() -> bool:
    from agent import Agent
    from backend.core.extraction import RuleBasedExtractor
    from backend.core.states import State
    from backend.voice.turn_manager import TurnManager
    from evals.mock_api import MockPaymentAPI

    agent = Agent(api=MockPaymentAPI(), extractor=RuleBasedExtractor(), clock=lambda: date(2026, 8, 13))
    stt, tts, client = _FakeSTT(), _FakeTTS(), _FakeClient()
    manager = TurnManager(agent=agent, stt=stt, tts=tts, client=client,
                          turn_pause_s=0.02, spell_idle_s=0.06)
    task = asyncio.create_task(manager.run())
    await asyncio.sleep(0.01)
    ok = True

    async def say(text, note="", language="en-IN"):
        print(f"\n   🎤 caller says{(' (' + note + ')') if note else ''}: {text!r}")
        await stt.events.put(STTEvent("start_speech"))
        await stt.events.put(STTEvent("end_speech"))
        await stt.events.put(STTEvent("transcript", text=text, language=language, final=True))
        await asyncio.sleep(0.3)
        print(f"      ▸ agent state: {agent.state.value}   claimed name: {agent.session.provided_name!r}   "
              f"attempts used: {agent.session.counters.attempts_total}   spell mode: {'ON' if manager._spell else 'off'}")

    def check(cond, label):
        nonlocal ok
        print(f"      {'✅' if cond else '❌'} {label}")
        ok = ok and bool(cond)

    banner("OFFLINE end-to-end: Nithin Jain misheard as 'Nitin Jain'")
    await say("Hi")
    await say("my account number is ACC1001")
    await say("yes")
    check(agent.state == State.COLLECT_IDENTITY, "account looked up, identity step reached")

    await say("my name is Nitin Jain and my date of birth is 14 May 1990", note="ASR heard 'Nitin'")
    check(agent.state == State.CONFIRM_DETAILS, "confirm beat reached")
    check("N I T I N, J A I N" in tts.spoken[-1][0], "TTS read the claimed name back letter by letter")

    await say("no", note="caller rejects the spelling")
    check(manager._spell is not None and manager._spell.field == "name", "spell mode opened automatically")
    check(stt.configs and stt.configs[-1] == SPELL_STT_CONFIG,
          "STT reconfigured: mode=verbatim, language_code=en-IN, silence_duration_ms=900, code-word prompt")
    check(agent.state == State.COLLECT_IDENTITY and agent.session.provided_name == "Nitin Jain",
          "core recorded the denial (no soft-guard restart, no attempt consumed)")

    await say(DEFAULT_SPELLING, note="caller spells it")
    check(manager._spell is None, "spell session completed and closed")
    check(stt.configs[-1] == CONVERSATION_STT_CONFIG, "STT restored to conversation config")
    check(manager.last_spelled_value == EXPECTED, f"normalised value == {EXPECTED!r}")
    check(agent.session.provided_name == EXPECTED, "agent holds the corrected name")
    check(agent.state == State.CONFIRM_DETAILS, "core re-confirms with the corrected spelling")
    check("N I T H I N, J A I N" in tts.spoken[-1][0], "read-back now spells N I T H I N, J A I N")
    check(agent.session.counters.attempts_total == 0, "zero verification attempts consumed by the ASR error")

    await say("yes")
    check(agent.session.verified is True, "strict verification passed")
    check(agent.state == State.COLLECT_AMOUNT, "flow continues to the amount step")

    await manager.close()
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    return ok


def _renderings() -> bool:
    banner("Normaliser: every ASR rendering of the same spelling -> 'Nithin Jain'")
    ok = True
    for text in RENDERINGS:
        buffer = SpellBuffer("letters")
        outcome = buffer.ingest(text)
        value = buffer.assemble()
        good = value == EXPECTED
        ok = ok and good
        print(f"  {'✅' if good else '❌'} {text!r:75} -> {value!r}"
              + (f"   (unmapped: {outcome.unmapped})" if outcome.unmapped else ""))
    print(f"\n  TTS read-back form: {spell_out(EXPECTED)!r}")
    return ok


# ---------------------------------------------------------------------------
# LIVE: Sarvam TTS -> saaras:v3-realtime -> normaliser
# ---------------------------------------------------------------------------

async def _synthesize(text: str, language: str = "en-IN") -> bytes:
    from backend.voice.tts_stream import SarvamTTSStream

    tts = SarvamTTSStream()
    await tts.speak(text, language, 1)
    pcm = bytearray()
    while True:
        _gen, chunk = await asyncio.wait_for(tts.chunks.get(), 30)
        if chunk is None:
            break
        pcm.extend(chunk)
    await tts.close()
    return bytes(pcm)


def _read_wav(path: str) -> bytes:
    with wave.open(path, "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 16000:
            raise SystemExit(f"{path}: need 16 kHz mono 16-bit PCM WAV "
                             f"(got {wav.getframerate()} Hz, {wav.getnchannels()} ch, {wav.getsampwidth()*8}-bit)")
        return wav.readframes(wav.getnframes())


async def _transcribe(pcm: bytes, config: dict, label: str) -> list:
    from backend.voice.stt_stream import SarvamRealtimeSTTStream

    print(f"\n  ── {label}")
    print(f"     config: mode={config['mode']} language_code={config['language_code']} "
          f"stream_type={config['stream_type']} silence_duration_ms={config['silence_duration_ms']} "
          f"prompt={'yes' if config.get('prompt') else 'no'}")
    stt = SarvamRealtimeSTTStream(config=config)
    task = asyncio.create_task(stt.run())
    finals, errors = [], []
    started = time.time()
    while not stt.session_config and time.time() - started < 5:
        await asyncio.sleep(0.05)
        while not stt.events.empty():
            ev = stt.events.get_nowait()
            if ev.kind == "error":
                errors.append(ev.text)
    if errors:
        print(f"     ❌ {errors[0]}")
        await stt.close()
        task.cancel()
        return []
    print(f"     session.begin: mode={stt.session_config.get('mode')} lang={stt.session_config.get('language_code')} "
          f"stream={stt.session_config.get('stream_type')}")
    silence = b"\x00" * 640                      # one 20 ms frame
    for _ in range(15):
        await stt.send_audio(silence)
    for i in range(0, len(pcm), 640):            # paced at real time so VAD behaves realistically
        await stt.send_audio(pcm[i:i + 640])
        await asyncio.sleep(0.02)
    for _ in range(int(3.0 / 0.02)):
        await stt.send_audio(silence)
        await asyncio.sleep(0.02)
    deadline = time.time() + 4
    while time.time() < deadline:
        try:
            ev = await asyncio.wait_for(stt.events.get(), 0.5)
        except asyncio.TimeoutError:
            continue
        if ev.kind == "transcript" and ev.final:
            finals.append(ev.text)
            print(f"     transcript.final: {ev.text!r}  (language={ev.language})")
        elif ev.kind == "transcript":
            print(f"     partial: {ev.text!r}")
        elif ev.kind == "error":
            print(f"     ❌ {ev.text}")
    await stt.close()
    task.cancel()
    return finals


async def _live(text: str, wav: str | None) -> bool:
    key = os.environ.get("SARVAM_API_KEY", "")
    if not key or key.startswith("your_"):
        print("SARVAM_API_KEY is missing or still the placeholder — put your real key in .env for --live.")
        return False
    banner("LIVE: Sarvam TTS -> saaras:v3-realtime -> normaliser")
    if wav:
        pcm = _read_wav(wav)
        print(f"  audio: {wav} ({len(pcm)/32000:.1f}s)")
    else:
        print(f"  synthesizing with Sarvam TTS: {text!r}")
        pcm = await _synthesize(text)
        print(f"  audio: {len(pcm)/32000:.1f}s of 16 kHz PCM16")
    ok = True
    for label, config in (("SPELL config (what spell mode uses)", SPELL_STT_CONFIG),
                          ("CONVERSATION config (for comparison)", CONVERSATION_STT_CONFIG)):
        finals = await _transcribe(pcm, config, label)
        joined = " ".join(finals)
        buffer = SpellBuffer("letters")
        outcome = buffer.ingest(joined)
        value = buffer.assemble()
        good = value == EXPECTED
        print(f"     raw       : {joined!r}")
        print(f"     normalised: {value!r}   {'✅ PASS' if good else '❌ FAIL'}"
              + (f"   unmapped={outcome.unmapped}" if outcome.unmapped else ""))
        if config is SPELL_STT_CONFIG:
            ok = good
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="run against Sarvam (needs SARVAM_API_KEY)")
    parser.add_argument("--text", default=DEFAULT_SPELLING, help="spelled utterance to synthesize in --live")
    parser.add_argument("--wav", help="your own recording (16 kHz mono PCM16 WAV) instead of TTS, in --live")
    args = parser.parse_args()

    if args.live:
        ok = asyncio.run(_live(args.text, args.wav))
    else:
        ok = asyncio.run(_offline())
        ok = _renderings() and ok
    print("\n" + ("ALL GOOD ✅" if ok else "SOMETHING FAILED ❌"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
