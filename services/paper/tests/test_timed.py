"""Timed replay: one rule over ledger picks + Kalshi quotes, with no hindsight."""
from __future__ import annotations

import pytest

from paper.pricebook import PriceBook
from paper.timed import Rule, group_candidates, replay

START = "2026-11-21T20:00:00+00:00"


def cand(ticker="T", logged="2026-11-21T12:00:00+00:00", p=0.70, gen=None, game="g1", **kw):
    row = {"record": "candidate", "sport": "nba", "market": "spread", "game_id": game, "ticker": ticker,
           "logged_at": logged, "model_p": p, "kickoff": START, "model_generated_at": gen}
    row.update(kw)
    return row


def snap(ticker, stamp, yb, ya, na):
    return {"ticker": ticker, "snapshot_ts": stamp, "yes_bid": yb, "yes_ask": ya, "no_ask": na}


def rule(**kw):
    base = dict(sport="nba", market="spread", prob="model", min_edge=0.0, band=(0.15, 0.85),
                side="both", timing="1h", move="none")
    base.update(kw)
    return Rule(**base)


ROWS = [cand(logged="2026-11-20T10:00:00+00:00", p=0.55), cand()]
BOOK = PriceBook([snap("T", "2026-11-21T13:00:00+00:00", .40, .42, .60),
                  snap("T", "2026-11-21T19:00:00+00:00", .50, .52, .50)])


def test_model_generated_after_decision_is_never_used():
    rows = [cand(gen="2026-11-21T20:00:00+00:00")]
    trades, skips = replay(rule(), group_candidates(rows), BOOK, {})
    assert trades == [] and skips["model_after_decision"] == 1


def test_picks_latest_pick_before_decision_and_settles():
    trades, _ = replay(rule(), group_candidates(ROWS), BOOK, {"T": "yes"})
    t = trades[0]
    assert t["p_side"] == pytest.approx(0.70)
    assert t["side"] == "yes" and t["price"] == 0.52 and t["exploratory"] is True
    assert t["pnl_per_contract"] == pytest.approx(1 - 0.52 - t["fee"])


def test_earlier_decision_uses_the_earlier_pick():
    trades, _ = replay(rule(timing="6h", band=(0.15, 0.85)), group_candidates(ROWS), BOOK, {})
    # 6h before = 14:00 -> pick logged 11-20 (0.55), quote 13:00 is 60 min old -> stale
    assert trades == []


def test_unsettled_market_kept_without_pnl():
    trades, _ = replay(rule(), group_candidates(ROWS), BOOK, {})
    assert trades[0]["outcome"] is None and trades[0]["pnl_per_contract"] is None


def test_one_bet_per_game_market_takes_largest_edge():
    rows = [cand(ticker="T-SMALL", p=0.60), cand(ticker="T-BIG-EDGE", p=0.80)]
    book = PriceBook([snap(t, "2026-11-21T19:00:00+00:00", .50, .52, .50) for t in ("T-SMALL", "T-BIG-EDGE")])
    trades, _ = replay(rule(), group_candidates(rows), book, {})
    assert [t["ticker"] for t in trades] == ["T-BIG-EDGE"]


def test_side_band_and_move_filters():
    g = group_candidates(ROWS)
    assert replay(rule(side="no"), g, BOOK, {})[0] == []
    assert replay(rule(band=(0.15, 0.40)), g, BOOK, {})[0] == []
    book = PriceBook([snap("T", "2026-11-21T13:00:00+00:00", .40, .42, .60),
                      snap("T", "2026-11-21T19:00:00+00:00", .50, .52, .50)])
    # prior quote for the move filter is 13:00 (6h before 19:00): mid .41 -> .51, toward YES
    _, s = replay(rule(move="against"), g, book, {})
    assert s["move_filtered"] == 1
    assert len(replay(rule(move="toward"), g, book, {})[0]) == 1


def test_too_close_to_start_and_wide_quote():
    rows = [cand(logged="2026-11-21T19:55:00+00:00")]
    book = PriceBook([snap("T", "2026-11-21T19:50:00+00:00", .50, .52, .50)])
    _, s = replay(rule(timing="earliest"), group_candidates(rows), book, {})
    assert s["too_close_to_start"] == 1
    wide = PriceBook([snap("T", "2026-11-21T19:00:00+00:00", .42, .52, .58)])
    _, s = replay(rule(), group_candidates(ROWS), wide, {})
    assert s["wide_quote"] == 1


def test_half_and_fitted_blends():
    g = group_candidates(ROWS)
    t = replay(rule(prob="half"), g, BOOK, {})[0][0]
    assert t["p_side"] == pytest.approx(0.5 * 0.70 + 0.5 * 0.51)
    with pytest.raises(ValueError):
        replay(rule(prob="fitted"), g, BOOK, {})
    t = replay(rule(prob="fitted"), g, BOOK, {}, blend={"a": 0.0, "b": 1.0, "c": 0.0})[0][0]
    assert t["p_side"] == pytest.approx(0.70, abs=1e-4)


def test_fade_only_buys_no_on_a_longshot_the_model_agrees_with():
    rows = [cand(p=0.15)]
    book = PriceBook([snap("T", "2026-11-21T19:00:00+00:00", .23, .25, .77)])
    t = replay(rule(fade=True, band=(0.70, 0.99), side="no"), group_candidates(rows), book, {})[0]
    assert [x["side"] for x in t] == ["no"]
    rows = [cand(p=0.40)]  # model thinks the longshot is underpriced: no fade
    assert replay(rule(fade=True, band=(0.70, 0.99), side="no"), group_candidates(rows), book, {})[0] == []


def test_rule_ids_are_distinct_and_readable():
    assert rule().id == "nba-spread|model|e0.00|b0.15-0.85|both|1h|none"
    assert rule(fade=True).id.endswith("|fade")


def test_games_filter_and_out_of_scope_rows():
    rows = ROWS + [cand(game="g2"), {**cand(game="g3"), "sport": "pl"}, {**cand(game="g4"), "record": "settle"}]
    g = group_candidates(rows)
    assert {k[1] for k in g} == {"g1", "g2"}
    assert [t["game_id"] for t in replay(rule(), g, BOOK, {}, games={"g1"})[0]] == ["g1"]
