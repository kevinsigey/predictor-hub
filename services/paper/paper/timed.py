"""Timed replay: what one rule would have bet, deciding at a stated time before start.

Shared by the strategy search (EXPLORATORY) and the forward `timed_edge` rules.

No hindsight, in three places:
  * the model probability is the latest ledger candidate row for the ticker that
    was logged, AND generated (when `model_generated_at` is present), at or before
    the decision time;
  * the price is the latest Kalshi quote at or before the decision time, at most
    pricebook.MAX_AGE old;
  * nothing decides within MIN_LEAD of the start.

`model_p` on a candidate row is P(the ticker settles YES).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import sources
from .fees import kalshi_fee_cents
from .pricebook import PriceBook
from .rules import blend_fn

SPORTS = ("nba", "nfl", "cfb")
MARKETS = ("moneyline", "spread", "total")
MIN_LEAD = timedelta(minutes=10)
MAX_QUOTE_SPREAD = 0.08  # same as the #207 rules
MOVE_LOOKBACK = timedelta(hours=6)
MOVE_MIN = 0.01
TIMING_OFFSET = {"6h": timedelta(hours=6), "1h": timedelta(hours=1)}


@dataclass(frozen=True)
class Rule:
    sport: str
    market: str
    prob: str          # "model" | "half" | "fitted"
    min_edge: float
    band: tuple[float, float]
    side: str          # "both" | "no" | "yes"
    timing: str        # "earliest" | "6h" | "1h"
    move: str          # "none" | "toward" | "against"
    fade: bool = False

    @property
    def id(self) -> str:
        base = (f"{self.sport}-{self.market}|{self.prob}|e{self.min_edge:.2f}|"
                f"b{self.band[0]:.2f}-{self.band[1]:.2f}|{self.side}|{self.timing}|{self.move}")
        return base + ("|fade" if self.fade else "")


def group_candidates(ledger_rows: list[dict]) -> dict[tuple[str, str, str], dict[str, list[dict]]]:
    """(sport, game_id, market) -> ticker -> candidate rows, oldest logged first."""
    out: dict[tuple[str, str, str], dict[str, list[dict]]] = {}
    for r in ledger_rows:
        if r.get("record") != "candidate" or r.get("sport") not in SPORTS or r.get("market") not in MARKETS:
            continue
        if not r.get("ticker") or not isinstance(r.get("model_p"), (int, float)):
            continue
        if sources.parse_ts(r.get("logged_at")) is None or sources.parse_ts(r.get("kickoff")) is None:
            continue
        # Parsed once here: the search replays every row thousands of times.
        r = {**r, "_logged": sources.parse_ts(r["logged_at"]), "_start": sources.parse_ts(r["kickoff"]),
             "_gen": sources.parse_ts(r.get("model_generated_at"))}
        key = (r["sport"], str(r["game_id"]), r["market"])
        out.setdefault(key, {}).setdefault(r["ticker"], []).append(r)
    for tickers in out.values():
        for rows in tickers.values():
            rows.sort(key=lambda r: r["_logged"])
    return out


def settled_results(ledger_rows: list[dict], book: PriceBook) -> dict[str, str]:
    """Ticker -> "yes"/"no": the ledger's settle rows, overridden by Kalshi's own settled result."""
    out = {r["ticker"]: r["source_result"] for r in ledger_rows
           if r.get("record") == "settle" and r.get("source_result") in ("yes", "no") and r.get("ticker")}
    out.update(book.results())
    return out


def inputs(ledger_rows: list[dict], quote_rows) -> tuple[dict, PriceBook, dict[str, str]]:
    """(groups, book, results) for `replay`, from raw ledger records and snapshot-shaped quote rows."""
    groups = group_candidates(ledger_rows)
    book = PriceBook(quote_rows, tickers={t for tk in groups.values() for t in tk})
    return groups, book, settled_results(ledger_rows, book)


def _pick(rows: list[dict], decided: datetime) -> tuple[dict | None, str | None]:
    logged = [r for r in rows if r["_logged"] <= decided]
    if not logged:
        return None, "no_model_yet"
    known = [r for r in logged if r["_gen"] is None or r["_gen"] <= decided]
    if not known:
        return None, "model_after_decision"
    return known[-1], None


def _fee(price: float) -> float:
    return kalshi_fee_cents(price * 100.0, contracts=1) / 100.0


def _decide(rule: Rule, rows: list[dict], book: PriceBook, prob, skips: Counter) -> dict | None:
    start = rows[0]["_start"]
    decided = rows[0]["_logged"] if rule.timing == "earliest" else start - TIMING_OFFSET[rule.timing]
    if start - decided < MIN_LEAD:
        skips["too_close_to_start"] += 1
        return None
    pick, why = _pick(rows, decided)
    if pick is None:
        skips[why] += 1
        return None
    ticker = pick["ticker"]
    q = book.quote_at(ticker, decided)
    if q is None:
        skips["no_quote"] += 1
        return None
    if q.mid is None or q.yes_ask - q.yes_bid > MAX_QUOTE_SPREAD + 1e-9:
        skips["wide_quote"] += 1
        return None
    model_p = float(pick["model_p"])
    p_yes = prob(model_p, q.mid)
    sides = []
    for side, p_side, price in (("yes", p_yes, q.yes_ask), ("no", 1.0 - p_yes, q.no_ask)):
        if price is None or not (0.01 < price < 0.99):
            continue
        if rule.side != "both" and side != rule.side:
            continue
        if rule.fade and (side != "no" or not (q.yes_ask < 0.30 and model_p < q.yes_ask)):
            continue
        fee = _fee(price)
        sides.append((p_side - price - fee - rule.min_edge, side, p_side, price, fee))
    best = max(sides) if sides else None
    if best is None or best[0] < 0 or not (rule.band[0] <= best[3] <= rule.band[1]):
        skips["no_edge"] += 1
        return None
    edge, side, p_side, price, fee = best
    if rule.move != "none":
        prior = book.quote_at(ticker, decided - MOVE_LOOKBACK)
        if prior is None or prior.mid is None:
            skips["no_prior_quote"] += 1
            return None
        moved = (q.mid - prior.mid) * (1 if side == "yes" else -1)
        ok = moved >= MOVE_MIN - 1e-9 if rule.move == "toward" else moved <= -MOVE_MIN + 1e-9
        if not ok:
            skips["move_filtered"] += 1
            return None
    return {"rule_id": rule.id, "sport": rule.sport, "market": rule.market, "game_id": str(pick["game_id"]),
            "ticker": ticker, "side": side, "price": price, "fee": fee, "p_side": round(p_side, 6),
            "edge": round(edge, 6), "decided_at": decided.isoformat(), "start": start.isoformat(),
            "outcome": None, "pnl_per_contract": None, "exploratory": True}


def replay(rule: Rule, groups, book: PriceBook, results: dict[str, str], *,
           blend: dict | None = None, games: set[str] | None = None) -> tuple[list[dict], Counter]:
    if rule.prob == "model":
        prob = lambda p, mid: p
    elif rule.prob == "half":
        prob = lambda p, mid: 0.5 * p + 0.5 * mid
    elif rule.prob == "fitted":
        if blend is None:
            raise ValueError(f"rule {rule.id}: fitted probability needs a blend")
        prob = blend_fn(blend)
    else:
        raise ValueError(f"unknown prob {rule.prob!r}")
    trades, skips = [], Counter()
    for (sport, game_id, market), tickers in groups.items():
        if sport != rule.sport or market != rule.market or (games is not None and game_id not in games):
            continue
        made = [t for rows in tickers.values() if (t := _decide(rule, rows, book, prob, skips))]
        if not made:
            continue
        t = max(made, key=lambda x: x["edge"])
        outcome = results.get(t["ticker"])
        if outcome in ("yes", "no"):
            t["outcome"] = outcome
            t["pnl_per_contract"] = round((1.0 if outcome == t["side"] else 0.0) - t["price"] - t["fee"], 6)
        trades.append(t)
    return trades, skips
