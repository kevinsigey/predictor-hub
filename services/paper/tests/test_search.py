"""Strategy search: grid, cross-fit blend, tune score, de-duplicated selection, holdout."""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from paper.pricebook import PriceBook
from paper.search import (crossfit_blends, fit_blend, grid, judge, named_hypotheses, select,
                          tune_score)
from paper.timed import Rule, group_candidates


def rule(**kw):
    base = dict(sport="nba", market="spread", prob="model", min_edge=0.0, band=(0.15, 0.85),
                side="both", timing="1h", move="none")
    base.update(kw)
    return Rule(**base)


def s(low, n):
    return {"n": n, "n_games": n, "mean_c": low + 1, "low95_c": low}


def test_grid_size_and_no_earliest_move_combos():
    g = grid("nba", "spread")
    assert len(g) == 504 and len({r.id for r in g}) == 504
    assert not [r for r in g if r.timing == "earliest" and r.move != "none"]


def _logit(x):
    return math.log(x / (1 - x))


def simulate(a, b, c, n, seed):
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        p, m = rng.uniform(0.1, 0.9), rng.uniform(0.1, 0.9)
        z = a + b * _logit(p) + c * _logit(m)
        out.append((p, m, 1 if rng.random() < 1 / (1 + math.exp(-z)) else 0))
    return out


def test_fit_blend_recovers_known_coefficients():
    f = fit_blend(simulate(a=0.1, b=0.6, c=0.5, n=4000, seed=1))
    assert f["b"] == pytest.approx(0.6, abs=0.1) and f["c"] == pytest.approx(0.5, abs=0.1)


def _week_fixture(n_per_week=40, seed=3):
    rng = random.Random(seed)
    rows, snaps, results, weeks = [], [], {}, {"w1": set(), "w2": set()}
    base = datetime(2026, 11, 2, 20, tzinfo=timezone.utc)
    for w, week in enumerate(("w1", "w2")):
        for i in range(n_per_week):
            g, t = f"{week}-g{i}", f"T-{week}-{i}"
            start = base + timedelta(days=7 * w, hours=i)
            p = rng.uniform(0.2, 0.8)
            rows.append({"record": "candidate", "sport": "nba", "market": "spread", "game_id": g,
                         "ticker": t, "logged_at": (start - timedelta(hours=5)).isoformat(),
                         "kickoff": start.isoformat(), "model_p": p})
            snaps.append({"ticker": t, "snapshot_ts": (start - timedelta(hours=1)).isoformat(),
                          "yes_bid": 0.48, "yes_ask": 0.50, "no_ask": 0.52})
            results[t] = "yes" if rng.random() < p else "no"
            weeks[week].add(g)
    return group_candidates(rows), PriceBook(snaps), results, weeks


def test_crossfit_never_uses_the_scored_week():
    groups, book, results, weeks = _week_fixture()
    flipped = {t: ("no" if r == "yes" else "yes") if "-w1-" in t else r for t, r in results.items()}
    a = crossfit_blends(groups, book, results, weeks, sport="nba", market="spread")
    b = crossfit_blends(groups, book, flipped, weeks, sport="nba", market="spread")
    assert a["w1"] == b["w1"] and a["w2"] != b["w2"]


def test_tune_score_uses_settled_trades_only():
    trades = [{"game_id": "a", "pnl_per_contract": 0.10}, {"game_id": "b", "pnl_per_contract": -0.02},
              {"game_id": "c", "pnl_per_contract": None}]
    sc = tune_score(trades)
    assert sc["n"] == 2 and sc["mean_c"] == pytest.approx(4.0)


def test_select_dedupes_near_identical_rules():
    a = rule(min_edge=0.0)
    b = rule(min_edge=0.02)
    c = rule(min_edge=0.0, side="no", timing="6h")
    assert select([(a, s(3, 80)), (b, s(2.9, 80)), (c, s(1, 80))]) == [a, c]


def test_select_needs_min_n_and_caps_at_k():
    assert select([(rule(), s(9, 59))]) == []
    many = [(rule(min_edge=e, side=sd, timing=t), s(10 - i, 80))
            for i, (e, sd, t) in enumerate([(0, "both", "1h"), (0.02, "no", "6h"), (0.04, "yes", "earliest"),
                                            (0.06, "both", "6h"), (0.0, "no", "earliest"), (0.02, "yes", "1h")])]
    assert len(select(many)) == 5


def test_named_hypotheses_cover_every_market_and_nba():
    h = named_hypotheses()
    assert len(h["longshot-fade"]) == 9 and all(r.fade and r.side == "no" for r in h["longshot-fade"])
    assert {r.market for r in h["nba-clv"]} == {"moneyline", "spread", "total"}


def _trades(pnls):
    return [{"sport": "nba", "game_id": f"g{i}", "pnl_per_contract": p} for i, p in enumerate(pnls)]


def test_judge_holm_over_whole_family():
    out = judge({"r1": _trades([0.3] * 35 + [-0.5] * 5), "r2": _trades([0.02, -0.02] * 20)})
    assert out["r1"]["p_holm"] >= out["r1"]["p"]
    assert out["r1"]["survives"] is True and out["r2"]["survives"] is False
    assert out["r1"]["n"] == 40 and out["r1"]["ci_c"][0] <= out["r1"]["mean_c"] <= out["r1"]["ci_c"][1]
