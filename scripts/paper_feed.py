#!/usr/bin/env python3
"""Pull the VPS paper feed into data/paper. PAPER ONLY; logic in services/paper/paper/feed.py.

Run from the repo root:  python3 scripts/paper_feed.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "paper"))

from paper_close import http_get  # noqa: E402 - the path has to be set first
from paper.feed import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(http_get))
