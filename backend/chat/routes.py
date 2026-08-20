"""Chat WebSocket endpoint (mounted into the main FastAPI app).

Protocol (one session per socket, one Agent per session):

  client -> {"type": "user", "text": "..."}
  server -> {"type": "reply", "text": "...", "meta": {
                "server_ms": ..., "extract_ms": ..., "reply_voice_ms": ...,
                "tools": [{"tool", "payload", "outcome", "ms"}, ...],
                "states": [...], "state": ..., "verified": ...,
                "intent": ..., "captured": [...], "extractor": ...,
                "reply_mode": ..., "egress_ok": ...}}

The meta block is content-free telemetry: field NAMES, states, timings and
redacted tool payloads (account id, amount, card last4) — never user values,
never record data, never a PAN.
"""
from __future__ import annotations

import asyncio
import logging
import time
from decimal import Decimal
from typing import List

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from backend.core.api_client import (
    HttpPaymentAPI,
    LookupNotFound,
    LookupSuccess,
    PaymentDeclined,
    PaymentSuccess,
    TransportFailure,
)

logger = logging.getLogger("payment_agent.chat")


def _describe(outcome) -> str:
    if isinstance(outcome, LookupSuccess):
        return "success"
    if isinstance(outcome, LookupNotFound):
        return "account_not_found"
    if isinstance(outcome, PaymentSuccess):
        return f"success ({outcome.transaction_id})"
    if isinstance(outcome, PaymentDeclined):
        return f"declined: {outcome.error_code}"
    if isinstance(outcome, TransportFailure):
        return f"transport failure: {outcome.kind}"
    return type(outcome).__name__


class TimingAPI:
    """Wraps the real API client; records redacted, timed tool calls per turn."""

    def __init__(self, inner=None) -> None:
        self._inner = inner or HttpPaymentAPI()
        self.turn_calls: List[dict] = []

    def reset_turn(self) -> None:
        self.turn_calls = []

    def lookup_account(self, account_id: str):
        started = time.perf_counter()
        outcome = self._inner.lookup_account(account_id)
        self.turn_calls.append({
            "tool": "lookup_account",
            "payload": {"account_id": account_id},
            "outcome": _describe(outcome),
            "ms": round((time.perf_counter() - started) * 1000, 1),
        })
        return outcome

    def process_payment(self, *, account_id: str, amount: Decimal, cardholder_name: str,
                        card_number: str, cvv: str, expiry_month: int, expiry_year: int):
        started = time.perf_counter()
        outcome = self._inner.process_payment(
            account_id=account_id, amount=amount, cardholder_name=cardholder_name,
            card_number=card_number, cvv=cvv, expiry_month=expiry_month, expiry_year=expiry_year,
        )
        self.turn_calls.append({
            "tool": "process_payment",
            "payload": {
                "account_id": account_id,
                "amount": float(amount) if amount is not None else None,
                "card_last4": card_number[-4:] if card_number else None,
            },
            "outcome": _describe(outcome),
            "ms": round((time.perf_counter() - started) * 1000, 1),
        })
        return outcome


def register_chat(app: FastAPI) -> None:
    @app.websocket("/ws/chat")
    async def chat_session(websocket: WebSocket) -> None:
        from backend.agent import Agent

        await websocket.accept()
        api = TimingAPI()
        agent = Agent(api=api)  # one session per connection
        loop = asyncio.get_running_loop()
        loop.run_in_executor(None, agent.warm_up)  # prime LLM caches off-path
        logger.info("chat session started")
        try:
            while True:
                data = await websocket.receive_json()
                if data.get("type") != "user":
                    continue
                text = str(data.get("text", ""))
                api.reset_turn()
                started = time.perf_counter()
                reply = await loop.run_in_executor(None, lambda: agent.next(text))
                server_ms = round((time.perf_counter() - started) * 1000, 1)
                meta = dict(agent.last_turn_debug)
                meta["server_ms"] = server_ms
                meta["tools"] = list(api.turn_calls)
                await websocket.send_json({"type": "reply", "text": reply["message"], "meta": meta})
        except WebSocketDisconnect:
            pass
        finally:
            logger.info("chat session ended")
