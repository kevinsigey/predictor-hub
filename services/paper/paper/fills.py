"""Delayed ("realistic") fills: what a taker would have paid one snapshot later.

The paper ledger grades every candidate at the frozen decision price. This module
asks the harsher question and reports it BESIDE that figure, never in place of it
(measurement only: nothing here touches what is bet or how much).

For each candidate, take the first collected line snapshot of its ticker that is

  * strictly after the decision (`price_observed_at`),
  * no more than `max_delay_minutes` later (default 30), and
  * before kickoff (an in-play ask is not a pre-game fill),

and fill at that snapshot's ask for the bet's side, capped at the displayed
depth (`yes_ask_size` / `no_ask_size`) when the snapshot carries one. No such
snapshot, or zero depth, means the fill is UNOBSERVED: it is counted in
`share_unobserved` and left out of every delayed figure, never imputed.

Delayed P&L per contract = payout - delayed ask - Kalshi taker fee at that ask
(fees.kalshi_fee_cents) - `adverse_fill_haircut`.

`adverse_fill_haircut` (cents per contract, default 0) is an optional extra
charge for the live fill-vs-skip gap seen on the trade hub, where filled orders
win far less often (16%) than skipped ones (72%): resting liquidity that does
fill is disproportionately the liquidity that was about to be picked off. It is
a knob, not an estimate; 0 reports the unadjusted delayed fill.
"""
from __future__ import annotations

from . import sources
from .fees import kalshi_fee_cents
from .ledger import KIND_SHADOW, STATUS_SETTLED

MAX_DELAY_MINUTES = 30
ADVERSE_FILL_HAIRCUT = 0.0  # cents per contract


def index_quotes(observed: list[dict]) -> dict[str, list[tuple]]:
    """{ticker: [(ts, yes_ask, no_ask, yes_size, no_size), ...]} oldest first.

    `observed` is `stats.annotate_observed` output (`_seen_at`, `_price`,
    `_no_price`); the sizes are read from the raw row when present.
    """
    out: dict[str, list[tuple]] = {}
    for o in observed:
        seen = o.get("_seen_at")
        if seen is None or not isinstance(o.get("ticker"), str):
            continue
        out.setdefault(o["ticker"], []).append(
            (seen, o.get("_price"), o.get("_no_price"), o.get("yes_ask_size"), o.get("no_ask_size")))
    for quotes in out.values():
        quotes.sort(key=lambda q: q[0])
    return out


def delayed_fill(row: dict, index: dict[str, list[tuple]], *,
                 max_delay_minutes: float = MAX_DELAY_MINUTES) -> dict | None:
    """{ask, delay_seconds, fill_fraction} or None (unobserved)."""
    decided = sources.parse_ts(row.get("price_observed_at"))
    if decided is None:
        return None
    kickoff = sources.parse_ts(row.get("kickoff"))
    no = (row.get("side") or "yes") == "no"
    for ts, yes_ask, no_ask, yes_size, no_size in index.get(row.get("ticker"), []):
        ask = no_ask if no else yes_ask
        if ts <= decided or ask is None:
            continue
        delay = (ts - decided).total_seconds()
        if delay > max_delay_minutes * 60 or (kickoff is not None and ts >= kickoff):
            return None
        size = no_size if no else yes_size
        wanted = row.get("contracts")
        fraction = 1.0
        if isinstance(size, (int, float)):
            if size <= 0:
                return None
            if isinstance(wanted, (int, float)) and wanted > 0:
                fraction = min(1.0, float(size) / float(wanted))
        return {"ask": float(ask), "delay_seconds": delay, "fill_fraction": fraction}
    return None


def delayed_pnl(row: dict, ask: float, haircut_cents: float = 0.0) -> float:
    """One contract bought at `ask`, graded on the row's outcome, net of fee and haircut."""
    won = row.get("outcome") == ("no" if (row.get("side") or "yes") == "no" else "yes")
    fee = kalshi_fee_cents(ask * 100.0) / 100.0
    return (1.0 if won else 0.0) - ask - fee - haircut_cents / 100.0


def _r4(x):
    return None if x is None else round(x, 4)


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def block(rows: list[dict], index, *, max_delay_minutes, haircut_cents) -> dict:
    fills = [(r, delayed_fill(r, index, max_delay_minutes=max_delay_minutes)) for r in rows]
    seen = [(r, f) for r, f in fills if f]
    shortfall = [(f["ask"] - float(r["market_price"])) * 100.0 for r, f in seen]
    settled = [(r, f) for r, f in seen if r.get("status") == STATUS_SETTLED
               and r.get("outcome") in ("yes", "no")]
    delayed = [delayed_pnl(r, f["ask"], haircut_cents) for r, f in settled]
    paper = [float(r.get("pnl_per_contract") or 0.0) for r, _ in settled]
    all_paper = [float(r.get("pnl_per_contract") or 0.0) for r in rows
                 if r.get("status") == STATUS_SETTLED]
    return {
        "n_candidates": len(rows),
        "n_observed": len(seen),
        "share_unobserved": _r4(1 - len(seen) / len(rows)) if rows else None,
        "mean_shortfall_cents": _r4(_mean(shortfall)),
        "mean_fill_fraction": _r4(_mean([f["fill_fraction"] for _, f in seen])),
        "n_settled_observed": len(settled),
        "delayed_pnl_per_contract": _r4(_mean(delayed)),
        # The frozen-price P&L on the SAME rows (like for like) and on every settled row.
        "paper_pnl_per_contract_same_rows": _r4(_mean(paper)),
        "paper_pnl_per_contract_all_settled": _r4(_mean(all_paper)),
    }


def build_realistic_fills(rows: list[dict], index: dict[str, list[tuple]] | None, *,
                          max_delay_minutes: float = MAX_DELAY_MINUTES,
                          haircut_cents: float = ADVERSE_FILL_HAIRCUT) -> dict:
    """Per-sport and pooled delayed-fill figures over staked (non-shadow) candidates."""
    bets = [r for r in rows if r.get("kind") != KIND_SHADOW]
    index = index or {}
    kw = {"max_delay_minutes": max_delay_minutes, "haircut_cents": haircut_cents}
    return {
        "max_delay_minutes": max_delay_minutes,
        "adverse_fill_haircut_cents": haircut_cents,
        "pooled": block(bets, index, **kw),
        "per_sport": {s: block([r for r in bets if r.get("sport") == s], index, **kw)
                      for s in sorted({r.get("sport") for r in bets if r.get("sport")})},
    }
