"""Turn orchestration: STT events -> Agent.next() -> TTS -> client, with
VAD-driven barge-in (FR-47..FR-55, PD-19) and a voice-only *spell mode*.

The manager is transport-agnostic: it talks to the browser through a small
``ClientTransport`` protocol (send_json / send_bytes), to Sarvam through the
stream objects, and to the agent strictly through ``set_language`` +
``next(transcript)`` — the text core stays untouched (SRD 1.2).

Guarantees implemented here:
  * only FINAL transcripts reach the agent; partials feed captions (FR-48)
  * utterance merging: fragments spoken within the turn-pause window are
    stitched into one agent turn, so mid-sentence thinking pauses don't
    produce premature replies
  * barge-in: a START_SPEECH during playback immediately sends ``interrupt``,
    stops forwarding, and cancels the in-flight synthesis; a ~250 ms
    protected window after playback start ignores echo-triggered false
    interrupts (FR-51)
  * the detected language of each final utterance selects the reply language
    and the TTS target (FR-49)
  * captions pass card-data redaction before leaving the server (FR-54, BR-22)
  * per-stage latency timings are logged, content-free (FR-55)

Spell mode (names must match the record exactly, FR-22/23, and general ASR
is unreliable on isolated letters):
  * entered by the client's "Spell it out" button, by asking ("spell it"),
    by simply starting to spell, or automatically when the caller rejects
    the identity confirmation ("no") — the case where the ASR most likely
    misheard the name (Nithin/Nitin);
  * while active the STT is reconfigured (raw ``verbatim`` transcript,
    Latin-only output, patient endpointing, code-word prompt — see
    ``stt_stream.SPELL_STT_CONFIG``), utterances are folded into a
    ``SpellBuffer`` instead of reaching the agent, and the letters are shown
    live in the UI; ordinary speech said in spell mode is detected and
    passed to the agent normally;
  * "done" (or a short silence) submits ONE synthesized text turn the
    unchanged core already understands ("my full name is Nithin Jain");
    the core's own confirmation beat then runs, and its TTS read-back
    spells the claimed name letter by letter so a misheard name is caught
    at zero attempt cost (PD-14);
  * typed text from the client's fallback box is an exact-input path that
    bypasses STT entirely.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Callable, List, Optional, Protocol

from backend.core.redaction import redact_for_captions
from backend.core.states import State, TERMINAL_STATES

from .audio import PROTECTED_WINDOW_S
from .spelling import (
    SpellBuffer,
    is_plain_deny,
    is_spell_request,
    looks_like_spelling,
    spell_string,
    split_with_previous_name,
    with_spelled_readback,
)
from .stt_stream import (
    CONVERSATION_STT_CONFIG,
    SPELL_DIGITS_STT_CONFIG,
    SPELL_STT_CONFIG,
    STTEvent,
)

logger = logging.getLogger("payment_agent.voice.turns")


def make_speakable(text: str, language: str = "en-IN") -> str:
    """Rewrite a chat-formatted reply into natural speech for TTS.

    Chat conventions read terribly aloud: "(yes/no)" becomes "yes by no",
    emoji get narrated, "ACC1001" turns into a word.  Captions keep the
    original text; only the TTS input goes through this.
    """
    or_word = " या " if language.startswith("hi") else " or "
    out = text.replace("✅", "")
    out = out.replace("—", ", ").replace("–", ", ")
    # account IDs: spell the letters, speak digits one by one
    out = re.sub(r"\bACC(\d+)\b", lambda m: "A C C " + " ".join(m.group(1)), out)
    # 12/27 -> "12 27" (spoken as twelve, twenty-seven)
    out = re.sub(r"(?<=\d)\s*/\s*(?=\d)", " ", out)
    # word/word -> "word or word" (yes/no, हाँ/नहीं — class includes combining
    # marks, which Python's \w excludes for Devanagari)
    out = re.sub(r"(?<=[^\s\d/])\s*/\s*(?=[^\s\d/])", or_word, out)
    out = out.replace("(", ", ").replace(")", ", ")
    out = out.replace("****", "")  # never vocalize mask asterisks
    out = re.sub(r"\s*,[\s,]*", ", ", out)
    out = re.sub(r"\s{2,}", " ", out)
    return out.strip(" ,")


class ClientTransport(Protocol):
    async def send_json(self, payload: dict) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...


class SpellSession:
    """State of one spell-mode capture (voice plane only)."""

    def __init__(self, field: str, language: str, reason: str, started_at: float) -> None:
        self.field = field                       # "name" | "digits"
        self.buffer = SpellBuffer("letters" if field == "name" else "digits")
        self.language = language                 # reply language to preserve
        self.reason = reason                     # "button" | "request" | "unprompted" | "deny"
        self.started_at = started_at
        self.utterances = 0
        self.empty_prompts = 0


class TurnManager:
    def __init__(
        self,
        agent,
        stt,
        tts,
        client: ClientTransport,
        clock=time.monotonic,
        protected_window_s: float = PROTECTED_WINDOW_S,
        turn_pause_s: Optional[float] = None,
        spell_auto: Optional[bool] = None,
        spell_idle_s: Optional[float] = None,
        spell_readback: Optional[bool] = None,
        final_grace_s: Optional[float] = None,
    ) -> None:
        self._agent = agent
        self._stt = stt
        self._tts = tts
        self._client = client
        self._clock = clock
        self._protected_window_s = protected_window_s
        # Utterance-merge grace: after a transcript lands, wait this long for
        # the user to keep going ("My account ID is … ACC … 1001"); fragments
        # arriving within the window are stitched into ONE agent turn, so
        # mid-sentence thinking pauses don't produce premature replies.
        self._turn_pause_s = (
            turn_pause_s if turn_pause_s is not None
            else float(os.environ.get("VOICE_TURN_PAUSE_S", "1.2"))
        )
        # Spell mode knobs (all voice-plane): auto-entry after a rejected
        # identity confirmation, quiet time that completes a spelling, and
        # letter-by-letter TTS read-back of the claimed name at the confirm beat.
        self._spell_auto = (
            spell_auto if spell_auto is not None
            else os.environ.get("VOICE_SPELL_AUTO", "1") not in ("0", "false", "off")
        )
        self._spell_idle_s = (
            spell_idle_s if spell_idle_s is not None
            else float(os.environ.get("VOICE_SPELL_IDLE_S", "1.5"))
        )
        self._spell_readback = (
            spell_readback if spell_readback is not None
            else os.environ.get("VOICE_SPELL_READBACK", "1") not in ("0", "false", "off")
        )

        # If the STT emits interims but no final for an utterance, the last
        # interim is promoted after this long (realtime endpoint safety net;
        # the legacy stream has no interims so this never fires there).
        self._final_grace_s = (
            final_grace_s if final_grace_s is not None
            else float(os.environ.get("VOICE_FINAL_GRACE_S", "2.0"))
        )
        self._final_grace_task: Optional[asyncio.Task] = None
        # Opt-in: log raw spell-mode utterances + the letters they mapped to,
        # for tuning letter capture (a claimed value, but still user content —
        # off by default to keep logs content-free, FR-55).
        self._spell_debug = os.environ.get("VOICE_SPELL_DEBUG", "0") not in ("0", "false", "off", "")

        self.playback_active = False
        self.protected_until = 0.0
        self._generation = 0
        self._pending_transcript: Optional[STTEvent] = None
        self._speech_ended_at = 0.0
        self._fragments: List[STTEvent] = []
        self._fragment_timer: Optional[asyncio.Task] = None
        self._turn_lock = asyncio.Lock()
        self._closed = False

        self._spell: Optional[SpellSession] = None
        self._spell_idle_task: Optional[asyncio.Task] = None
        self._pending_spell_entry: Optional[str] = None
        self.last_spelled_value: Optional[str] = None  # tests / diagnostics

    # -- client-side inputs -----------------------------------------------------

    async def handle_client_audio(self, pcm: bytes) -> None:
        """Continuous mic frames (the client streams from its prebuffer, so
        onset audio is already included — PD-17)."""
        await self._stt.send_audio(pcm)

    async def handle_client_control(self, message: dict) -> None:
        """JSON control messages beyond start/stop: the spell button and the
        typed-text fallback box."""
        kind = message.get("type")
        if kind == "spell":
            async with self._turn_lock:
                if self.playback_active:  # pressed while the agent talks = barge-in
                    await self._interrupt_playback()
                if self._spell is not None:
                    language = self._spell.language
                    await self._exit_spell_mode()
                    await self._speak(spell_string(language, "cancelled"), language)
                else:
                    await self._enter_spell_mode(reason="button")
        elif kind == "text":
            await self.handle_typed_text(str(message.get("text") or ""))

    async def handle_typed_text(self, text: str) -> None:
        """Exact-input path: typed text bypasses STT and goes straight to the
        agent (a 29-letter surname is faster typed than spelled)."""
        text = (text or "").strip()
        if not text or self._closed:
            return
        async with self._turn_lock:
            if self.playback_active:  # typing while the agent talks = barge-in
                await self._interrupt_playback()
            language = None
            if self._spell is not None:
                language = self._spell.language
                await self._exit_spell_mode()
            if language is None:
                language = getattr(getattr(self._agent, "session", None), "detected_language", None)
            await self._run_turn(STTEvent("transcript", text=text, language=language, final=True))

    async def close(self) -> None:
        self._closed = True
        if self._fragment_timer is not None:
            self._fragment_timer.cancel()
        self._cancel_spell_idle()
        self._disarm_final_grace()

    # -- main loops ----------------------------------------------------------------

    async def run(self) -> None:
        await self._send_state("listening")
        await asyncio.gather(self._pump_stt_events(), self._pump_tts_audio())

    async def _pump_stt_events(self) -> None:
        while not self._closed:
            event: STTEvent = await self._stt.events.get()
            if event.kind == "start_speech":
                await self._on_start_speech()
            elif event.kind == "end_speech":
                self._speech_ended_at = self._clock()
                if self._pending_transcript is not None:
                    # A final normally follows within a few hundred ms and
                    # supersedes the interim; promote the interim ONLY if it
                    # never comes (grace timer) — never both, or the turn
                    # would read "my name is … my name is …".
                    self._arm_final_grace()
            elif event.kind == "transcript":
                if event.final:
                    self._disarm_final_grace()
                    self._pending_transcript = None
                    await self._queue_fragment(event)
                else:
                    self._pending_transcript = event  # keep latest interim; captions only
                    await self._send_captions(partial=redact_for_captions(event.text))
            elif event.kind == "error":
                await self._client.send_json({"type": "closed", "reason": event.text})
                self._closed = True
                return

    def _arm_final_grace(self) -> None:
        self._disarm_final_grace()
        self._final_grace_task = asyncio.create_task(self._final_grace_fire())

    def _disarm_final_grace(self) -> None:
        if self._final_grace_task is not None:
            self._final_grace_task.cancel()
            self._final_grace_task = None

    async def _final_grace_fire(self) -> None:
        try:
            await asyncio.sleep(self._final_grace_s)
        except asyncio.CancelledError:
            return
        self._final_grace_task = None
        if self._pending_transcript is not None and not self._closed:
            logger.warning("no final transcript within %.1fs of end of speech; using the last interim",
                           self._final_grace_s)
            transcript, self._pending_transcript = self._pending_transcript, None
            await self._queue_fragment(transcript)

    # -- utterance merging (turn debounce) -----------------------------------

    async def _queue_fragment(self, transcript: STTEvent) -> None:
        """Collect utterance fragments; the agent turn fires only after the
        user has stayed quiet for ``turn_pause_s`` beyond the VAD endpoint."""
        if not transcript.text.strip():
            return
        self._fragments.append(transcript)
        combined = " ".join(f.text.strip() for f in self._fragments)
        await self._send_captions(partial=redact_for_captions(combined))
        if self._fragment_timer is not None:
            self._fragment_timer.cancel()
        self._fragment_timer = asyncio.create_task(self._fire_turn_after_pause())

    async def _fire_turn_after_pause(self) -> None:
        try:
            await asyncio.sleep(self._turn_pause_s)
        except asyncio.CancelledError:
            return  # user kept talking; fragments keep accumulating
        fragments, self._fragments = self._fragments, []
        if not fragments or self._closed:
            return
        merged = STTEvent(
            "transcript",
            text=" ".join(f.text.strip() for f in fragments),
            language=fragments[-1].language,  # reply language follows the latest speech (PD-18)
            final=True,
        )
        async with self._turn_lock:  # turns never overlap
            await self._dispatch(merged)

    async def _dispatch(self, transcript: STTEvent) -> None:
        """Route one merged final utterance: spell session, spell-mode entry,
        or an ordinary agent turn.  Called with the turn lock held."""
        text = transcript.text.strip()
        if not text:
            return
        if self._spell is not None:
            await self._on_spell_utterance(text)
            return
        field = self._spell_field()
        if field is not None:
            if is_spell_request(text) and not is_plain_deny(text):
                await self._send_captions(final=redact_for_captions(text), speaker="user",
                                          language=transcript.language)
                await self._enter_spell_mode(reason="request")
                return
            if field == "name" and looks_like_spelling(text):
                # the caller just started spelling on their own
                await self._send_captions(final=redact_for_captions(text), speaker="user",
                                          language=transcript.language)
                await self._enter_spell_mode(reason="unprompted", initial_text=text)
                return
            if (
                self._spell_auto and field == "name"
                and self._agent_state() == State.CONFIRM_DETAILS and is_plain_deny(text)
            ):
                # The confirm beat was rejected: the agent records the denial
                # as usual, but the caller hears a targeted "let's spell it"
                # prompt instead of the generic re-ask, and spell mode opens.
                await self._run_turn(transcript, reply_override=self._deny_reply_override)
                return
        await self._run_turn(transcript)

    async def _on_start_speech(self) -> None:
        await self._send_state("listening")
        if self._fragment_timer is not None:
            self._fragment_timer.cancel()  # the user resumed speaking mid-window
        self._cancel_spell_idle()          # ...or mid-spelling
        if not self.playback_active:
            return
        if self._clock() < self.protected_until:
            logger.debug("start_speech within protected window; ignored as echo")
            return
        await self._interrupt_playback()

    async def _interrupt_playback(self) -> None:
        # Barge-in (PD-19): stop the client, drop queued audio, cancel synthesis.
        barge_started = self._clock()
        await self._client.send_json({"type": "interrupt"})
        self.playback_active = False
        self._generation += 1  # future chunks of the old reply are dropped
        await self._tts.cancel()
        logger.info("barge-in handled in %.0f ms", (self._clock() - barge_started) * 1000)

    async def _run_turn(
        self,
        transcript: STTEvent,
        reply_override: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        text = transcript.text.strip()
        if not text:
            return
        timings = {"speech_end_to_turn_ms": round((self._clock() - self._speech_ended_at) * 1000, 1)
                   if self._speech_ended_at else None}
        message = await self._agent_turn(transcript, timings)
        await self._deliver_reply(message, reply_override, timings)

    async def _agent_turn(self, transcript: STTEvent, timings: dict, caption: bool = True) -> str:
        """Caption the user's turn and run ``Agent.next`` off the event loop."""
        text = transcript.text.strip()
        if caption:
            await self._send_captions(final=redact_for_captions(text), speaker="user", language=transcript.language)
        await self._send_state("thinking")

        # FR-49/PD-18: reply language follows this utterance's detected language.
        self._agent.set_language(transcript.language)
        agent_started = self._clock()
        loop = asyncio.get_running_loop()
        reply = await loop.run_in_executor(None, lambda: self._agent.next(text))
        timings["agent_ms"] = round(timings.get("agent_ms", 0.0) + (self._clock() - agent_started) * 1000, 1)
        return reply["message"]

    async def _deliver_reply(
        self,
        message: str,
        reply_override: Optional[Callable[[str], Optional[str]]],
        timings: dict,
    ) -> None:
        override = reply_override(message) if reply_override is not None else None
        shown = override or message
        language = self._agent.session.detected_language

        speakable = shown
        if override is None and self._spell_readback and self._agent_state() == State.CONFIRM_DETAILS:
            # Letter-by-letter read-back of the claimed name (a user-given
            # value, echoable): the caller hears "N I T I N" and can reject
            # a misheard name before it costs a verification attempt.
            name = self._claimed_name()
            if name:
                speakable = with_spelled_readback(speakable, name, language)

        entry = self._pending_spell_entry
        self._pending_spell_entry = None
        if entry is not None:
            await self._enter_spell_mode(reason=entry, speak=False)

        await self._speak(shown, language, tts_text=speakable, timings=timings)

    async def _speak(
        self,
        message: str,
        language: str,
        tts_text: Optional[str] = None,
        timings: Optional[dict] = None,
    ) -> None:
        """Caption + synthesize one agent utterance (a reply or a voice-plane
        prompt); the generation tag lets barge-in drop late audio."""
        await self._send_captions(final=redact_for_captions(message), speaker="agent")
        await self._send_state("speaking")

        self._generation += 1
        generation = self._generation
        self._tts_requested_at = self._clock()
        self._turn_timings = timings
        try:
            await self._tts.speak(make_speakable(tts_text or message, language), language, generation)
        except Exception:
            logger.exception("TTS speak failed; captions already delivered")
            await self._send_state("listening")
            if self._agent_terminal():
                await self._finish_session()

    async def _pump_tts_audio(self) -> None:
        first_chunk_of_generation = set()
        while not self._closed:
            generation, chunk = await self._tts.chunks.get()
            if generation != self._generation:
                continue  # stale audio from a cancelled reply (FR-51)
            if chunk is None:
                self.playback_active = False
                timings = getattr(self, "_turn_timings", None)
                if timings is not None:
                    timings["reply_audio_complete_ms"] = round(
                        (self._clock() - self._tts_requested_at) * 1000, 1
                    )
                    logger.info("turn timings: %s", timings)  # content-free (FR-55)
                    self._turn_timings = None
                if self._agent_terminal():
                    # The flow has ended (payment done / clean close) and the
                    # goodbye has fully streamed — end the session politely.
                    await self._finish_session()
                    return
                await self._send_state("listening")
                continue
            if generation not in first_chunk_of_generation:
                first_chunk_of_generation = {generation}
                self.playback_active = True
                self.protected_until = self._clock() + self._protected_window_s
                if getattr(self, "_turn_timings", None) is not None:
                    self._turn_timings["tts_first_chunk_ms"] = round(
                        (self._clock() - self._tts_requested_at) * 1000, 1
                    )
            await self._client.send_bytes(chunk)

    # -- spell mode -----------------------------------------------------------------

    def _agent_state(self) -> Optional[State]:
        return getattr(self._agent, "state", None)

    def _claimed_name(self) -> Optional[str]:
        session = getattr(self._agent, "session", None)
        return getattr(session, "provided_name", None) if session is not None else None

    def _spell_field(self) -> Optional[str]:
        """What a spelling would be *for* right now, from the agent's state:
        letters for names, digits for numeric fields, None when it makes no
        sense (terminal states)."""
        state = self._agent_state()
        session = getattr(self._agent, "session", None)
        if state in (State.GREETING, State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID, State.COLLECT_AMOUNT):
            return "digits"
        if state == State.COLLECT_IDENTITY:
            # name held and a factor being asked ("please tell me your pincode")
            # -> digits; otherwise the name is what needs exactness
            if session is not None and self._pending_factor() is not None:
                return "digits"
            return "name"
        if state == State.CONFIRM_DETAILS:
            return "name"
        if state == State.COLLECT_CARD:
            missing = session.missing_card_fields() if session is not None else []
            return "name" if missing[:1] == ["cardholder_name"] else "digits"
        return None

    def _pending_factor(self) -> Optional[str]:
        """The verification factor the agent is currently asking for, if any."""
        session = getattr(self._agent, "session", None)
        if session is None or not getattr(session, "provided_name", None):
            return None
        chosen = getattr(session, "chosen_factor", None)
        factors = getattr(session, "provided_factors", {}) or {}
        if chosen and not factors.get(chosen):
            return chosen
        return None

    def _deny_reply_override(self, core_message: str) -> Optional[str]:
        """After a rejected confirm beat the core re-asks generically; when the
        claimed name is still held (i.e. no soft-guard restart), replace that
        wording with the spell prompt and schedule spell-mode entry."""
        if self._agent_state() == State.COLLECT_IDENTITY and self._claimed_name():
            self._pending_spell_entry = "deny"
            language = self._agent.session.detected_language
            return spell_string(language, "enter_name_after_deny")
        return None

    async def _enter_spell_mode(self, reason: str, initial_text: Optional[str] = None,
                                speak: bool = True) -> bool:
        field = self._spell_field()
        if field is None or self._closed:
            return False
        language = getattr(getattr(self._agent, "session", None), "detected_language", None) or "en-IN"
        self._spell = SpellSession(field=field, language=language, reason=reason, started_at=self._clock())
        config = SPELL_STT_CONFIG if field == "name" else SPELL_DIGITS_STT_CONFIG
        configured = await self._stt.configure(**config)
        logger.info("spell mode entered (field=%s reason=%s stt_reconfigured=%s)", field, reason, configured)
        await self._send_spell_status()
        if initial_text:
            outcome = self._spell.buffer.ingest(initial_text)
            self._spell.utterances += 1
            await self._send_spell_status()
            if outcome.done:
                await self._complete_spell()
            else:
                self._start_spell_idle()
        elif speak:
            key = "enter_name" if field == "name" else "enter_digits"
            await self._speak(spell_string(language, key), language)
        return True

    async def _exit_spell_mode(self) -> None:
        self._cancel_spell_idle()
        if self._spell is None:
            return
        logger.info("spell mode exited (utterances=%d)", self._spell.utterances)
        self._spell = None
        await self._stt.configure(**CONVERSATION_STT_CONFIG)
        await self._send_spell_status()

    async def _on_spell_utterance(self, text: str) -> None:
        """One merged final utterance while spelling (turn lock held)."""
        session = self._spell
        assert session is not None
        outcome = session.buffer.ingest(text)
        session.utterances += 1
        if self._spell_debug:
            logger.info("spell utterance: raw=%r -> letters=%r unmapped=%s recognized=%s",
                        text, session.buffer.assemble(), outcome.unmapped, outcome.recognized)
        if not outcome.recognized:
            if is_spell_request(text):
                self._start_spell_idle()  # "let me spell it" — carry on
                return
            # Ordinary speech ("my date of birth is ..."): not a spelling,
            # hand it to the agent as a normal turn and leave spell mode.
            language = session.language
            await self._exit_spell_mode()
            await self._run_turn(STTEvent("transcript", text=text, language=language, final=True))
            return
        await self._send_spell_status()
        if outcome.cancel:
            language = session.language
            await self._exit_spell_mode()
            await self._speak(spell_string(language, "cancelled"), language)
            return
        if outcome.done:
            await self._complete_spell()
            return
        self._start_spell_idle()

    async def _complete_spell(self) -> None:
        """Submit the assembled value as ONE synthesized agent turn."""
        session = self._spell
        if session is None:
            return
        value = session.buffer.assemble().strip()
        language = session.language
        if not value:
            if session.empty_prompts == 0:
                session.empty_prompts += 1
                await self._speak(spell_string(language, "nothing_captured"), language)
                return
            await self._exit_spell_mode()  # give up quietly; the agent's prompt still stands
            return
        if session.field == "name" and " " not in value:
            # Callers often forget "space"; when correcting, the previously
            # claimed name usually still has one word right — use it as the
            # word boundary ("NITHINJAIN" + earlier "Nitin Jain" -> "Nithin Jain").
            value = split_with_previous_name(value, self._claimed_name())
        text = self._submission_text(session.field, value)
        self.last_spelled_value = value
        field = session.field
        await self._exit_spell_mode()
        # The synthesized turn carries the pre-spelling language so the reply
        # language doesn't flip because spell mode forced Latin STT output.
        event = STTEvent("transcript", text=text, language=language, final=True)
        timings = {"speech_end_to_turn_ms": round((self._clock() - self._speech_ended_at) * 1000, 1)
                   if self._speech_ended_at else None}
        had_name = bool(self._claimed_name())
        message = await self._agent_turn(event, timings)
        if (
            field == "name" and had_name
            and self._agent_state() == State.COLLECT_IDENTITY and not self._claimed_name()
        ):
            # The spelled name landed as the 3rd consecutive correction and the
            # core's soft guard (PD-14) restarted collection, discarding it.
            # The spelling is the most exact input we have and the caller would
            # only repeat it, so offer it once more into the fresh collection;
            # the caller hears the follow-up ("Thanks, X. Which would you like
            # to verify with…"), not the restart line.
            logger.info("spelled name hit the soft-guard restart; re-submitting it once")
            message = await self._agent_turn(event, timings, caption=False)
        await self._deliver_reply(message, None, timings)

    def _submission_text(self, field: str, value: str) -> str:
        """Phrase the value the way the core's extractors expect it."""
        state = self._agent_state()
        if field == "name":
            if state == State.COLLECT_CARD:
                return f"name on card is {value}"
            return f"my full name is {value}"
        if state in (State.GREETING, State.COLLECT_ACCOUNT_ID, State.CONFIRM_ACCOUNT_ID):
            return f"my account id is ACC{value}"
        if state == State.COLLECT_IDENTITY and self._pending_factor() == "dob":
            # digits said one at a time for a date: 14 05 1990 -> a form the
            # core's day-first date parser reads (FR-15)
            if len(value) == 8:
                return f"my date of birth is {value[:2]}-{value[2:4]}-{value[4:]}"
            if len(value) == 6:
                return f"my date of birth is {value[:2]}-{value[2:4]}-{value[4:]}"
            return f"my date of birth is {value}"
        return value  # bare digits: pincode / Aadhaar / card / CVV / amount by shape + state

    def _start_spell_idle(self) -> None:
        self._cancel_spell_idle()
        self._spell_idle_task = asyncio.create_task(self._spell_idle_fire())

    def _cancel_spell_idle(self) -> None:
        if self._spell_idle_task is not None:
            self._spell_idle_task.cancel()
            self._spell_idle_task = None

    async def _spell_idle_fire(self) -> None:
        try:
            await asyncio.sleep(self._spell_idle_s)
        except asyncio.CancelledError:
            return
        self._spell_idle_task = None
        async with self._turn_lock:
            if self._spell is not None and not self._closed:
                await self._complete_spell()

    async def _send_spell_status(self) -> None:
        payload: dict = {"type": "spell", "active": self._spell is not None}
        if self._spell is not None:
            words = self._spell.buffer.display_words()
            if self._spell.field == "digits" and self._agent_state() == State.COLLECT_CARD:
                # BR-22: card digits never shown in full — last 4 only
                flat = [ch for w in words for ch in w]
                masked = ["•"] * max(0, len(flat) - 4) + flat[-4:]
                words = [masked] if masked else []
            payload.update(field=self._spell.field, mode=self._spell.buffer.mode, words=words,
                           reason=self._spell.reason)
        await self._client.send_json(payload)

    # -- session completion ------------------------------------------------------------

    def _agent_terminal(self) -> bool:
        return getattr(self._agent, "state", None) in TERMINAL_STATES

    async def _finish_session(self) -> None:
        """The conversation reached its natural end (recap + thank-you spoken).
        Tell the client so it can show the completion banner and let the tail
        of the goodbye audio drain before tearing the pipeline down."""
        reason = "completed" if self._agent.state == State.CLOSED else "closed_failed"
        logger.info("conversation finished (%s); closing session", reason)
        await self._client.send_json({"type": "closed", "reason": reason})
        self._closed = True

    # -- outbound helpers -------------------------------------------------------------

    async def _send_state(self, value: str) -> None:
        await self._client.send_json({"type": "state", "value": value})

    async def _send_captions(self, partial: str = "", final: str = "", speaker: str = "user",
                             language: Optional[str] = None) -> None:
        await self._client.send_json(
            {"type": "captions", "partial": partial, "final": final, "speaker": speaker,
             "language": language or ""}
        )
