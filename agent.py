"""Assignment-mandated entry point (BR-12, SRD 3.1).

The automated evaluator imports this module directly:

    from agent import Agent

    agent = Agent()
    agent.next("Hi")   # -> {"message": "..."}

The implementation lives in ``backend/agent.py``; this shim keeps the
required interface stable at the repository root.
"""
from backend.agent import Agent

__all__ = ["Agent"]
