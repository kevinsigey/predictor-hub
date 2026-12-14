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


# --- title futures (KXMARMAD) ---------------------------------------------------

FUTURE_BANDS = [[0.05, 0.1], [0.1, 0.2], [0.2, 0.3], [0.3, 0.4], [0.4, 0.5], [0.5, 0.6], [0.6, 0.7],
                [0.7, 0.8], [0.8, 0.9], [0.9, 1.01]]
CBB_FUT_CFG = config(segments=[{"segment": "cbb:champion", "sport": "cbb", "market": "champion"}],
                     confidence_buckets_by_sport={"cbb:champion": FUTURE_BANDS})


def title_snapshot(**over) -> dict:
    snap = cbb_snapshot()
    snap["tournament"] = {"as_of": snap["generated_at"], "selection_sunday": "2027-03-14", "teams": [
        {"team": "Illinois", "p_title": 0.43, "kalshi_title": 0.26, "kalshi_title_ticker": "KXMARMAD-27-ILL"},
        {"team": "Duke", "p_title": 0.08, "kalshi_title": None, "kalshi_title_ticker": None}]}
    snap["tournament"].update(over)
    return snap


def title_row(ticker="KXMARMAD-27-ILL", snapshot_ts="2026-12-14T15:00:00+00:00", **over):
    return kalshi_row(series="KXMARMAD", stat="champion", line=None, event_ticker="KXMARMAD-27", ticker=ticker,
                      title="Will Illinois win the College Basketball National Championship?", player=None,
                      occurrence="2027-04-13T14:00:00Z", snapshot_ts=snapshot_ts,
                      **{"yes_ask": 0.27, "yes_bid": 0.25, "no_ask": 0.75, "no_bid": 0.73, **over})


def build_title(rows, snapshot=None):
    from paper import sources
    from paper.log import candidate_rows
    return candidate_rows(list(rows), {"cbb": sources.snapshot_games(snapshot or title_snapshot(), "cbb")}, CBB_FUT_CFG)


def test_a_title_future_is_priced_from_p_title_by_its_exact_ticker():
    made, _ = build_title([title_row()])
    assert [r["kind"] for r in made] == ["candidate"]
    assert made[0]["model_p"] == pytest.approx(0.43) and made[0]["game_id"] == "cbb:2027:title"
    assert made[0]["market"] == "champion" and made[0]["side"] == "yes"


def test_market_bands_apply_only_to_that_market():
    from paper import segments
    assert segments.buckets(CBB_FUT_CFG, "cbb", "champion")[0] == (0.05, 0.1)
    assert segments.buckets(CBB_FUT_CFG, "cbb", "moneyline")[0] == (0.5, 0.6)
    assert segments.buckets(CBB_FUT_CFG, "cbb")[0] == (0.5, 0.6)


def test_the_live_config_allow_lists_title_futures_with_their_own_bands():
    import json
    from pathlib import Path
    from paper import segments
    live = json.loads((Path(__file__).resolve().parents[3] / "data/paper/segments.json").read_text())
    assert segments.match(live, sport="cbb", market="champion") is not None
    assert segments.buckets(live, "cbb", "champion") == segments.buckets(live, "f1")  # same long-shot bands as F1
    assert segments.buckets(live, "cbb", "moneyline")[0] == (0.5, 0.6)


def test_a_title_future_with_no_model_ticker_is_not_priced():
    made, skipped = build_title([title_row(ticker="KXMARMAD-27-DUKE")])
    assert made == [] and skipped.get("no_model_probability") == 1


def test_title_prices_stop_at_selection_sunday():
    # The December outlook is the model only until the field is set; once the tournament starts it does not
    # know who has been knocked out, so no title price from Selection Sunday on is paired with it.
    made, skipped = build_title([title_row(snapshot_ts="2027-03-14T12:00:00+00:00")])
    assert made == [] and skipped.get("price_at_or_after_kickoff") == 1


def test_no_tournament_block_means_no_title_game():
    from paper import sources
    snap = cbb_snapshot()
    snap["tournament"] = None
    assert "cbb:2027:title" not in sources.snapshot_games(snap, "cbb")
    made, skipped = build_title([title_row()], snapshot=snap)
    assert made == []


def test_other_march_madness_series_are_not_title_futures():
    row = title_row(ticker="KXMARMADROUND-27S16-ILL")
    row.update(series="KXMARMADROUND", stat="round", event_ticker="KXMARMADROUND-27S16")
    made, _ = build_title([row])
    assert made == []


def with_bracket(snap: dict, first_tip="2027-03-16T22:40:00+00:00") -> dict:
    snap["tournament"]["bracket"] = {"year": 2027, "first_tip": first_tip, "teams": [
        {"team": "Illinois", "p_title": 0.38, "kalshi_title_ticker": "KXMARMAD-27-ILL"}]}
    return snap


def test_after_selection_sunday_the_real_bracket_prices_titles_until_the_first_tip():
    snap = with_bracket(title_snapshot())
    made, _ = build_title([title_row(snapshot_ts="2027-03-15T12:00:00+00:00")], snapshot=snap)
    assert [r["kind"] for r in made] == ["candidate"] and made[0]["model_p"] == pytest.approx(0.38)
    made, skipped = build_title([title_row(snapshot_ts="2027-03-16T22:40:00+00:00")], snapshot=snap)
    assert made == [] and skipped.get("price_at_or_after_kickoff") == 1


def test_a_bracket_without_a_first_tip_keeps_the_selection_sunday_cutoff():
    snap = with_bracket(title_snapshot(), first_tip=None)
    made, skipped = build_title([title_row(snapshot_ts="2027-03-15T12:00:00+00:00")], snapshot=snap)
    assert made == [] and skipped.get("price_at_or_after_kickoff") == 1
