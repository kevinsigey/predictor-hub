"""Whale-fade tagging at report time, the no-look-ahead line, and the amended gate (#204)."""
from __future__ import annotations

import random
from datetime import datetime, timezone

import pytest

from paper import stats
from paper.report import build, whale_fade, whale_tag
from paper.whale import iso

ENTRY = 1_790_000_000.0
GATE = {"min_settled": 300, "min_settled_games": 30, "require_ci_excludes_zero": True,
        "require_calibration_not_widening": True, "min_for_calibration_trend": 60}


def bet(ticker="KXNFLGAME-26OCT25AAABBB-AAA", side="no", game="g1", pnl=0.5, price=0.5, **over):
    r = {"record": "candidate", "kind": "candidate", "id": ticker + side, "sport": "nfl",
         "market": "moneyline", "game_id": game, "ticker": ticker, "side": side,
         "market_price": price, "fee": 0.0, "stake": 5.0, "model_p": 0.6, "edge": 5.0,
         "segment": "nfl:moneyline:0.50-0.60", "status": "settled",
         "outcome": "no" if side == "no" else "yes", "pnl_per_contract": pnl,
         "price_observed_at": iso(ENTRY), "logged_at": iso(ENTRY)}
    r.update(over)
    return r


def trig(ticker="KXNFLGAME-26OCT25AAABBB-AAA", at=ENTRY - 3600, event="KXNFLGAME-26OCT25AAABBB", **over):
    t = {"market_ticker": ticker, "event_ticker": event, "series": "KXNFLGAME", "trigger_ts": iso(at)}
    t.update(over)
    return t


# ------------------------------------------------------ tagging, no look-ahead
def test_tag_follows_the_bet_side_on_the_trigger_market():
    tr = {trig()["market_ticker"]: trig()}
    assert whale_tag(bet(side="no"), tr) == ("fade_agrees", False)
    assert whale_tag(bet(side="yes"), tr) == ("fade_conflicts", False)
    assert whale_tag(bet(ticker="OTHER"), tr) == ("none", False)
    assert whale_tag(bet(sport="nba"), tr) == ("none", False)
    assert whale_tag(bet(kind="shadow"), tr) == ("none", False)


def test_a_trigger_at_or_after_entry_is_post_entry_and_never_tags():
    for at in (ENTRY, ENTRY + 1, ENTRY + 3600, ENTRY + 86400):
        tr = {trig()["market_ticker"]: trig(at=at)}
        assert whale_tag(bet(), tr) == ("none", True)
    # a bet with no readable entry time is not tagged either
    tr = {trig()["market_ticker"]: trig()}
    assert whale_tag(bet(price_observed_at=None, logged_at=None), tr) == ("none", False)


def test_moving_a_trigger_later_never_makes_it_eligible():
    eligible = []
    for shift in range(-7200, 7201, 600):
        tr = {trig()["market_ticker"]: trig(at=ENTRY + shift)}
        tag, post = whale_tag(bet(), tr)
        eligible.append(tag != "none")
        if shift >= 0:
            assert post and tag == "none"
    # eligibility is monotone non-increasing as the trigger moves later
    assert eligible == sorted(eligible, reverse=True) and eligible[0] and not eligible[-1]


def test_post_entry_triggers_never_reach_an_arm():
    tr = {trig()["market_ticker"]: trig(at=ENTRY + 60)}
    out = whale_fade([bet(), bet(side="yes", ticker=trig()["market_ticker"], game="g2")], tr, closing={})
    assert out["n_post_entry_excluded"] == 2
    assert all(a["n_bets"] == 0 for a in out["arms"].values())
    # the same bets with the trigger before entry land in the arms
    tr = {trig()["market_ticker"]: trig(at=ENTRY - 60)}
    out = whale_fade([bet(), bet(side="yes", game="g2")], tr, closing={})
    assert out["arms"]["fade_agrees"]["n_bets"] == 1 and out["arms"]["fade_conflicts"]["n_bets"] == 1


def test_tagging_never_changes_the_rows():
    rows = [bet(), bet(side="yes", game="g2")]
    before = [dict(r) for r in rows]
    build(rows, closing={}, gate_cfg=GATE, whale_triggers={trig()["market_ticker"]: trig()})
    assert rows == before and all("whale_tag" not in r for r in rows)


# ---------------------------------------------------- 7. the boundary is valid
def crossing_rate(draw, paths=2000, n_max=200, seed=7):
    rng = random.Random(seed)
    rho = stats.cs_rho()
    radius = [None] + [stats.cs_radius(n, 1.0, rho=rho) for n in range(1, n_max + 1)]
    hits = 0
    for _ in range(paths):
        s = 0.0
        for n in range(1, n_max + 1):
            s += draw(rng)
            if abs(s) / n > radius[n]:
                hits += 1
                break
    return hits / paths


def test_cs_crosses_zero_at_most_five_percent_under_a_null_gaussian():
    assert crossing_rate(lambda r: r.gauss(0, 1)) <= 0.05


def test_cs_crosses_zero_at_most_five_percent_under_a_null_bounded_noise():
    # a skewed, bounded, mean-zero draw with SD below the assumed floor of 1
    assert crossing_rate(lambda r: 2.0 if r.random() < 0.2 else -0.5) <= 0.05


def test_mean_cs_with_the_sd_plug_in_stays_valid_when_true_sd_is_at_the_floor():
    rng = random.Random(11)
    hits = 0
    for _ in range(300):
        vals = []
        for n in range(1, 61):
            vals.append(rng.gauss(0, 1))
            if n >= 2:
                cs = stats.mean_cs(vals)
                if cs["lo"] > 0 or cs["hi"] < 0:
                    hits += 1
                    break
    assert hits / 300 <= 0.05


def test_cs_shrinks_and_is_tightest_near_the_target_n():
    r = [stats.cs_radius(n, 1.0) for n in (10, 50, 150, 400)]
    assert r == sorted(r, reverse=True)
    assert 0.2 < stats.cs_radius(150, 1.0) < 0.3
    assert stats.cs_rho() == pytest.approx(150 / (2 * 2.9957 + 1.9447), rel=1e-3)


# ------------------------------------------------------------ 8. gate status
def world(n_games, *, fade_roi=0.6, agrees_ret=1.0, conflicts_ret=-1.0, clv=10.0):
    """n games, each with an agrees bet and a conflicts bet and two scored fades."""
    triggers, rows, closing = {}, [], {}
    seen = datetime.fromtimestamp(ENTRY + 3600, timezone.utc)
    for i in range(n_games):
        ev = f"26OCT25G{i:03d}"
        for series, side, ret in (("KXNFLGAME", "no", agrees_ret), ("KXNFLSPREAD", "yes", conflicts_ret)):
            tk = f"{series}-{ev}-X"
            triggers[tk] = trig(ticker=tk, event=f"{series}-{ev}", score_status="settled",
                                position_usd=50.0, pnl_usd=50.0 * fade_roi)
            rows.append(bet(ticker=tk, side=side, game=f"g{i}", price=0.5, pnl=0.5 * ret))
            closing[tk] = {"_seen_at": seen, "_price": 0.5 + clv / 100, "_no_price": 0.5 + clv / 100}
    return rows, triggers, closing


def gate(n, **kw):
    rows, triggers, closing = world(n, **kw)
    return whale_fade(rows, triggers, closing=closing)


def test_no_data_is_collecting():
    out = gate(0)
    assert out["gate"]["status"] == "collecting" and out["gate"]["a_fade_roi_cs95"] is None
    assert out["milestone_100_tagged_bets"]["reached"] is False


def test_a_strong_consistent_edge_passes_with_clv():
    out = gate(60)
    assert out["gate"]["status"] == "pass"
    assert out["gate"]["a_fade_roi_cs95"]["lo"] > 0 and out["gate"]["b_agrees_minus_conflicts_cs95"]["lo"] > 0
    assert out["standalone_fade"]["roi"] == pytest.approx(0.6)


def test_pass_needs_agrees_clv_above_zero():
    assert gate(60, clv=-2.0)["gate"]["status"] == "collecting"


def test_pass_needs_both_lower_bounds():
    # fade wins but agrees do no better than conflicts: (b) lower bound is not > 0
    assert gate(60, agrees_ret=0.5, conflicts_ret=0.5)["gate"]["status"] == "collecting"
    # agrees beat conflicts but the fade itself is flat: (a) lower bound is not > 0
    assert gate(60, fade_roi=0.0)["gate"]["status"] == "collecting"


def test_kill_when_the_fade_upper_bound_is_below_zero():
    out = gate(60, fade_roi=-0.9)
    assert out["gate"]["a_fade_roi_cs95"]["hi"] < 0 and out["gate"]["status"] == "kill"


def test_kill_at_200_games_without_a_pass_but_not_before():
    assert gate(199, fade_roi=0.0)["gate"]["status"] == "collecting"
    assert gate(200, fade_roi=0.0)["gate"]["status"] == "kill"
    # a pass at 200 games is a pass, not a kill
    assert gate(200)["gate"]["status"] == "pass"


def test_milestone_line_is_status_only():
    out = gate(60)               # 60 agrees + 60 conflicts settled = 120 tagged bets
    assert out["milestone_100_tagged_bets"]["reached"] and "100 tagged bets reached" in \
        out["milestone_100_tagged_bets"]["line"]
    assert gate(10)["milestone_100_tagged_bets"]["reached"] is False


def test_skeptical_posterior_shrinks_toward_zero():
    vals = [0.3, -0.2, 0.5, 0.1, 0.4, -0.1, 0.2, 0.3, 0.0, 0.6]
    p = stats.skeptical_posterior(vals)
    assert 0 < p["post_mean"] < p["raw_mean"] and p["post_sd"] < 0.05
    assert stats.skeptical_posterior([0.1]) is None


def test_the_section_sits_beside_the_existing_views():
    report = build([bet()], closing={}, gate_cfg=GATE, whale_triggers={})
    assert {"whale_fade", "segments", "per_sport", "totals"} <= set(report)
    assert report["whale_fade"]["gate"]["status"] == "collecting"
