"""Capture a near-kickoff closing price for every open paper bet. PAPER ONLY.

The site collectors snapshot Kalshi twice a day, so a snapshot strictly after a
row was logged and strictly before its kickoff almost never exists and CLV
stays unmeasured. This polls Kalshi's PUBLIC read-only market endpoint (GET, no
credential, no auth header) for every open row kicking off within the next
WINDOW, and appends one observation per ticker per run to closing.jsonl. The
report merges those with the site snapshots (see `stats.closing_prices`).

The same run records the raw book (yes bid/ask, no ask) for every open row
starting within QUOTE_WINDOW (nba/nfl/cfb) into data/paper/quotes/<YYYY-MM>.jsonl, so the
timed rules (decide 6h or 1h before the start) have a price at the decision
moment; the site snapshots are only twice a day. Tickers are fetched BATCH at a
time from the public /markets?tickers= endpoint.

There is no order code path here and no POST.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import sources
from .ledger import STATUS_OPEN, Ledger, resolved

API = "https://api.elections.kalshi.com/trade-api/v2/markets?tickers={tickers}&limit=1000"
WINDOW = timedelta(minutes=45)
#: The furthest back a timed rule reads: a 1h decision's move filter looks 6h further back, and a quote
#: may be 30 min old (pricebook.MAX_AGE) -> start - 7h30m; 15 min spare for a late cron.
QUOTE_WINDOW = timedelta(hours=7, minutes=45)
#: Quotes only for the sports timed.replay prices (closing observations stay all-sport).
QUOTE_SPORTS = ("nba", "nfl", "cfb")
BATCH = 40
RETRIES = 4
SOURCE = "kalshi-public"
DEFAULT_PATH = "data/paper/closing.jsonl"
QUOTES_DIR = "data/paper/quotes"


def _book(market: dict) -> dict:
    """The market's `*_dollars` strings as ladder-row floats (missing/garbage dropped)."""
    row = {}
    for side in ("yes", "no"):
        for leg in ("ask", "bid"):
            try:
                row[f"{side}_{leg}"] = float(market[f"{side}_{leg}_dollars"])
            except (KeyError, TypeError, ValueError):
                pass
    return row


def prices(market: dict) -> dict | None:
    """Buyable prices, by `sources.buyable_price`'s rules (no quote, a 0/1 side, a crossed book -> None)."""
    row = _book(market)
    yes, no = sources.buyable_price(row, "yes"), sources.buyable_price(row, "no")
    if yes is None and no is None:
        return None
    return {"yes_price": yes, "no_price": no}


def quote(market: dict, stamp: str) -> dict | None:
    """A pricebook row (the site snapshot shape); None when the book has no number at all."""
    row = _book(market)
    out = {k: row.get(k) for k in ("yes_bid", "yes_ask", "no_ask")}
    if all(v is None for v in out.values()):
        return None
    return {"ticker": market.get("ticker"), "snapshot_ts": stamp, **out}


def fetch_many(tickers: list[str], *, get, sleep=time.sleep) -> dict[str, dict]:
    """Ticker -> market, BATCH tickers per GET, retrying 429/5xx/network errors with backoff.

    A batch that never succeeds is skipped; the others still come back.
    """
    out: dict[str, dict] = {}
    for i in range(0, len(tickers), BATCH):
        chunk = tickers[i:i + BATCH]
        for attempt in range(RETRIES):
            status, body = get(API.format(tickers=",".join(chunk)))
            if status == 200:
                try:
                    markets = json.loads(body).get("markets") or []
                except (ValueError, AttributeError):
                    markets = []
                out.update({m["ticker"]: m for m in markets if isinstance(m, dict) and m.get("ticker") in chunk})
                break
            if status == 429 or status >= 500 or status == 0:
                sleep(2 ** attempt)
                continue
            print(f"batch {chunk[0]}..: HTTP {status}", file=sys.stderr)
            break
    return out


def due_tickers(rows: list[dict], now: datetime, starts: dict | None = None, *,
                window: timedelta = WINDOW) -> dict[str, datetime]:
    """Open rows' tickers that kick off within `window` and have not started.

    The window runs off the TRUE start. A row without `expected_end` was
    written when `kickoff` still held Kalshi's expected end (about three
    hours late), so it is only used when `starts` re-derives its start.
    """
    out: dict[str, datetime] = {}
    for row in rows:
        if row.get("status") != STATUS_OPEN or not isinstance(row.get("ticker"), str):
            continue
        if starts is None and "expected_end" not in row and row.get("sport") != "f1":
            continue
        start = sources.row_start(row, starts)
        if start is not None and now < start <= now + window:
            out[row["ticker"]] = start
    return out


def read_observations(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a torn line must not stop the report
    return out


def ticker_starts(rows: list[dict], starts: dict | None = None) -> dict[str, datetime]:
    """Ticker -> true start, from the ledger rows (see `sources.row_start`)."""
    out = {}
    for row in rows:
        start = sources.row_start(row, starts)
        if start is not None and isinstance(row.get("ticker"), str):
            out[row["ticker"]] = start
    return out


def observation_rows(observations: list[dict], rows: list[dict], starts: dict | None = None) -> list[dict]:
    """closing.jsonl observations shaped like `stats.annotate_observed` output.

    The kickoff comes from the ledger (the observation does not carry one).
    """
    kickoff = ticker_starts(rows, starts)
    out = []
    for obs in observations:
        out.append({
            "ticker": obs.get("ticker"),
            "_seen_at": sources.parse_ts(obs.get("observed_at")),
            "_kickoff": kickoff.get(obs.get("ticker")),
            "_price": obs.get("yes_price"),
            "_no_price": obs.get("no_price"),
        })
    return out


def _append(path: Path, records: list[dict]) -> None:
    if records:
        path.parent.mkdir(parents=True, exist_ok=True)
        # A torn last line (killed mid-write) would swallow the first new row.
        torn = False
        if path.exists() and path.stat().st_size:
            with path.open("rb") as tail:
                tail.seek(-1, 2)
                torn = tail.read(1) != b"\n"
        with path.open("a", encoding="utf-8") as handle:
            if torn:
                handle.write("\n")
            for rec in records:
                handle.write(json.dumps(rec, sort_keys=True) + "\n")


def run(ledger_path: str, out_path: str, *, get, now: datetime | None = None,
        sleep=time.sleep, quotes_dir: str = QUOTES_DIR) -> int:
    """Returns the number of closing observations appended (quotes are extra)."""
    now = now or datetime.now(timezone.utc)
    rows = resolved(Ledger(ledger_path))
    close_due = due_tickers(rows, now)
    quote_due = due_tickers([r for r in rows if r.get("sport") in QUOTE_SPORTS], now, window=QUOTE_WINDOW)
    due = {**quote_due, **close_due}
    if not due:
        print("nothing to do")
        return 0
    stamp = now.replace(microsecond=0).isoformat()
    path, qpath = Path(out_path), Path(quotes_dir) / f"{now:%Y-%m}.jsonl"
    seen = {(o.get("ticker"), o.get("observed_at")) for o in read_observations(path)}
    qseen = {(o.get("ticker"), o.get("snapshot_ts")) for o in read_observations(qpath)}
    markets = fetch_many(sorted(due, key=lambda t: (due[t], t)), get=get, sleep=sleep)
    new, quotes = [], []
    for ticker in sorted(markets, key=lambda t: (due[t], t)):
        q = quote(markets[ticker], stamp)
        if ticker in quote_due and q is not None and (ticker, stamp) not in qseen:
            quotes.append(q)
        if ticker not in close_due or (ticker, stamp) in seen:
            continue
        p = prices(markets[ticker])
        if p is None:
            print(f"{ticker}: no usable price", file=sys.stderr)
            continue
        new.append({"ticker": ticker, "observed_at": stamp, **p, "source": SOURCE})
    _append(path, new)
    _append(qpath, quotes)
    print(f"{len(due)} due, {len(markets)} fetched, {len(quotes)} quoted, {len(new)} closing observed")
    return len(new)


def main(get, argv: list[str] | None = None) -> int:
    """`get(url) -> (status, body)` is supplied by the entry script, which owns the network."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", default="data/paper/ledger.jsonl")
    parser.add_argument("--out", default=DEFAULT_PATH)
    parser.add_argument("--quotes-dir", default=QUOTES_DIR)
    args = parser.parse_args(argv)
    run(args.ledger, args.out, get=get, quotes_dir=args.quotes_dir)
    return 0
