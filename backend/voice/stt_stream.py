"""Sarvam Saaras streaming STT clients (SRD 3.5).

Two wire formats, one event contract.  Both emit :class:`STTEvent`s on an
asyncio queue:

    start_speech / end_speech        (VAD signals -> barge-in & endpointing)
    transcript(text, language, final)

* :class:`SarvamRealtimeSTTStream` — ``saaras:v3-realtime`` at
  ``/speech-to-text-realtime/ws`` (the endpoint Sarvam documents as
  superseding the legacy stream): interim transcripts, millisecond VAD
  tuning and — the reason it matters here — mid-stream ``config.update``,
  which is how *spell mode* swaps in a raw ``verbatim`` transcript,
  Latin-only output, patient endpointing and a code-word prompt without
  reconnecting (see ``spelling.py`` / ``turn_manager.py``).
* :class:`SarvamSTTStream` — the legacy ``saaras:v3`` stream (utterance-final
  transcripts only, parameters fixed per connection).  Kept as a fallback;
  ``configure()`` is a documented no-op there.

:func:`build_stt_stream` picks one from ``SARVAM_STT_API`` (``realtime`` |
``legacy``).  Reconnects with exponential backoff on transient closes; never
auto-retries application closes (4000-4999: auth/quota) per the SRD rules.

NOTE: the exact wire shapes live in ``_build_url`` / ``_audio_message`` /
``_parse_message`` of each class only, so aligning with a Sarvam API
revision stays a one-file change.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from .audio import SAMPLE_RATE

logger = logging.getLogger("payment_agent.voice.stt")

DEFAULT_URL = "wss://api.sarvam.ai/speech-to-text/ws"
REALTIME_URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
REALTIME_MODEL = "saaras:v3-realtime"
_BACKOFF_START_S = 0.5
_BACKOFF_MAX_S = 8.0

#: Conversation-mode settings for the realtime endpoint (query params at
#: connect time; the same keys are legal in ``config.update``).
CONVERSATION_STT_CONFIG: Dict[str, Any] = {
    "mode": "transcribe",            # normalized text in the SPOKEN language (PD-18)
    "language_code": "auto",         # automatic language detection
    "stream_type": "balanced",       # accuracy over the last ~100 ms of latency
    "silence_duration_ms": 500,      # ~0.5 s conversational endpointing
    "min_speech_duration_ms": 250,
    "prompt": "",
}

#: Spell-mode settings: raw tokens (no number/format normalization), Latin
#: output only (records are Latin script; a Devanagari "एन" can't match),
#: patient endpointing so pauses between letters don't split the utterance,
#: short-utterance friendly VAD (a lone "E" is ~200 ms), and a soft
#: terminology hint listing the code words the prompt asks users for.
SPELL_STT_PROMPT = (
    "The speaker is spelling a name letter by letter, one letter at a time, "
    "using code words: Alpha Bravo Charlie Delta Echo Foxtrot Golf Hotel India "
    "Juliet Kilo Lima Mike November Oscar Papa Quebec Romeo Sierra Tango Uniform "
    "Victor Whiskey X-ray Yankee Zulu; A for Apple, B for Bombay, D for Delhi, "
    "M for Mumbai, N for Nancy, K for Kashmir, S for Sugar, Z for Zebra. "
    "Write single letters as capital letters separated by spaces."
)
SPELL_STT_CONFIG: Dict[str, Any] = {
    "mode": "verbatim",
    "language_code": "en-IN",
    "stream_type": "balanced",
    "silence_duration_ms": 900,
    "min_speech_duration_ms": 150,
    "prompt": SPELL_STT_PROMPT,
}

#: Same idea for digit strings said one digit at a time (account IDs, PINs,
#: card numbers): raw tokens ("four five three two"), no number normalization
#: guessing at "4532" vs "45 32", patient endpointing.
SPELL_DIGITS_STT_CONFIG: Dict[str, Any] = {
    **SPELL_STT_CONFIG,
    "prompt": "The speaker is reading out a number one digit at a time: zero one two three "
              "four five six seven eight nine, sometimes 'double' or 'triple' a digit.",
}


@dataclass(frozen=True)
class STTEvent:
    kind: str                      # "start_speech" | "end_speech" | "transcript" | "error"
    text: str = ""
    language: Optional[str] = None
    final: bool = False


def build_stt_stream(**kwargs) -> "SarvamSTTStream | SarvamRealtimeSTTStream":
    """Select the STT client from ``SARVAM_STT_API`` (default ``realtime``)."""
    api = os.environ.get("SARVAM_STT_API", "realtime").strip().lower()
    if api == "legacy":
        return SarvamSTTStream(**kwargs)
    return SarvamRealtimeSTTStream(**kwargs)


class SarvamRealtimeSTTStream:
    """``saaras:v3-realtime`` websocket; audio in, events out, reconfigurable."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        url: Optional[str] = None,
        model: Optional[str] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("SARVAM_API_KEY", "")
        self._base_url = url or os.environ.get("SARVAM_STT_REALTIME_URL", REALTIME_URL)
        self._model = model or os.environ.get("SARVAM_STT_REALTIME_MODEL", REALTIME_MODEL)
        # Current desired settings; applied as query params on (re)connect and
        # pushed live through ``config.update`` when changed mid-session.
        self._config: Dict[str, Any] = dict(CONVERSATION_STT_CONFIG)
        if config:
            self._config.update(config)
        env_stream_type = os.environ.get("SARVAM_STT_STREAM_TYPE")
        if env_stream_type and not (config and "stream_type" in config):
            self._config["stream_type"] = env_stream_type
        self.events: asyncio.Queue[STTEvent] = asyncio.Queue()
        # Outbound messages (audio + control) share one ordered queue.
        self._out: asyncio.Queue[tuple] = asyncio.Queue(maxsize=1024)
        self._batch = bytearray()  # coalesce 20 ms client frames into ~100 ms messages
        self._closed = False
        self.session_config: Dict[str, Any] = {}  # echoed by session.begin (diagnostics)
        self._seen_unknown: set = set()

    # -- wire format (single place to align with current Sarvam docs) --------

    def _build_url(self) -> str:
        params = {
            "model": self._model,
            "language_code": self._config["language_code"],
            "mode": self._config["mode"],
            "stream_type": self._config["stream_type"],
            "endpointing": "vad",             # server VAD -> vad.speech_start/end events
            "encoding": "linear16",           # raw 16 kHz mono PCM16 frames
            "sample_rate": SAMPLE_RATE,
            "silence_duration_ms": self._config["silence_duration_ms"],
            "min_speech_duration_ms": self._config["min_speech_duration_ms"],
        }
        if self._config.get("prompt"):
            params["prompt"] = self._config["prompt"]
        return f"{self._base_url}?{urlencode(params)}"

    @staticmethod
    def _audio_message(pcm: bytes) -> str:
        return json.dumps({"event": "audio_input", "audio": base64.b64encode(pcm).decode("ascii")})

    @staticmethod
    def _config_message(fields: Dict[str, Any]) -> str:
        return json.dumps({"event": "config.update", **fields})

    @staticmethod
    def _flush_message() -> str:
        return json.dumps({"event": "flush"})

    def _parse_message(self, raw: str) -> Optional[STTEvent]:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            return None
        event = message.get("event")
        if event == "vad.speech_start":
            return STTEvent("start_speech")
        if event == "vad.speech_end":
            return STTEvent("end_speech")
        if event in ("transcript.partial", "transcript.final"):
            # Lenient on field names across doc revisions (text|transcript,
            # language|language_code); a spell-mode utterance forced to en-IN
            # still reports its language, the turn manager decides what to do.
            text = message.get("text") or message.get("transcript") or ""
            language = message.get("language") or message.get("language_code") or None
            if text:
                return STTEvent("transcript", text=text, language=language,
                                final=(event == "transcript.final"))
            return None
        if event == "error":
            detail = str(message.get("message", ""))[:300]
            if message.get("is_fatal"):
                logger.error("STT fatal error: %s (%s)", detail, message.get("code"))
                return STTEvent("error", text=f"stt_error ({message.get('code')}): {detail}")
            logger.warning("STT error (non-fatal): %s (%s)", detail, message.get("code"))
            return None
        if event == "session.begin":
            self.session_config = dict(message.get("config") or {})
            logger.info("STT session began (mode=%s lang=%s stream=%s)",
                        self.session_config.get("mode"), self.session_config.get("language_code"),
                        self.session_config.get("stream_type"))
            return None
        if event not in ("session.end", "pong") and event not in self._seen_unknown:
            # Diagnosable in the server log if the service adds/renames events.
            self._seen_unknown.add(event)
            logger.info("STT: ignoring unknown event type %r", event)
        return None

    # -- public API -----------------------------------------------------------

    #: ~100 ms of 16 kHz PCM16 per message.
    _BATCH_BYTES = SAMPLE_RATE * 2 // 10

    @property
    def config(self) -> Dict[str, Any]:
        return dict(self._config)

    async def send_audio(self, pcm: bytes) -> None:
        """Continuous mic audio from the client (prebuffer included)."""
        if self._closed:
            return
        self._batch.extend(pcm)
        if len(self._batch) < self._BATCH_BYTES:
            return
        chunk = bytes(self._batch)
        self._batch.clear()
        self._enqueue(True, self._audio_message(chunk))

    async def configure(self, **fields: Any) -> bool:
        """Change settings mid-session (``config.update``); returns True.

        ``mode`` / ``language_code`` / ``prompt`` / ``stream_type`` apply at
        the next utterance boundary, the ``*_ms`` VAD fields immediately —
        so calling this while the agent is speaking its prompt configures
        the user's *next* utterance.  Also remembered for reconnects.
        """
        changed = {k: v for k, v in fields.items() if self._config.get(k) != v}
        self._config.update(fields)
        if changed and not self._closed:
            self._enqueue(False, self._config_message(changed))
        return True

    async def flush(self) -> None:
        if not self._closed:
            self._enqueue(False, self._flush_message())

    async def close(self) -> None:
        self._closed = True
        await self._out.put((False, ""))  # unblock sender

    def _enqueue(self, is_audio: bool, payload: str) -> None:
        try:
            self._out.put_nowait((is_audio, payload))
        except asyncio.QueueFull:
            # Backpressure: drop the oldest message (audio, in practice).
            _ = self._out.get_nowait()
            self._out.put_nowait((is_audio, payload))

    async def run(self) -> None:
        """Connect/reconnect loop; keeps the session alive for the call."""
        import websockets

        backoff = _BACKOFF_START_S
        while not self._closed:
            try:
                headers = {"api-subscription-key": self._api_key}
                async with websockets.connect(
                    self._build_url(), additional_headers=headers, max_size=None
                ) as ws:
                    logger.info("STT connected (realtime)")
                    backoff = _BACKOFF_START_S
                    sender = asyncio.create_task(self._send_loop(ws))
                    try:
                        async for raw in ws:
                            event = self._parse_message(raw if isinstance(raw, str) else raw.decode("utf-8", "ignore"))
                            if event is not None:
                                await self.events.put(event)
                    finally:
                        sender.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                received = getattr(exc, "rcvd", None)
                code = getattr(received, "code", None) or getattr(exc, "code", None)
                reason = getattr(received, "reason", "") or ""
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if (code is not None and 4000 <= int(code) <= 4999) or status in (401, 403):
                    logger.error("STT rejected by service: code=%s status=%s reason=%r", code, status, reason)
                    await self.events.put(STTEvent("error", text=f"stt_rejected ({code or status}): {reason or 'no reason given'}"))
                    return
                if self._closed:
                    return
                logger.warning("STT connection lost (%s); reconnecting in %.1fs", type(exc).__name__, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX_S)

    async def _send_loop(self, ws) -> None:
        while True:
            _is_audio, payload = await self._out.get()
            if payload == "" and self._closed:
                return
            await ws.send(payload)


class SarvamSTTStream:
    """Legacy ``saaras:v3`` websocket; audio in, events out."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        url: Optional[str] = None,
        model: Optional[str] = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("SARVAM_API_KEY", "")
        self._base_url = url or os.environ.get("SARVAM_STT_URL", DEFAULT_URL)
        # saaras:v3 in `mode=transcribe` — verified live (2026-08-13) to keep
        # the spoken language (Hindi in -> Devanagari out, language_code set),
        # which the language-matched replies depend on (PD-18).
        self._model = model or os.environ.get("SARVAM_STT_MODEL", "saaras:v3")
        self.events: asyncio.Queue[STTEvent] = asyncio.Queue()
        self._audio_out: asyncio.Queue[bytes] = asyncio.Queue(maxsize=512)
        self._batch = bytearray()  # coalesce 20 ms client frames into ~100 ms messages
        self._closed = False

    # -- wire format (single place to align with current Sarvam docs) --------

    def _build_url(self) -> str:
        # Parameter names verified against the live service (2026-08-13):
        # snake_case is what the service reads (dash spellings are silently
        # ignored — with them, no VAD events were ever emitted). language is
        # sent in both spellings defensively; unknown params are ignored.
        params = (
            f"model={self._model}"
            "&mode=transcribe"                # saaras:v3: transcription in the SPOKEN language
            "&language_code=unknown&language-code=unknown"  # auto language detection (PD-18)
            "&vad_signals=true"               # START_SPEECH / END_SPEECH events
            "&high_vad_sensitivity=true"      # ~0.5s conversational endpointing
            "&input_audio_codec=pcm_s16le"    # raw 16 kHz mono PCM16 frames
            "&input_audio_sample_rate=16000"
        )
        return f"{self._base_url}?{params}"

    @staticmethod
    def _audio_message(pcm: bytes) -> str:
        return json.dumps(
            {
                "audio": {
                    "data": base64.b64encode(pcm).decode("ascii"),
                    "encoding": "audio/wav",  # the service's enum for PCM16 frames
                    "sample_rate": SAMPLE_RATE,
                }
            }
        )

    @staticmethod
    def _parse_message(raw: str) -> Optional[STTEvent]:
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            return None
        mtype = message.get("type")
        if mtype == "error":
            # per-message pipeline error: log and keep the session alive
            detail = (message.get("data") or {}).get("message", "")
            logger.warning("STT pipeline error: %s", detail[:300])
            return None
        if mtype == "events":
            signal = (message.get("data") or {}).get("signal_type") or message.get("signal_type")
            if signal == "START_SPEECH":
                return STTEvent("start_speech")
            if signal == "END_SPEECH":
                return STTEvent("end_speech")
            return None
        if mtype == "data":
            data = message.get("data") or {}
            transcript = data.get("transcript") or ""
            language = data.get("language_code") or data.get("language")
            # Observed live behavior: transcripts arrive once per utterance,
            # after END_SPEECH, with no is_final marker — they ARE final.
            # An explicit is_final=False (partial hypothesis) stays partial.
            final = bool(data.get("is_final", True))
            if transcript:
                return STTEvent("transcript", text=transcript, language=language, final=final)
        return None

    # -- public API -----------------------------------------------------------

    #: ~100 ms of 16 kHz PCM16 — the message size verified to transcribe well.
    _BATCH_BYTES = SAMPLE_RATE * 2 // 10

    async def send_audio(self, pcm: bytes) -> None:
        """Continuous mic audio from the client (prebuffer included).  Frames
        are coalesced into ~100 ms messages before hitting the wire."""
        if self._closed:
            return
        self._batch.extend(pcm)
        if len(self._batch) < self._BATCH_BYTES:
            return
        chunk = bytes(self._batch)
        self._batch.clear()
        try:
            self._audio_out.put_nowait(chunk)
        except asyncio.QueueFull:
            _ = self._audio_out.get_nowait()  # drop oldest under backpressure
            self._audio_out.put_nowait(chunk)

    async def configure(self, **fields) -> bool:
        """The legacy endpoint fixes its parameters per connection: spell mode
        still runs (normaliser + flow) but without the verbatim / Latin-only /
        patient-endpointing transcript settings.  Use ``SARVAM_STT_API=realtime``
        for those.  Returns False so callers can log the degradation."""
        logger.info("STT configure() ignored on the legacy endpoint (%s)", ",".join(sorted(fields)))
        return False

    async def flush(self) -> None:
        return None

    async def close(self) -> None:
        self._closed = True
        await self._audio_out.put(b"")  # unblock sender

    async def run(self) -> None:
        """Connect/reconnect loop; keeps the session alive for the call."""
        import websockets

        backoff = _BACKOFF_START_S
        while not self._closed:
            try:
                headers = {"api-subscription-key": self._api_key}
                async with websockets.connect(
                    self._build_url(), additional_headers=headers, max_size=None
                ) as ws:
                    logger.info("STT connected (legacy)")
                    backoff = _BACKOFF_START_S
                    sender = asyncio.create_task(self._send_loop(ws))
                    try:
                        async for raw in ws:
                            event = self._parse_message(raw if isinstance(raw, str) else raw.decode("utf-8", "ignore"))
                            if event is not None:
                                await self.events.put(event)
                    finally:
                        sender.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                received = getattr(exc, "rcvd", None)
                code = getattr(received, "code", None) or getattr(exc, "code", None)
                reason = getattr(received, "reason", "") or ""
                if code is not None and 4000 <= int(code) <= 4999:
                    # Application-level rejection (bad key/params/quota): the
                    # reason text names the exact cause; retrying can't fix it.
                    logger.error("STT rejected by service: code=%s reason=%r", code, reason)
                    await self.events.put(STTEvent("error", text=f"stt_rejected ({code}): {reason or 'no reason given'}"))
                    return
                if self._closed:
                    return
                logger.warning("STT connection lost (%s); reconnecting in %.1fs", type(exc).__name__, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX_S)

    async def _send_loop(self, ws) -> None:
        while True:
            pcm = await self._audio_out.get()
            if pcm == b"" and self._closed:
                return
            await ws.send(self._audio_message(pcm))
