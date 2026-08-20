"""Core package for the payment collection agent (text plane).

The modules here implement everything that is deterministic and
security-relevant: the state machine, validators, verification, the sealed
account record, redaction/egress filtering, API access and response
templates.  The LLM is confined to `extraction.py` and is used for natural
language understanding only (SRD 1.2).
"""
