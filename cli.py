"""Launcher for the interactive text REPL (BR-16, FR-38).

Usage:
    python cli.py            # LLM-backed extraction when a key is configured
    python cli.py --rules    # force the deterministic rule-based extractor
"""
import sys

from backend.cli import main

if __name__ == "__main__":
    sys.exit(main())
