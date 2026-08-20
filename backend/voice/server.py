"""FastAPI voice server (SRD 2.12, 3.7).

One full-duplex WebSocket per voice session at ``/ws/voice``:
  upstream    binary PCM16 mic frames + JSON {"type": "start"|"stop"}
              | {"type": "spell"} (toggle spell mode)
              | {"type": "text", "text": "..."} (typed fallback, exact input)
  downstream  binary TTS audio + JSON control events
              {"type": "interrupt"} | {"type": "captions", ...}
              | {"type": "state", ...} | {"type": "closed", ...}
              | {"type": "spell", "active": bool, "field", "words": [[...]]}

Also serves the browser front end from the repository's ``frontend/`` folder.

Run:
    python -m backend.voice.server
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("payment_agent.voice.server")

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

app = FastAPI(title="Payment Collection Voice Agent")


class _ClientTransport:
    """Adapter giving the TurnManager a minimal send interface."""

    def __init__(self, websocket: WebSocket) -> None:
        self._ws = websocket
        self._lock = asyncio.Lock()

    async def send_json(self, payload: dict) -> None:
        async with self._lock:
            await self._ws.send_json(payload)

    async def send_bytes(self, data: bytes) -> None:
        async with self._lock:
            await self._ws.send_bytes(data)


@app.websocket("/ws/voice")
async def voice_session(websocket: WebSocket) -> None:
    await websocket.accept()
    client = _ClientTransport(websocket)

    if not os.environ.get("SARVAM_API_KEY"):
        # NFR-12: fail loudly and point at the text CLI instead of dying silently.
        await client.send_json({"type": "closed", "reason": "missing_sarvam_key"})
        await websocket.close()
        return

    # Imported here so the HTTP part of the app works even if optional deps move.
    from backend.agent import Agent
    from backend.voice.stt_stream import build_stt_stream
    from backend.voice.tts_stream import SarvamTTSStream
    from backend.voice.turn_manager import TurnManager

    agent = Agent()  # one session per connection (BRD assumption 1)
    stt = build_stt_stream()  # SARVAM_STT_API=realtime (default; spell mode) | legacy
    tts = SarvamTTSStream()
    manager = TurnManager(agent=agent, stt=stt, tts=tts, client=client)

    async def tts_keepalive() -> None:
        # Keeps the reused Bulbul socket warm between turns (SRD 3.6 pings);
        # a dropped socket self-heals on the next reply anyway.
        while True:
            await asyncio.sleep(15)
            await tts.keepalive()

    stt_task = asyncio.create_task(stt.run())
    manager_task = asyncio.create_task(manager.run())
    keepalive_task = asyncio.create_task(tts_keepalive())
    # Prime the LLM prompt cache while the caller is still drawing breath.
    asyncio.get_running_loop().run_in_executor(None, agent.warm_up)
    logger.info("voice session started")

    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if (data := message.get("bytes")) is not None:
                await manager.handle_client_audio(data)
            elif (text := message.get("text")) is not None:
                try:
                    control = json.loads(text)
                except json.JSONDecodeError:
                    continue
                kind = control.get("type") if isinstance(control, dict) else None
                if kind == "stop":
                    break
                if kind in ("spell", "text"):
                    # spell button / typed fallback (SRD 3.7 additions); the
                    # manager owns the turn lock, so run it as its own task
                    asyncio.create_task(manager.handle_client_control(control))
                # {"type": "start"} needs no server action: audio is already
                # streaming from the client's ring prebuffer (PD-17).
    except WebSocketDisconnect:
        pass
    finally:
        logger.info("voice session ending")
        await manager.close()
        await stt.close()
        await tts.close()
        for task in (stt_task, manager_task, keepalive_task):
            task.cancel()
        # No raw audio was ever written to disk (FR-54 / NFR-11).


# Chat UI shares this server: same Agent core, different transport.
from backend.chat.routes import register_chat  # noqa: E402

register_chat(app)

# Static front end (mounted last so /ws/* win the route match).
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


def main() -> None:
    import uvicorn

    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass
    host = os.environ.get("VOICE_SERVER_HOST", "127.0.0.1")
    port = int(os.environ.get("VOICE_SERVER_PORT", "8000"))
    base = f"http://{host}:{port}"
    voice_ready = bool(os.environ.get("SARVAM_API_KEY"))
    print("\n" + "=" * 62)
    print(f"  {os.environ.get('AGENT_NAME', 'Mira')} - Payment Assistant server")
    print("-" * 62)
    print(f"  Chat UI  : {base}/chat.html")
    print(f"  Voice UI : {base}/  ({'ready' if voice_ready else 'disabled - set SARVAM_API_KEY'})")
    print(f"  Landing  : {base}/home.html")
    print("-" * 62)
    print("  Ctrl-C to stop")
    print("=" * 62 + "\n", flush=True)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
