"""Pytest root conftest.

Makes the repository root importable and pins the test environment to the
deterministic configuration: verbatim template replies (no LLM voicing) so
assertions are byte-stable and no test ever makes a network call.  These are
set before any agent import, and ``load_dotenv`` never overrides variables
that already exist in the environment.
"""
import os
import sys

os.environ["REPLY_STYLE"] = "template"

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
