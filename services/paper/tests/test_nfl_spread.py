"""NFL spread: the margin reaches the game entry, and each rung resolves to a side.

Kalshi's KXNFLSPREAD ladder is a margin market ("Cleveland wins by over 7.5
points?", ticker suffix `CLE8`), priced from the site's predicted_margin and
sigma. The snapshot spells Jacksonville "JAX" and the Rams "LA"; Kalshi says
"JAC" and "LAR", so the loader translates those two.
"""
from __future__ import annotations

import math

import pytest
from conftest import config

from paper import sources
from paper.log import candidate_rows

CFG = config(segments=[{"segment": "nfl:spread", "sport": "nfl", "market": "spread"}])
MU, SIGMA = 4.0, 13.0


def snapshot(home="CLE", away="CIN"):
    return {
        "generated_at": "2026-12-05T12:00:00+00:00",
        "weeks": {"13": {
            "games": [{"game_id": "g1", "gameday": "2026-12-06T18:00:00", "home_team": home,
                       "away_team": away, "home_score": None, "away_score": None}],
            "predictions": {"g1": {"home_win_prob": 0.6, "away_win_prob": 0.4,
                                   "predicted_margin": MU, "sigma": SIGMA,
                                   "predicted_total": 44.0, "total_sigma": 12.0}},
        }},
    }


def rung(code, line, title, event="KXNFLSPREAD-26DEC06CINCLE", **over):
    row = {
        "snapshot_ts": "2026-12-05T20:00:00+00:00", "series": "KXNFLSPREAD", "stat": "spread",
        "event_ticker": event, "ticker": f"{event}-{code}{int(line) + 1}",
        "title": title, "player": None, "line": line,
        "yes_bid": 0.10, "yes_ask": 0.12, "no_bid": 0.88, "no_ask": 0.90,
        "last": 0.11, "volume": 100.0, "open_interest": 100.0, "status": "active",
        "result": None, "settlement_value": None,
        "occurrence": "2026-12-06T21:00:00+00:00", "close_time": "2026-12-08T00:00:00+00:00",
    }
    row.update(over)
    return row


def p_over(mu, sigma, line):
    return 0.5 * (1.0 - math.erf((line - mu) / sigma / math.sqrt(2.0)))


def run(rows, snap=None):
    """(scored rungs, skip tally). `scores` holds every priced rung before the edge filter."""
    games = sources.snapshot_games(snap or snapshot(), "nfl")
    scores: list[dict] = []
    _, skipped = candidate_rows(rows, {"nfl": games}, CFG, scores=scores)
    return scores, skipped


def test_the_loader_publishes_the_margin_and_its_sigma():
    game = sources.snapshot_games(snapshot(), "nfl")["g1"]
    assert (game["margin_mu"], game["margin_sigma"]) == (MU, SIGMA)


def test_each_side_prices_at_p_margin_over_the_line():
    home = rung("CLE", 7.5, "Cleveland wins by over 7.5 points?")
    away = rung("CIN", 7.5, "Cincinnati wins by over 7.5 points?")
    rows, _ = run([home, away])
    by_ticker = {r["ticker"]: r for r in rows}
    assert by_ticker[home["ticker"]]["model_p"] == pytest.approx(p_over(MU, SIGMA, 7.5))
    assert by_ticker[away["ticker"]]["model_p"] == pytest.approx(p_over(-MU, SIGMA, 7.5))


def test_jacksonville_and_the_rams_join_under_kalshis_codes():
    snap = snapshot(home="LA", away="JAX")
    ev = "KXNFLSPREAD-26DEC06JACLAR"
    row = rung("JAC", 3.5, "Jacksonville wins by over 3.5 points?", event=ev)
    rows, skipped = run([row], snap)
    assert len(rows) == 1 and rows[0]["model_p"] == pytest.approx(p_over(-MU, SIGMA, 3.5))


def test_an_unresolvable_rung_is_skipped_with_its_reason():
    row = rung("PIT", 7.5, "Pittsburgh wins by over 7.5 points?")
    rows, skipped = run([row])
    assert rows == [] and skipped == {"no_model_probability": 1}
