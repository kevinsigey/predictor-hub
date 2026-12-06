"""Offline sizing simulation over the settled paper ledger (issue #208). Changes no stake.

Replays settled staked bets in decision time order and sizes each as a fraction of the
CURRENT bankroll under four rules:

  flat      1 contract per bet (stake = price + fee, dollars)
  full      full Kelly on the fee-adjusted price
  half      half Kelly
  scaled    full Kelly x e^2 / (e^2 + s^2)

Per contract the holder pays c = market_price + fee and wins 1 - c or loses c, so with
side probability q: edge e = q - c, full Kelly fraction f = e / (1 - c). Negative edge
means no bet (flat bets regardless).

s, the standard error of the edge, is estimated per (sport, decile of q) bin as sqrt(se^2 + gap^2): se = binomial standard error
sqrt(qbar (1 - qbar) / n) of the bin's hit rate, gap = hit rate - qbar, the bin's
observed miscalibration. Bins under MIN_BIN bets fall back to the sport's pooled
bin. It is computed IN-SAMPLE on the whole ledger, which makes the uncertainty
estimate a little better informed than it would have been live; the sim is
offline and the table says so.

Total open stakes can never exceed the bankroll. Exposure cap: one cap per game across all its markets, MAX_GAME_FRACTION (2%) of the
current bankroll, counting the stake of that game's still-unsettled bets. A bet's
stake is cut to what is left under the cap.

Bankroll moves when a bet SETTLES (its settled_at), not when it is placed, so
simultaneous bets are sized on the bankroll actually known.

Bootstrap: games are resampled with replacement (a game's bets stay together; a game
drawn twice is two independent copies with its own cap), the replay is rerun on each
resample, and the table reports mean log growth, mean max drawdown (peak to trough, as a
fraction of the peak) and P(bankroll ever <= half its start).
"""
from __future__ import annotations

import heapq
import math
import random

from .fees import kalshi_fee_cents

BANKROLL = 1000.0
MAX_GAME_FRACTION = 0.02
MIN_BIN = 30
RULES = ("flat", "full", "half", "scaled")


def side_p(row: dict) -> float:
    p = float(row["model_p"])
    return 1.0 - p if (row.get("side") or "yes") == "no" else p


def prepare(rows: list[dict]) -> list[dict]:
    """Settled staked bets -> {t, settled_at, game, c, q, win, s}, in decision order."""
    out = []
    for r in rows:
        if (r.get("kind") == "shadow" or r.get("status") != "settled"
                or r.get("outcome") not in ("yes", "no") or not r.get("game_id")
                or r.get("model_p") is None or not r.get("market_price")
                or not r.get("logged_at") or not r.get("settled_at")):
            continue
        price = float(r["market_price"])
        c = price + kalshi_fee_cents(price * 100.0) / 100.0
        out.append({"t": r["logged_at"], "settled_at": r["settled_at"],
                    "game": f"{r['sport']}|{r['game_id']}", "sport": r["sport"], "c": c,
                    "q": side_p(r), "win": r["outcome"] == (r.get("side") or "yes")})
    out.sort(key=lambda b: b["t"])
    attach_se(out)
    return out


def attach_se(bets: list[dict]) -> None:
    """Set b['s'] per the module docstring."""
    def stat(part):
        n = len(part)
        qbar = sum(b["q"] for b in part) / n
        hit = sum(b["win"] for b in part) / n
        return math.sqrt(qbar * (1 - qbar) / n + (hit - qbar) ** 2)

    bins: dict[tuple, list] = {}
    sports: dict[str, list] = {}
    for b in bets:
        bins.setdefault((b["sport"], min(int(b["q"] * 10), 9)), []).append(b)
        sports.setdefault(b["sport"], []).append(b)
    s_sport = {k: stat(v) for k, v in sports.items()}
    s_bin = {k: stat(v) for k, v in bins.items() if len(v) >= MIN_BIN}
    for b in bets:
        b["s"] = s_bin.get((b["sport"], min(int(b["q"] * 10), 9)), s_sport[b["sport"]])


def stake_fraction(rule: str, b: dict) -> float:
    """Fraction of bankroll to stake on bet b under `rule` (before the game cap)."""
    c, e = b["c"], b["q"] - b["c"]
    if rule == "flat":
        return -1.0  # sentinel: one contract, handled by the caller
    if e <= 0 or c >= 1:
        return 0.0
    f = e / (1.0 - c)
    if rule == "half":
        return f / 2
    if rule == "scaled":
        return f * e * e / (e * e + b["s"] ** 2)
    return f


def replay(bets: list[dict], rule: str, *, bankroll: float = BANKROLL,
           game_cap: float = MAX_GAME_FRACTION) -> dict:
    """One time-ordered replay. Returns final bankroll, max drawdown fraction, min bankroll."""
    bank = peak = low = bankroll
    worst_dd = 0.0
    exposure: dict[str, float] = {}
    pending: list = []  # (settled_at, seq, pnl, game, stake)

    def settle_until(t):
        nonlocal bank, peak, low, worst_dd
        while pending and (t is None or pending[0][0] <= t):
            _, _, pnl, game, stake = heapq.heappop(pending)
            bank += pnl
            exposure[game] -= stake
            peak, low = max(peak, bank), min(low, bank)
            worst_dd = max(worst_dd, (peak - bank) / peak)

    for i, b in enumerate(bets):
        settle_until(b["t"])
        if rule == "flat":
            contracts = 1.0
        else:
            room = max(0.0, game_cap * bank - exposure.get(b["game"], 0.0))
            free = bank - sum(exposure.values())  # never stake money that is already at risk
            stake = max(0.0, min(stake_fraction(rule, b) * bank, room, free))
            contracts = stake / b["c"]
        if contracts <= 0:
            continue
        cost = contracts * b["c"]
        pnl = contracts * ((1.0 if b["win"] else 0.0) - b["c"])
        exposure[b["game"]] = exposure.get(b["game"], 0.0) + cost
        heapq.heappush(pending, (b["settled_at"], i, pnl, b["game"], cost))
    settle_until(None)
    return {"final": bank, "max_dd": worst_dd, "low": low}


def bootstrap(bets: list[dict], rule: str, *, iters: int = 300, seed: int = 20261205,
              bankroll: float = BANKROLL, game_cap: float = MAX_GAME_FRACTION) -> dict:
    by_game: dict[str, list] = {}
    for b in bets:
        by_game.setdefault(b["game"], []).append(b)
    games = list(by_game.values())
    rng = random.Random(seed)
    growth, dds, halved = [], [], 0
    for _ in range(iters):
        sample = []
        for k in range(len(games)):
            for b in rng.choice(games):
                sample.append({**b, "game": f"{b['game']}#{k}"})
        sample.sort(key=lambda b: b["t"])
        r = replay(sample, rule, bankroll=bankroll, game_cap=game_cap)
        growth.append(math.log(max(r["final"], 1e-9) / bankroll))
        dds.append(r["max_dd"])
        halved += r["low"] <= bankroll / 2
    return {"log_growth": sum(growth) / iters, "max_drawdown": sum(dds) / iters,
            "p_lose_half": halved / iters}
