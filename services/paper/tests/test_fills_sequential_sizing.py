"""Issue #208: delayed fills, anytime-valid statistics, sizing simulation. No network."""
from __future__ import annotations

import math
import random

import pytest
from test_report import GATE, batch, row

from paper import fills, sequential, sizing, stats
from paper.fees import kalshi_fee_cents
from paper.report import build
from paper.sources import parse_ts

T0 = "2026-10-17T20:00:00+00:00"


def q(ts, yes=0.55, no=0.47, ys=None, ns=None):
    return {"ticker": "T", "_seen_at": parse_ts(ts), "_price": yes, "_no_price": no,
            "yes_ask_size": ys, "no_ask_size": ns}


def cand(**o):
    return row(**{"ticker": "T", "price_observed_at": T0, "market_price": 0.50, **o})


# --- fills -------------------------------------------------------------------

def test_fill_is_first_snapshot_strictly_after_decision():
    idx = fills.index_quotes([q(T0, yes=0.40), q("2026-10-17T20:10:00+00:00", yes=0.55),
                              q("2026-10-17T20:20:00+00:00", yes=0.60)])
    assert fills.delayed_fill(cand(), idx)["ask"] == 0.55  # not the same-instant 0.40


def test_fill_outside_delay_or_inplay_is_unobserved():
    idx = fills.index_quotes([q("2026-10-17T20:31:00+00:00")])
    assert fills.delayed_fill(cand(), idx) is None
    assert fills.delayed_fill(cand(), idx, max_delay_minutes=60)["ask"] == 0.55
    inplay = fills.index_quotes([q("2026-10-18T17:05:00+00:00")])
    assert fills.delayed_fill(cand(kickoff="2026-10-18T17:00:00+00:00"), inplay,
                              max_delay_minutes=10_000) is None


def test_no_side_uses_no_ask_and_depth_caps_the_fill():
    idx = fills.index_quotes([q("2026-10-17T20:10:00+00:00", ns=5)])
    f = fills.delayed_fill(cand(side="no", contracts=20), idx)
    assert f["ask"] == 0.47 and f["fill_fraction"] == 0.25
    zero = fills.index_quotes([q("2026-10-17T20:10:00+00:00", ns=0)])
    assert fills.delayed_fill(cand(side="no"), zero) is None


def test_delayed_pnl_is_net_of_taker_fee_and_haircut():
    fee = kalshi_fee_cents(55.0) / 100.0
    assert fills.delayed_pnl(cand(outcome="yes"), 0.55) == pytest.approx(1 - 0.55 - fee)
    assert fills.delayed_pnl(cand(outcome="no"), 0.55) == pytest.approx(-0.55 - fee)
    assert fills.delayed_pnl(cand(outcome="no"), 0.55, 2.0) == pytest.approx(-0.55 - fee - 0.02)


def test_block_reports_shortfall_unobserved_and_default_haircut_zero():
    idx = fills.index_quotes([q("2026-10-17T20:10:00+00:00", yes=0.55)])
    rows = [cand(id="a", outcome="yes", pnl_per_contract=0.48),
            cand(id="b", ticker="OTHER", outcome="no", pnl_per_contract=-0.52)]
    out = fills.build_realistic_fills(rows, idx)
    p = out["pooled"]
    assert out["adverse_fill_haircut_cents"] == 0
    assert p["share_unobserved"] == 0.5 and p["n_observed"] == 1
    assert p["mean_shortfall_cents"] == pytest.approx(5.0)
    assert p["paper_pnl_per_contract_same_rows"] == 0.48
    assert p["delayed_pnl_per_contract"] == pytest.approx(0.45 - kalshi_fee_cents(55.0) / 100, abs=1e-4)
    assert "nfl" in out["per_sport"]


def test_build_adds_new_keys_and_keeps_old_ones():
    report = build(batch(12), closing={}, gate_cfg=GATE)
    assert {"fills", "verdicts", "realistic_fills", "anytime_verdicts"} <= set(report)
    assert report["realistic_fills"]["pooled"]["share_unobserved"] == 1.0
    cell = report["anytime_verdicts"]["cells"]["pooled|all_time"]["pnl_per_contract"]
    assert cell["n_games"] == 12 and "p_holm" in cell


# --- sequential --------------------------------------------------------------

def test_boundary_matches_the_stated_formula_and_grows():
    rho, a = sequential.rho_for(), 0.05
    v = 400.0
    assert sequential.boundary(v, rho=rho) ** 2 == pytest.approx((v + rho) * math.log((v + rho) / (rho * a * a)))
    assert sequential.boundary(800, rho=rho) > sequential.boundary(400, rho=rho)
    assert rho == pytest.approx(1000 / (2 * math.log(20) + math.log(1 + 2 * math.log(20))))


def test_null_crossing_rate_is_at_most_five_percent():
    rng = random.Random(20261205)
    crossed = sum(sequential.crosses_zero_anywhere([rng.gauss(0, 1) for _ in range(1000)])
                  for _ in range(150))
    assert crossed / 150 <= 0.05


def test_sequence_detects_a_real_effect_and_covers_truth():
    rng = random.Random(7)
    xs = [rng.gauss(0.5, 1) for _ in range(400)]
    cs = sequential.confidence_sequence(xs)
    assert cs["excludes_zero"] and cs["lo"] < 0.5 < cs["hi"] and cs["p_anytime"] < 0.001
    assert sequential.confidence_sequence([1.0] * 5) is None  # below MIN_GAMES


def test_holm_step_down():
    adj = sequential.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": None})
    assert adj["a"] == pytest.approx(0.03) and adj["c"] == pytest.approx(0.06)
    assert adj["b"] == pytest.approx(0.06) and adj["d"] is None


# --- sizing ------------------------------------------------------------------

def bet(t, settled, game, win, price=0.5, p=0.6, **o):
    r = {"kind": "candidate", "status": "settled", "outcome": "yes" if win else "no",
         "game_id": game, "sport": "nfl", "model_p": p, "market_price": price, "side": "yes",
         "logged_at": t, "settled_at": settled}
    r.update(o)
    return r


def tiny():
    return sizing.prepare([
        bet("2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00", "g1", True),
        bet("2026-10-01T00:01:00+00:00", "2026-10-02T00:00:00+00:00", "g1", False),
        bet("2026-10-03T00:00:00+00:00", "2026-10-04T00:00:00+00:00", "g2", False),
    ])


def test_flat_replay_is_sum_of_one_contract_pnls():
    bets = tiny()
    fee = kalshi_fee_cents(50.0) / 100
    expect = (1 - 0.5 - fee) + (-0.5 - fee) + (-0.5 - fee)
    assert sizing.replay(bets, "flat")["final"] == pytest.approx(sizing.BANKROLL + expect)


def test_kelly_fractions_and_scaling():
    b = tiny()[0]
    c = 0.5 + kalshi_fee_cents(50.0) / 100
    e = 0.6 - c
    full = sizing.stake_fraction("full", b)
    assert full == pytest.approx(e / (1 - c))
    assert sizing.stake_fraction("half", b) == pytest.approx(full / 2)
    assert sizing.stake_fraction("scaled", b) == pytest.approx(full * e * e / (e * e + b["s"] ** 2))
    assert sizing.stake_fraction("full", {**b, "q": 0.4}) == 0.0  # negative edge: no bet


def test_game_cap_limits_exposure_and_bankroll_never_negative():
    bets = tiny()
    out = sizing.replay(bets, "full", game_cap=0.02)
    # g1's two bets share one 2% cap (20 units); g2 gets its own 2% of the then bankroll.
    assert out["low"] >= sizing.BANKROLL - 20 - 20
    assert out["final"] > 0
    c = 0.5 + kalshi_fee_cents(50.0) / 100
    win = sizing.replay(bets[:1], "full", game_cap=0.02)["final"]
    assert win == pytest.approx(sizing.BANKROLL + 20 / c * (1 - c))  # stake cut to the 2% cap


def test_bootstrap_is_seeded_and_flat_matches_point_estimate_on_one_game():
    bets = sizing.prepare([bet("2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00", "g1", True)])
    a = sizing.bootstrap(bets, "flat", iters=20)
    assert a == sizing.bootstrap(bets, "flat", iters=20)
    assert a["log_growth"] == pytest.approx(math.log(sizing.replay(bets, "flat")["final"] / sizing.BANKROLL))
    assert a["p_lose_half"] == 0
