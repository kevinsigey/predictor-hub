#!/usr/bin/env python3
"""Fit a market_blend shadow rule's a, b, c: logistic(a + b*logit(model_p) + c*logit(mid)).

PAPER ONLY. Plain logistic regression (Newton / IRLS, stdlib only, like the rest
of services/paper) on settled score rows of one sport (and market) decided
BEFORE --prereg-at. The numbers go into the spec once and are then frozen.

    python3 scripts/fit_market_blend.py --sport nba --market moneyline --prereg-at 2026-12-07T05:00:00Z

Under MIN_ROWS settled rows the fit is not trusted: use a=0, b=0, c=1 (pure market).
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "paper"))

from paper import sources  # noqa: E402
from paper.ledger import Ledger, is_replay, resolved_scores  # noqa: E402
from paper.rules import _logit  # noqa: E402

MIN_ROWS = 150


def _solve3(m: list[list[float]], v: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for the 3x3 Newton step."""
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    n = len(a)
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-12:
            raise ValueError("singular design: model_p and mid carry no separate information")
        a[col], a[piv] = a[piv], a[col]
        for r in range(n):
            if r != col:
                f = a[r][col] / a[col][col]
                a[r] = [x - f * y for x, y in zip(a[r], a[col])]
    return [a[i][n] / a[i][i] for i in range(n)]


def fit_logistic(xs: list[tuple[float, float]], ys: list[int], *, iters: int = 50,
                 tol: float = 1e-10) -> tuple[float, float, float]:
    """(a, b, c) maximising the Bernoulli likelihood of y ~ logistic(a + b*x1 + c*x2)."""
    beta = [0.0, 0.0, 0.0]
    rows = [(1.0, x1, x2) for x1, x2 in xs]
    for _ in range(iters):
        grad = [0.0] * 3
        hess = [[0.0] * 3 for _ in range(3)]
        for x, y in zip(rows, ys):
            z = sum(b * xi for b, xi in zip(beta, x))
            p = 1.0 / (1.0 + math.exp(-z))
            w = p * (1.0 - p)
            for i in range(3):
                grad[i] += (y - p) * x[i]
                for j in range(3):
                    hess[i][j] += w * x[i] * x[j]
        step = _solve3(hess, grad)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < tol:
            break
    return tuple(beta)


def fit_rows(score_rows: list[dict], *, sport: str, market: str | None, prereg_at: str) -> list[dict]:
    """Settled, non-replay score rows of the sport (and market) decided strictly before prereg_at."""
    cut = sources.parse_ts(prereg_at)
    out = []
    for r in score_rows:
        if r.get("sport") != sport or (market and r.get("market") != market) or is_replay(r):
            continue
        decided = sources.parse_ts(r.get("price_observed_at") or r.get("logged_at"))
        if decided is None or decided >= cut or r.get("outcome") not in ("yes", "no"):
            continue
        if isinstance(r.get("model_p"), (int, float)) and isinstance(r.get("market_mid"), (int, float)):
            out.append(r)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sport", required=True)
    ap.add_argument("--market", default=None)
    ap.add_argument("--prereg-at", required=True)
    ap.add_argument("--ledger", default="data/paper/ledger.jsonl")
    args = ap.parse_args(argv)
    rows = fit_rows(resolved_scores(Ledger(args.ledger)), sport=args.sport, market=args.market,
                    prereg_at=args.prereg_at)
    n, games = len(rows), len({r.get("game_id") for r in rows})
    if n < MIN_ROWS:
        a, b, c, note = 0.0, 0.0, 1.0, f"fewer than {MIN_ROWS} rows: pure market"
    else:
        a, b, c = fit_logistic([(_logit(r["model_p"]), _logit(r["market_mid"])) for r in rows],
                               [1 if r["outcome"] == "yes" else 0 for r in rows])
        note = "fitted"
    print(f"{args.sport} {args.market or '*'} a={a:.6f} b={b:.6f} c={c:.6f} n={n} games={games} ({note})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
