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
            decided = rows[0]["_start"] - timedelta(hours=1)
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


# ---------------------------------------------------------------- CLI

def _read_jsonl(path) -> list[dict]:
    import json
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def _inputs(sites_root, ledger_path):
    from . import pricebook
    from .timed import group_candidates
    ledger = _read_jsonl(ledger_path)
    groups = group_candidates(ledger)
    tickers = {t for tk in groups.values() for t in tk}
    book = pricebook.load(sites_root, list(SPORTS), tickers)
    results = {r["ticker"]: r["source_result"] for r in ledger
               if r.get("record") == "settle" and r.get("source_result") in ("yes", "no") and r.get("ticker")}
    results.update(book.results())  # Kalshi's own settled result wins
    return groups, book, results


def _game_starts(groups) -> dict[tuple[str, str], datetime]:
    return {(s, g): next(iter(tk.values()))[0]["_start"] for (s, g, m), tk in groups.items()}


def _rule_json(r: Rule) -> dict:
    return {"id": r.id, "sport": r.sport, "market": r.market, "prob": r.prob, "min_edge": r.min_edge,
            "band": list(r.band), "side": r.side, "timing": r.timing, "move": r.move, "fade": r.fade}


def rule_from_json(d: dict) -> Rule:
    return Rule(d["sport"], d["market"], d["prob"], float(d["min_edge"]), tuple(d["band"]), d["side"],
                d["timing"], d["move"], bool(d.get("fade", False)))


def _week(t: datetime) -> str:
    y, w, _ = t.isocalendar()
    return f"{y}-W{w:02d}"


def _tune(groups, book, results, out):
    import json
    starts = _game_starts(groups)
    family, blends, skips_total = {}, {}, {}
    with open(out / "tune.jsonl", "w", encoding="utf-8") as fh:
        for sport, market in MARKETS:
            tune_games = {g for (s, g), t in starts.items() if s == sport and t < TUNE_END}
            weeks: dict[str, set[str]] = {}
            for (s, g), t in starts.items():
                if g in tune_games and s == sport:
                    weeks.setdefault(_week(t), set()).add(g)
            cf = crossfit_blends(groups, book, results, weeks, sport=sport, market=market)
            blends[f"{sport}-{market}"] = fit_blend(blend_points(groups, book, results, tune_games,
                                                                 sport=sport, market=market))
            scored = []
            for r in grid(sport, market):
                if r.prob == "fitted":
                    trades, skips = [], {}
                    for w, games in weeks.items():
                        t, s = replay(r, groups, book, results, blend=cf[w], games=games)
                        trades += t
                        for k, v in s.items():
                            skips[k] = skips.get(k, 0) + v
                else:
                    trades, skips = replay(r, groups, book, results, games=tune_games)
                sc = tune_score(trades)
                scored.append((r, sc))
                for k, v in skips.items():
                    skips_total.setdefault(f"{sport}-{market}", {}).setdefault(k, 0)
                    skips_total[f"{sport}-{market}"][k] = max(skips_total[f"{sport}-{market}"][k], v)
                fh.write(json.dumps({**_rule_json(r), **sc, "skips": dict(skips), "exploratory": True}) + "\n")
            for r in select(scored):
                family[r.id] = _rule_json(r)
    hyps = {name: [_rule_json(r) for r in rs] for name, rs in named_hypotheses().items()}
    (out / "candidates.json").write_text(json.dumps({
        "frozen_at": datetime.now(timezone.utc).isoformat(), "tune_end": TUNE_END.isoformat(),
        "holdout_end": HOLDOUT_END.isoformat(), "candidates": family, "hypotheses": hyps,
        "blends": blends, "max_skips_per_market": skips_total,
        "excluded_sports": ["pl", "f1", "cbb"], "exploratory": True}, indent=1))


def _holdout(groups, book, results, out):
    import json
    fam = json.loads((out / "candidates.json").read_text())
    starts = _game_starts(groups)
    games = {g for (s, g), t in starts.items() if TUNE_END <= t < HOLDOUT_END}
    members = {k: [rule_from_json(v)] for k, v in fam["candidates"].items()}
    members.update({k: [rule_from_json(v) for v in vs] for k, vs in fam["hypotheses"].items()})
    trades_by = {}
    for name, rs in members.items():
        trades_by[name] = [t for r in rs for t in replay(r, groups, book, results, games=games,
                                                          blend=fam["blends"].get(f"{r.sport}-{r.market}"))[0]]
    verdicts = judge(trades_by)
    (out / "holdout.json").write_text(json.dumps({
        "judged_at": datetime.now(timezone.utc).isoformat(), "window": [TUNE_END.isoformat(), HOLDOUT_END.isoformat()],
        "family_size": len(members), "verdicts": verdicts, "trades": trades_by, "exploratory": True}, indent=1))


def main(argv=None) -> int:
    import argparse
    from pathlib import Path
    ap = argparse.ArgumentParser(description="Paper strategy search (EXPLORATORY).")
    ap.add_argument("--sites-root", default=None)
    ap.add_argument("--ledger", default="data/paper/ledger.jsonl")
    ap.add_argument("--out", default="data/paper/search")
    ap.add_argument("--stage", choices=("tune", "holdout"), required=True)
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    if (out / "holdout.json").exists():
        raise SystemExit(f"holdout already opened ({out / 'holdout.json'}); the family is final")
    if a.stage == "holdout" and not (out / "candidates.json").exists():
        raise SystemExit("no frozen family: run --stage tune first")
    sites = Path(a.sites_root) if a.sites_root else sources.discover_sites_root()
    if sites is None:
        raise SystemExit("no sites root: pass --sites-root or set SITES_ROOT")
    groups, book, results = _inputs(sites, a.ledger)
    (_tune if a.stage == "tune" else _holdout)(groups, book, results, out)
    return 0
