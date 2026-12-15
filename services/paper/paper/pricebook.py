"""Kalshi quotes per ticker over time, from the committed line snapshots.

`quote_at` answers "what could we have bought at, at this moment?": the latest
snapshot at or before the moment, and only if it is at most MAX_AGE old. A gap
in the collector is a skip, never a stale price. EXPLORATORY/backtest use and the
forward `timed_edge` rules share it, so both price the same way.
"""
from __future__ import annotations

import gzip
import json
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, NamedTuple

from . import sources

MAX_AGE = timedelta(minutes=30)


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) else None


class Quote(NamedTuple):
    ts: datetime
    yes_bid: float | None
    yes_ask: float | None
    no_ask: float | None

    @property
    def mid(self) -> float | None:
        if self.yes_bid is None or self.yes_ask is None or not 0 < self.yes_bid <= self.yes_ask:
            return None
        return round((self.yes_bid + self.yes_ask) / 2.0, 6)


class PriceBook:
    def __init__(self, rows: Iterable[dict], tickers: set[str] | None = None):
        quotes: dict[str, list[Quote]] = {}
        last_result: dict[str, tuple[datetime, str]] = {}
        for row in rows:
            ticker = row.get("ticker")
            if not ticker or (tickers is not None and ticker not in tickers):
                continue
            stamp = sources.parse_ts(row.get("snapshot_ts"))
            if stamp is None:
                continue
            result = row.get("result")
            if result in ("yes", "no"):
                prev = last_result.get(ticker)
                if prev is None or stamp >= prev[0]:
                    last_result[ticker] = (stamp, result)
            quotes.setdefault(ticker, []).append(
                Quote(stamp, _num(row.get("yes_bid")), _num(row.get("yes_ask")), _num(row.get("no_ask"))))
        for qs in quotes.values():
            qs.sort(key=lambda q: q.ts)
        self._quotes = quotes
        self._stamps = {t: [q.ts for q in qs] for t, qs in quotes.items()}
        self._results = {t: r for t, (_, r) in last_result.items()}

    def quote_at(self, ticker: str, t: datetime, max_age: timedelta = MAX_AGE) -> Quote | None:
        stamps = self._stamps.get(ticker)
        if not stamps:
            return None
        i = bisect_right(stamps, t) - 1
        if i < 0 or t - stamps[i] > max_age:
            return None
        return self._quotes[ticker][i]

    def results(self) -> dict[str, str]:
        return dict(self._results)


def stream(paths) -> Iterable[dict]:
    """Rows from gzipped JSONL files one at a time (the NBA files are ~39 MB gz)."""
    for path in paths:
        path = Path(path)
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rt", encoding="utf-8") as handle:  # type: ignore[operator]
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(row, dict):
                    yield row


QUOTES_DIR = Path("data/paper/quotes")


def load(sites_root: Path, sports: list[str], tickers: set[str], *, quotes_dir: Path = QUOTES_DIR) -> PriceBook:
    """The site snapshots (twice a day) plus the hub's own 15-minute pre-start quotes (closing.py)."""
    paths = [p for s in sports for p in sources.lines_files(Path(sites_root), s)]
    paths += sorted(Path(quotes_dir).glob("*.jsonl"))
    return PriceBook(stream(paths), tickers=tickers)
