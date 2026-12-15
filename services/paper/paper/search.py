"""Strategy search over the paper ledger + Kalshi snapshots. EXPLORATORY.

Spec: docs/superpowers/specs/2026-12-15-paper-strategy-search-design.md.

Tune on games starting before TUNE_END, choose a de-duplicated top 5 per market,
freeze that family, then score it ONCE on the holdout window. A survivor is not an
edge: it only earns a preregistered forward rule.
"""
from __future__ import annotations

import itertools
import math
from datetime import datetime, timedelta, timezone
from statistics import fmean, stdev

from . import rules as rules_mod
from . import sources, stats
from .pricebook import PriceBook
from .timed import MARKETS as MARKET_NAMES, SPORTS, Rule, _pick, replay

TUNE_END = datetime(2026, 12, 1, tzinfo=timezone.utc)
HOLDOUT_END = datetime(2026, 12, 16, tzinfo=timezone.utc)
MARKETS = [(s, m) for s in SPORTS for m in MARKET_NAMES]
SURVIVE_P = 0.10
TOP_K = 5
MIN_TUNE_N = 60
MIN_BLEND_POINTS = 30
#: Used when a week has too few points to fit: equal weight on both logits.
DEFAULT_BLEND = {"a": 0.0, "b": 0.5, "c": 0.5}

PROBS = ("model", "half", "fitted")
EDGES = (0.0, 0.02, 0.04, 0.06)
BANDS = ((0.30, 0.70), (0.15, 0.85))
SIDES = ("both", "no", "yes")
TIMINGS = ("earliest", "6h", "1h")
MOVES = ("none", "toward", "against")
AXES = ("prob", "min_edge", "band", "side", "timing", "move")


def grid(sport: str, market: str) -> list[Rule]:
    return [Rule(sport, market, p, e, b, sd, t, mv)
            for p, e, b, sd, t, mv in itertools.product(PROBS, EDGES, BANDS, SIDES, TIMINGS, MOVES)
            if not (t == "earliest" and mv != "none")]


def _logit(x: float) -> float:
    x = stats._clip(x)
    return math.log(x / (1.0 - x))


def fit_blend(points: list[tuple[float, float, int]]) -> dict:
    """Logistic fit of y ~ a + b*logit(model_p) + c*logit(mid), Newton-Raphson, stdlib."""
    if len(points) < MIN_BLEND_POINTS:
        return dict(DEFAULT_BLEND)
    xs = [(1.0, _logit(p), _logit(m)) for p, m, _ in points]
    ys = [y for *_, y in points]
    w = [0.0, 1.0, 0.0]
    for _ in range(25):
        g = [0.0] * 3
        h = [[1e-6 if i == j else 0.0 for j in range(3)] for i in range(3)]
        for x, y in zip(xs, ys):
            z = max(-30.0, min(30.0, sum(wi * xi for wi, xi in zip(w, x))))
            mu = 1.0 / (1.0 + math.exp(-z))
            for i in range(3):
                g[i] += (y - mu) * x[i]
                for j in range(3):
                    h[i][j] += mu * (1 - mu) * x[i] * x[j]
        step = _solve3(h, g)
        w = [wi + si for wi, si in zip(w, step)]
        if max(abs(si) for si in step) < 1e-8:
            break
    return {"a": round(w[0], 6), "b": round(w[1], 6), "c": round(w[2], 6)}


def _solve3(a: list[list[float]], b: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting for a 3x3 system."""
    m = [row[:] + [bi] for row, bi in zip(a, b)]
    n = 3
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[piv] = m[piv], m[col]
        if abs(m[col][col]) < 1e-12:
            return [0.0] * n
        for r in range(col + 1, n):
            f = m[r][col] / m[col][col]
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][c] * x[c] for c in range(r + 1, n))) / m[r][r]
    return x


def blend_points(groups, book: PriceBook, results: dict[str, str], games: set[str], *,
                 sport: str, market: str) -> list[tuple[float, float, int]]:
    """(model_p, mid, y) per ticker: latest pick known 1h before start, quote then, settled result."""
    out = []
    for (sp, game_id, mk), tickers in groups.items():
        if sp != sport or mk != market or game_id not in games:
            continue
        for ticker, rows in tickers.items():
            y = results.get(ticker)
            if y not in ("yes", "no"):
                continue
            decided = sources.parse_ts(rows[0]["kickoff"]) - timedelta(hours=1)
            pick, _ = _pick(rows, decided)
            q = book.quote_at(ticker, decided) if pick else None
            if q is None or q.mid is None:
                continue
            out.append((float(pick["model_p"]), q.mid, 1 if y == "yes" else 0))
    return out


def crossfit_blends(groups, book, results, games_by_week: dict[str, set[str]], *,
                    sport: str, market: str) -> dict[str, dict]:
    """Week -> blend fitted on every OTHER tune week, so no week is scored by a fit that saw it."""
    return {w: fit_blend(blend_points(groups, book, results,
                                      set().union(*(g for o, g in games_by_week.items() if o != w)),
                                      sport=sport, market=market))
            for w in games_by_week}


def tune_score(trades: list[dict]) -> dict:
    """Net cents per contract over settled trades; low95 = mean - 1.645*sd/sqrt(n) (one bet per game-market)."""
    cents = [100.0 * t["pnl_per_contract"] for t in trades if t.get("pnl_per_contract") is not None]
    n = len(cents)
    mean = fmean(cents) if cents else None
    low = mean - 1.645 * stdev(cents) / math.sqrt(n) if n >= 2 else None
    return {"n": n, "n_games": len({t["game_id"] for t in trades if t.get("pnl_per_contract") is not None}),
            "mean_c": None if mean is None else round(mean, 4), "low95_c": None if low is None else round(low, 4)}


def _axes(r: Rule) -> tuple:
    return tuple(getattr(r, a) for a in AXES)


def select(scored: list[tuple[Rule, dict]], k: int = TOP_K, min_n: int = MIN_TUNE_N) -> list[Rule]:
    """Top k by low95, each differing in >= 2 axes from every rule already taken."""
    ranked = sorted((x for x in scored if x[1]["n"] >= min_n and x[1]["low95_c"] is not None),
                    key=lambda x: -x[1]["low95_c"])
    taken: list[Rule] = []
    for r, _ in ranked:
        if all(sum(a != b for a, b in zip(_axes(r), _axes(t))) >= 2 for t in taken):
            taken.append(r)
            if len(taken) == k:
                break
    return taken


def named_hypotheses() -> dict[str, list[Rule]]:
    """Two hypotheses named in the spec, each pooled over its rules and judged as ONE family member."""
    fade = [Rule(s, m, "model", 0.0, (0.70, 0.99), "no", "1h", "none", fade=True) for s, m in MARKETS]
    clv = [Rule("nba", m, "model", 0.02, (0.15, 0.85), "both", "earliest", "none") for m in MARKET_NAMES]
    return {"longshot-fade": fade, "nba-clv": clv}


def judge(trades_by_name: dict[str, list[dict]]) -> dict[str, dict]:
    """Holdout verdict per family member; Holm across the WHOLE family."""
    names = list(trades_by_name)
    out, ps = {}, []
    for name in names:
        settled = [{**t, "game_id": f"{t.get('sport')}:{t['game_id']}"}
                   for t in trades_by_name[name] if t.get("pnl_per_contract") is not None]
        by_game: dict[str, list[float]] = {}
        for t in settled:
            by_game.setdefault(t["game_id"], []).append(100.0 * t["pnl_per_contract"])
        c = stats.cluster_ci(by_game, by_row=True)
        p = rules_mod.one_sided_p(settled)
        ps.append(p)
        out[name] = {"n": len(settled), "n_games": len(by_game),
                     "mean_c": None if c is None else round(c["mean"], 4),
                     "ci_c": None if c is None else [round(c["ci"][0], 4), round(c["ci"][1], 4)],
                     "p": p, "exploratory": True}
    for name, ph in zip(names, rules_mod.holm(ps)):
        o = out[name]
        o["p_holm"] = round(ph, 6)
        o["survives"] = bool(o["mean_c"] is not None and o["mean_c"] > 0 and ph < SURVIVE_P)
    return out
