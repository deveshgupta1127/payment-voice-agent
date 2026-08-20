"""Interactive text REPL for the agent core (BR-16, FR-38)."""
from __future__ import annotations

import argparse


def main() -> int:
    parser = argparse.ArgumentParser(description="Payment collection agent — text REPL")
    parser.add_argument("--rules", action="store_true", help="force rule-based extraction (no LLM)")
    parser.add_argument("--debug", action="store_true", help="show internal agent logs")
    args = parser.parse_args()

    # Internal telemetry (egress incidents, LLM fallbacks) is operator-facing —
    # never interleave it with the user's conversation unless asked.
    import logging

    logging.getLogger("payment_agent").setLevel(logging.DEBUG if args.debug else logging.CRITICAL)

    kwargs = {}
    if args.rules:
        from backend.core.extraction import RuleBasedExtractor

        kwargs["extractor"] = RuleBasedExtractor()

    from backend.agent import Agent

    agent = Agent(**kwargs)
    print("Payment collection agent. Type your message (Ctrl-D / Ctrl-Z or 'quit' to exit).\n")
    while True:
        try:
            user_input = input("you  > ")
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if user_input.strip().lower() in {"quit", "/quit", "/exit"}:
            break
        reply = agent.next(user_input)
        print(f"agent> {reply['message']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
