"""CBB (men's college basketball): Kalshi rows join the CBB_Predictor snapshot by team codes.

The snapshot (`data/public_snapshot.json`, a link to `data/site/cbb.json`) lists each game with the Kalshi codes
already split from its matched moneyline event, so the join needs no name matching. `tip_off` is ESPN's start and
is the game's true start for the no-hindsight rule.
"""
from __future__ import annotations

import math

import pytest
from conftest import config, kalshi_row

CBB_CFG = config(segments=[
    {"segment": "cbb:moneyline", "sport": "cbb", "market": "moneyline"},
    {"segment": "cbb:total", "sport": "cbb", "market": "total"},
    {"segment": "cbb:spread", "sport": "cbb", "market": "spread"},
])
EVENT = "26DEC14ASUORST"


def cbb_snapshot(**game_over) -> dict:
    game = {"game_id": "2027:Arizona St.Oregon St.12-14", "tip_off": "2026-12-15T03:00:00+00:00",
            "date": "2026-12-14", "home": "Oregon St.", "away": "Arizona St.", "pred_margin": 6.42,
            "pred_total": 157.8, "home_win_prob": 0.715, "kalshi_event": f"KXNCAAMBGAME-{EVENT}",
            "home_kalshi": "ORST", "away_kalshi": "ASU"}
    game.update(game_over)
    return {"generated_at": "2026-12-14T14:00:00+00:00", "model": {"name": "A-tuned", "sigma": 11.3, "total_sigma": 17.0},
            "games": [game]}


def cbb_row(*, suffix="ORST", title="Oregon St. wins", series="KXNCAAMBGAME", stat="moneyline", line=None, **over):
    event = f"{series}-{EVENT}"
    return kalshi_row(series=series, stat=stat, line=line, event_ticker=event, ticker=f"{event}-{suffix}", title=title,
                      player=None, occurrence="2026-12-15T05:00:00+00:00",
                      **{"snapshot_ts": "2026-12-14T15:00:00+00:00", **over})  # after the model, before tip-off


def build(rows, snapshot=None):
    from paper import sources
    from paper.log import candidate_rows
    return candidate_rows(list(rows), {"cbb": sources.snapshot_games(snapshot or cbb_snapshot(), "cbb")}, CBB_CFG)


def test_cbb_is_a_ledger_sport_read_from_cbb_predictor():
    from paper import sources
    assert sources.SITE_FOR_SPORT["cbb"] == "CBB_Predictor"
    assert sources.event_parts(f"KXNCAAMBGAME-{EVENT}")["sport"] == "cbb"
    assert sources.event_parts("KXNCAAFGAME-26OCT24BUFFMOH")["sport"] == "cfb"


def test_moneyline_joins_and_takes_each_sides_probability():
    home, _ = build([cbb_row(yes_ask=0.55, yes_bid=0.53)])
    away, _ = build([cbb_row(suffix="ASU", title="Arizona St. wins", yes_ask=0.20, yes_bid=0.18)])
    assert [r["kind"] for r in home] == ["candidate"] and home[0]["model_p"] == pytest.approx(0.715)
    assert home[0]["game_id"] == "2027:Arizona St.Oregon St.12-14"
    assert away[0]["model_p"] == pytest.approx(0.285)


def test_total_is_priced_at_its_own_line_from_total_sigma():
    row = cbb_row(series="KXNCAAMBTOTAL", stat="total", suffix="146", line=145.5,
                  title="Over 145.5 points scored", yes_ask=0.55, yes_bid=0.53)
    made, _ = build([row])
    assert made[0]["model_p"] == pytest.approx(0.5 * (1 - math.erf((145.5 - 157.8) / 17.0 / math.sqrt(2))), abs=1e-6)


def test_spread_side_comes_from_the_ticker_code():
    row = cbb_row(series="KXNCAAMBSPREAD", stat="spread", suffix="ASU3", line=2.5,
                  title="Arizona St. wins by over 2.5 points", yes_ask=0.30, yes_bid=0.28, no_bid=0.70, no_ask=0.72)
    made, skipped = build([row])
    p_away_by_3 = 0.5 * (1 - math.erf((2.5 - (-6.42)) / 11.3 / math.sqrt(2)))
    assert made and made[0]["model_p"] == pytest.approx(p_away_by_3, abs=1e-6)


def test_games_without_codes_or_tip_off_are_left_out_and_starts_come_from_tip_off():
    from paper import sources
    assert sources.snapshot_games(cbb_snapshot(home_kalshi=None), "cbb") == {}
    assert sources.snapshot_games(cbb_snapshot(tip_off=None), "cbb") == {}
    starts = sources.game_starts(cbb_snapshot(), "cbb")
    assert starts["2027:Arizona St.Oregon St.12-14"].isoformat() == "2026-12-15T03:00:00+00:00"


def test_a_price_seen_before_the_model_ran_is_only_a_shadow():
    made, _ = build([cbb_row(yes_ask=0.55, yes_bid=0.53, snapshot_ts="2026-12-14T13:00:00+00:00")])
    assert [r["kind"] for r in made] == ["shadow"]


def test_bracket_futures_are_not_game_rows():
    row = kalshi_row(series="KXMARMAD", stat="champion", line=None, event_ticker="KXMARMAD-27",
                     ticker="KXMARMAD-27-ILL", title="Illinois", player=None, occurrence="2027-04-06T03:00:00+00:00",
                     yes_ask=0.27, yes_bid=0.25)
    made, _ = build([row])
    assert made == []
