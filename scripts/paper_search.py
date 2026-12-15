#!/usr/bin/env python3
"""Strategy search over the ledger + Kalshi snapshots. EXPLORATORY.

Writes data/paper/search/ (never data/paper/ledger.jsonl). Every row is
flagged exploratory. See services/paper/paper/search.py.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "paper"))

from paper.search import main

if __name__ == "__main__":
    sys.exit(main())
