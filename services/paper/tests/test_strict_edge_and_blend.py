"""hub#207: strict_edge and market_blend shadow kinds, the blend log loss, Holm and the fit."""
from __future__ import annotations

import importlib.util
import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from paper import rules
from paper.fees import kalshi_fee_cents
from paper.report import promotion_test

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PREREG = "2026-12-07T05:00:00Z"
AFTER = "2026-12-08T00:00:00Z"
NOW = datetime(2026, 12, 20, tzinfo=timezone.utc)
GATE = {"min_edge_after_fee": 0.02, "min_lead_minutes": 10, "max_spread_points": 8.0,
        "min_price": 0.30, "max_price": 0.70, "min_yes_price": 0.25}


def spec(kind="strict_edge", **prm):
    return {"id": f"t-{kind}", "kind": kind, "description": "t", "population": "score", "sport": "nba",
            "market": "moneyline", "metric": "net", "parameters": dict(GATE, **prm),
            "prereg_at": PREREG, "promotion": {"min_n": 150}, "kill": {"max_days": 60, "max_trades": 300}}


def score(i, *, decided=AFTER, model_p=0.70, ask=0.51, mid=0.50, outcome="yes", lead_min=600, game=None):
    at = datetime.fromisoformat(decided.replace("Z", "+00:00"))
    return {"record": "score", "sport": "nba", "market": "moneyline", "game_id": game or f"g{i}",
            "ticker": f"T{i}", "model_p": model_p, "market_price": ask, "market_mid": mid,
            "price_observed_at": at.isoformat(), "logged_at": at.isoformat(),
            "kickoff": (at + timedelta(minutes=lead_min)).isoformat(), "outcome": outcome}


def fee(price):
    return kalshi_fee_cents(price * 100.0, contracts=1) / 100.0


def test_disagreement_trades_are_byte_identical_to_the_golden_fixture():
    golden = json.loads((HERE / "fixtures" / "disagreement_golden.json").read_text())
    live = json.loads((ROOT / "data/paper/rules/cfb-moneyline-early-disagreement.json").read_text())
    assert "kind" not in live
    assert rules.trades(live, golden["score_rows"]) == golden["trades"]
    early = dict(live, prereg_at="2025-01-01T00:00:00Z", parameters=dict(live["parameters"], min_lead_hours=0))
    assert rules.trades(early, golden["score_rows"]) == golden["trades_early_prereg_no_lead"]
    assert len(golden["trades_early_prereg_no_lead"]) > 20


def test_unknown_kind_and_missing_kind_parameters_are_rejected():
    with pytest.raises(ValueError, match="unknown kind"):
        rules.validate(dict(spec(), kind="vibes"))
    bad = spec("market_blend")  # no a/b/c
    with pytest.raises(ValueError, match="needs parameters"):
        rules.validate(bad)
    assert rules.validate(spec("market_blend", a=0, b=0, c=1))


def test_strict_edge_shrinks_halfway_and_takes_the_bigger_edge_side():
    # p = 0.5*0.70 + 0.5*0.50 = 0.60; YES ask 0.51 -> edge 0.60-0.51-fee-0.02 > 0.
    (yes,) = rules.trades(spec(), [score(1)])
    assert yes["side"] == "yes" and yes["price"] == 0.51
    assert yes["p_side"] == pytest.approx(0.60)
    assert yes["edge"] == pytest.approx(0.60 - 0.51 - fee(0.51) - 0.02, abs=1e-6)
    assert yes["pnl_per_contract"] == pytest.approx(1 - 0.51 - fee(0.51))
    # Model low: p = 0.5*0.30+0.25 = 0.40, so NO at 1 - bid = 1 - 0.49 = 0.51.
    (no,) = rules.trades(spec(), [score(2, model_p=0.30, outcome="yes")])
    assert no["side"] == "no" and no["price"] == 0.51 and no["p_side"] == pytest.approx(0.60)
    assert no["pnl_per_contract"] == pytest.approx(-0.51 - fee(0.51))


@pytest.mark.parametrize("row", [
    score(1, model_p=0.56),                                # p 0.53: edge below fee + 2c margin
    score(2, model_p=0.99, ask=0.76, mid=0.75),            # edge ok, YES ask above 0.70
    score(3, model_p=0.01, ask=0.76, mid=0.75),            # NO ask 0.26 below 0.30
    score(5, lead_min=9),                                  # decided < 10 minutes before start
    score(6, ask=0.55, mid=0.50),                          # spread 10 points > 8
    score(7, decided=PREREG),                              # at prereg: not evidence
    score(8, decided="2026-12-06T00:00:00Z"),              # before prereg
])
def test_every_filter_excludes_what_it_should(row):
    assert rules.trades(spec(), [row]) == []


def test_yes_below_25c_never_trades_even_with_a_wider_band():
    wide = spec(min_price=0.05)
    assert rules.trades(wide, [score(1, model_p=0.99, ask=0.24, mid=0.23)]) == []
    (no,) = rules.trades(wide, [score(2, model_p=0.01, ask=0.77, mid=0.76)])  # NO at 0.25 is allowed
    assert no["side"] == "no" and no["price"] == 0.25


def test_the_filters_are_not_vacuous():
    assert len(rules.trades(spec(), [score(1, lead_min=10), score(2, ask=0.53, mid=0.50, model_p=0.90),
                                     score(3, model_p=0.99, ask=0.70, mid=0.695)])) == 3


def test_market_blend_reproduces_a_hand_computed_p_blend():
    a, b, c = 0.1, 0.6, 0.5
    lg = lambda p: math.log(p / (1 - p))
    want = 1 / (1 + math.exp(-(a + b * lg(0.70) + c * lg(0.50))))
    assert rules.blend_fn({"a": a, "b": b, "c": c})(0.70, 0.50) == pytest.approx(want, abs=1e-12)
    (t,) = rules.trades(spec("market_blend", a=a, b=b, c=c), [score(1)])
    assert t["side"] == "yes" and t["p_side"] == pytest.approx(want, abs=1e-6)
    # clipping: model_p 1.0 is treated as 0.99, not an infinite logit.
    assert rules.blend_fn({"a": 0, "b": 1, "c": 0})(1.0, 0.5) == pytest.approx(0.99)


def test_pure_market_blend_never_trades_a_normal_book():
    # a=0, b=0, c=1 gives p = mid, which never clears ask + fee + 2c.
    rows = [score(i, model_p=0.95) for i in range(5)]
    assert rules.trades(spec("market_blend", a=0, b=0, c=1), rows) == []


def test_blend_logloss_sign_and_seeded_bootstrap():
    s = spec("market_blend", a=0, b=1, c=0)  # p_blend = model_p
    good = [score(i, model_p=0.9, outcome="yes", game=f"g{i // 2}") for i in range(20)]
    first = rules.blend_logloss(s, good)
    assert first["paired_logloss_diff"] > 0 and first["paired_logloss_diff_ci95"][0] > 0
    assert first["n_games"] == 10 and first["n_rows"] == 20
    mixed = good + [score(100 + i, model_p=0.9, outcome="no") for i in range(5)]
    assert rules.blend_logloss(s, mixed) == rules.blend_logloss(s, mixed)
    bad = [score(i, model_p=0.9, outcome="no") for i in range(5)]
    assert rules.blend_logloss(s, bad)["paired_logloss_diff"] < 0
    # rows at or before prereg are not in the metric either
    assert rules.blend_logloss(s, [score(1, decided=PREREG)])["n_rows"] == 0


def test_holm_on_a_known_vector():
    # sorted 0.01, 0.02, 0.03, 0.5 -> 0.04, 0.06, 0.06 (monotone), 0.5
    assert rules.holm([0.03, 0.01, 0.5, 0.02]) == pytest.approx([0.06, 0.04, 0.5, 0.06])
    assert rules.holm([None, 0.001]) == pytest.approx([1.0, 0.002])
    assert rules.holm([0.9, 0.8]) == pytest.approx([1.0, 1.0])


def test_report_card_carries_holm_beside_an_unchanged_eligible():
    specs = [dict(spec(), family="f"), dict(spec("market_blend", a=0, b=1, c=0), family="f")]
    rows = [score(i) for i in range(30)]
    out, _ = rules.evaluate(specs, [], rows, [], now=NOW, promotion_test=promotion_test)
    for rid, card in out.items():
        assert card["family"]["size"] == 2 and 0 <= card["family"]["holm_p"] <= 1
        assert card["status"] == "collecting"  # n < 150: eligible is still promotion_test alone
        assert card["one_sided_p"] == round(1 / 2001, 6)  # every trade won: floored, never 0
    assert "blend_logloss" in out["t-market_blend"] and "blend_logloss" not in out["t-strict_edge"]


def test_committed_specs_validate_and_declare_the_whole_family():
    specs, _ = rules.load(ROOT / "data/paper/rules")
    new = [s for s in specs if s.get("kind") in ("strict_edge", "market_blend")]
    assert len(new) == 16 and len({s["family"] for s in new}) == 1
    for s in new:
        assert sources_ts(s["prereg_at"]) > sources_ts(s["written_at"]) + timedelta(hours=12)
        assert s["promotion"]["min_n"] == 150 and s["kill"] == {"max_days": 60, "max_trades": 300}
        if s["kind"] == "market_blend":
            assert s["fit"]["script"] == "scripts/fit_market_blend.py" and s["fit"]["n_rows"] > 0


def sources_ts(value):
    from paper import sources
    return sources.parse_ts(value)


def _fit_module():
    path = ROOT / "scripts" / "fit_market_blend.py"
    mod_spec = importlib.util.spec_from_file_location("fit_market_blend", path)
    mod = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(mod)
    return mod


def test_fit_recovers_known_coefficients_on_synthetic_data():
    fit = _fit_module()
    rng = random.Random(7)
    a, b, c = 0.3, 0.8, -0.5
    xs, ys = [], []
    for _ in range(20000):
        x1, x2 = rng.gauss(0, 1), rng.gauss(0, 1)
        xs.append((x1, x2))
        ys.append(1 if rng.random() < 1 / (1 + math.exp(-(a + b * x1 + c * x2))) else 0)
    got = fit.fit_logistic(xs, ys)
    assert got == pytest.approx((a, b, c), abs=0.05)


def test_fit_uses_only_settled_rows_decided_before_prereg():
    fit = _fit_module()
    rows = [score(1, decided="2026-12-01T00:00:00Z"), score(2, decided=PREREG),
            score(3, decided="2026-12-01T00:00:00Z", outcome=None),
            dict(score(4, decided="2026-12-01T00:00:00Z"), sport="cfb")]
    assert [r["game_id"] for r in fit.fit_rows(rows, sport="nba", market="moneyline", prereg_at=PREREG)] == ["g1"]
