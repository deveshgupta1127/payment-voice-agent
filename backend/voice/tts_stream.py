"""Sarvam Bulbul streaming TTS client (SRD 3.6).

Message flow per reply: ``config`` (when the target language changes) ->
``text`` -> ``flush``; audio chunks stream back and are tagged with the
generation number that requested them, so a barge-in cancel can discard
late-arriving audio of a superseded reply (PD-19).

``cancel()`` hard-stops the in-flight synthesis by closing the socket; the
run loop reconnects lazily for the next reply.  Wire shapes are confined to
``_config_message`` / ``_text_message`` / ``_parse_message``.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from typing import Optional, Tuple

from .audio import SAMPLE_RATE

logger = logging.getLogger("payment_agent.voice.tts")

DEFAULT_URL = "wss://api.sarvam.ai/text-to-speech/ws"
_BACKOFF_START_S = 0.5
_BACKOFF_MAX_S = 8.0

#: (generation, pcm_bytes) — pcm_bytes None marks end-of-reply
AudioChunk = Tuple[int, Optional[bytes]]


class SarvamTTSStream:
    def __init__(
        self,
        api_key: Optional[str] = None,
        url: Optional[str] = None,
        model: Optional[str] = None,
        speaker: Optional[str] = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("SARVAM_API_KEY", "")
        self._base_url = url or os.environ.get("SARVAM_TTS_URL", DEFAULT_URL)
        # bulbul:v3 verified live (2026-08-13): honors linear16 +
        # speech_sample_rate=16000 (headerless PCM), speaker "shubh".
        self._model = model or os.environ.get("SARVAM_TTS_MODEL", "bulbul:v3")
        self._speaker = speaker or os.environ.get("SARVAM_TTS_SPEAKER", "shubh")
        self.chunks: asyncio.Queue[AudioChunk] = asyncio.Queue()
        self._ws = None
        self._ws_lock = asyncio.Lock()
        self._receiver: Optional[asyncio.Task] = None
        self._configured_language: Optional[str] = None
        self._generation = 0
        self._closed = False

    # -- wire format (single place to align with current Sarvam docs) ---------

    def _config_message(self, language: str) -> str:
        return json.dumps(
            {
                "type": "config",
                "data": {
                    "model": self._model,
                    "target_language_code": language,
                    "speaker": self._speaker,
                    "output_audio_codec": "linear16",
                    # verified honored field (2026-08-13): without it the service
                    # returns 22050 Hz and playback at 16 kHz sounds slowed-down
                    "speech_sample_rate": SAMPLE_RATE,
                    "min_buffer_size": 50,
                    "max_chunk_length": 250,
                    "enable_completion_events": True,
                },
            }
        )

    @staticmethod
    def _text_message(text: str) -> str:
        return json.dumps({"type": "text", "data": {"text": text}})

    @staticmethod
    def _flush_message() -> str:
        return json.dumps({"type": "flush"})

    @staticmethod
    def _parse_message(raw: str) -> Tuple[str, Optional[bytes]]:
        """-> ("audio", pcm) | ("complete", None) | ("other", None)"""
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            return "other", None
        mtype = message.get("type")
        if mtype == "audio":
            data = (message.get("data") or {}).get("audio")
            if data:
                return "audio", base64.b64decode(data)
        if mtype in ("completion", "complete", "event") and (
            mtype != "event" or (message.get("data") or {}).get("event") == "completion"
        ):
            return "complete", None
        return "other", None

    # -- connection management ---------------------------------------------------

    async def _ensure_connected(self):
        import websockets

        if self._ws is not None:
            return self._ws
        backoff = _BACKOFF_START_S
        while not self._closed:
            try:
                headers = {"api-subscription-key": self._api_key}
                self._ws = await websockets.connect(
                    f"{self._base_url}?model={self._model}", additional_headers=headers, max_size=None
                )
                self._configured_language = None
                self._receiver = asyncio.create_task(self._receive_loop(self._ws))
                logger.info("TTS connected")
                return self._ws
            except Exception as exc:
                code = getattr(exc, "code", None)
                if code is not None and 4000 <= int(code) <= 4999:
                    logger.error("TTS closed with application code %s; not retrying", code)
                    raise
                logger.warning("TTS connect failed (%s); retrying in %.1fs", type(exc).__name__, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX_S)
        raise ConnectionError("tts closed")

    async def _receive_loop(self, ws) -> None:
        generation_at_start = self._generation
        try:
            async for raw in ws:
                kind, payload = self._parse_message(raw if isinstance(raw, str) else raw.decode("utf-8", "ignore"))
                if kind == "audio":
                    await self.chunks.put((self._generation, payload))
                elif kind == "complete":
                    await self.chunks.put((self._generation, None))
        except asyncio.CancelledError:
            raise
        except Exception:
            if not self._closed and generation_at_start == self._generation:
                # transport hiccup mid-reply: end the reply so playback resolves
                await self.chunks.put((self._generation, None))

    # -- public API ------------------------------------------------------------------

    @property
    def generation(self) -> int:
        return self._generation

    async def speak(self, text: str, language: str, generation: int) -> None:
        """Stream one reply.  ``generation`` must be the manager's current
        turn generation; chunks are tagged with it downstream."""
        async with self._ws_lock:
            self._generation = generation
            ws = await self._ensure_connected()
            if self._configured_language != language:
                await ws.send(self._config_message(language))
                self._configured_language = language
            await ws.send(self._text_message(text))
            await ws.send(self._flush_message())

    async def cancel(self) -> None:
        """Barge-in: hard-stop synthesis; late chunks are dropped by generation."""
        async with self._ws_lock:
            self._generation += 1
            await self._teardown_socket()

    async def keepalive(self) -> None:
        async with self._ws_lock:
            if self._ws is not None:
                try:
                    await self._ws.send(json.dumps({"type": "ping"}))
                except Exception:
                    await self._teardown_socket()

    async def close(self) -> None:
        self._closed = True
        async with self._ws_lock:
            await self._teardown_socket()

    async def _teardown_socket(self) -> None:
        if self._receiver is not None:
            self._receiver.cancel()
            self._receiver = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
            self._configured_language = None
