#!/usr/bin/env python3
"""Watch NFL tapes for large prints and score the fade. PAPER ONLY.

Thin entry point; the logic is in `services/paper/paper/whale.py`. Run from the
repo root:  python3 scripts/paper_whale.py
Exits 3 on an incomplete pass (HTTP 429 or any failed read); watermarks are saved.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "paper"))

from paper.whale import main  # noqa: E402 - the path has to be set first

if __name__ == "__main__":
    sys.exit(main())
