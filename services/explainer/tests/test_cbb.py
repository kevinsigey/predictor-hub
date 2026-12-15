"""College basketball is served from the published snapshot, not a /facts API.

CBB has no running API: CBB_Predictor commits `data/site/cbb.json` and the site
reads that file. So the bundle is built here, from the same file, and every
figure in it is one the site already shows.
"""
import copy
from datetime import datetime, timezone

import httpx
import pytest
import respx

from explainer.cbb import facts_from_snapshot
from explainer.config import SERVED_SPORTS
from explainer.facts import Facts
from explainer.template import explain_from_template

from conftest import make

URL = "https://raw.example/cbb.json"
GID = "2027:AuburnMiddle Tennessee12-15"

SNAP = {
    "generated_at": "2026-12-15T13:15:25+00:00",
    "games": [{
        "game_id": GID, "tip_off": "2026-12-16T01:00:00+00:00", "date": "2026-12-15",
        "home": "Middle Tennessee", "away": "Auburn", "neutral": True,
        "home_rank": 192, "away_rank": 20, "pred_margin": -15.65, "pred_total": 146.3,
        "home_win_prob": 0.0833, "kalshi_home_prob": 0.025,
    }],
    "rankings": [
        {"rank": 20, "team": "Auburn", "off": 120.0, "dfn": 95.0},
        {"rank": 192, "team": "Middle Tennessee", "off": 105.0, "dfn": 104.0},
        {"rank": 1, "team": "Illinois", "off": 135.0, "dfn": 94.0},
    ],
    "results": {
        "pre_tip": {"correct": 108, "n": 144},
        "picks": [{"date": "2026-12-14", "home": "Wyoming", "away": "Winthrop", "pick": "Wyoming",
                   "prob": 0.965, "home_pts": 88, "away_pts": 79, "hit": True, "pre_tip": True}],
    },
}
NOW = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)


def snap(**game):
    s = copy.deepcopy(SNAP)
    s["games"][0].update(game)
    return s


def test_cbb_is_served():
    assert "cbb" in SERVED_SPORTS


def test_an_upcoming_game_becomes_a_valid_bundle():
    f = Facts(**facts_from_snapshot(SNAP, GID, NOW))
    assert (f.sport, f.title, f.status, f.pick_timing) == ("cbb", "Auburn at Middle Tennessee", "upcoming", "pre_kickoff")
    assert f.pick == {"label": "Auburn", "prob": pytest.approx(0.9167)}
    by = {m.market: m.model_dump() for m in f.markets}
    assert by["moneyline"]["model"] == {"Middle Tennessee": 0.0833, "Auburn": pytest.approx(0.9167)}
    assert by["spread"]["model_margin"] == -15.65 and "line" not in by["spread"]
    assert by["total"]["model_total"] == 146.3
    assert f.record == {"label": "Picks made before tip-off", "hits": 108, "settled": 144}
    assert f.result is None


def test_matchups_rank_offence_against_defence_and_say_who_they_favour():
    rows = {r["id"]: r for r in facts_from_snapshot(SNAP, GID, NOW)["context"]["matchups"]}
    # Auburn's offence is 2nd of 3, Middle Tennessee's defence 3rd: favours Auburn, the pick.
    away = rows["away_offence"]
    assert (away["attacker"], away["attacker_rank"], away["defender_rank"], away["n_teams"]) == ("Auburn", 2, 3, 3)
    assert away["toward_pick"] is True
    # Middle Tennessee's offence is 3rd, Auburn's defence 2nd: also favours Auburn.
    assert rows["home_offence"]["toward_pick"] is True
    assert Facts(**facts_from_snapshot(SNAP, GID, NOW)).context["rating_facts"]


def test_a_snapshot_taken_after_tip_off_is_a_rebuilt_pick():
    f = facts_from_snapshot(snap(tip_off="2026-12-15T12:00:00+00:00"), GID, NOW)
    assert (f["status"], f["pick_timing"]) == ("live", "rebuilt")


def test_a_game_with_no_tip_time_cannot_claim_pre_tip():
    assert facts_from_snapshot(snap(tip_off=None), GID, NOW)["pick_timing"] == "unknown"


def test_an_unknown_game_is_none():
    assert facts_from_snapshot(SNAP, "nope", NOW) is None


def test_the_template_answers_a_cbb_bundle_and_says_tip_off():
    rebuilt = facts_from_snapshot(snap(tip_off="2026-12-15T12:00:00+00:00"), GID, NOW)
    out = explain_from_template(rebuilt)
    assert out["verdict"] and "tip-off" in str(out)


@pytest.mark.asyncio
async def test_the_service_reads_the_snapshot_url(tmp_path, no_news):
    ex = make(tmp_path, key=None)
    ex.settings.sport_api_cbb = URL
    with respx.mock(assert_all_called=True) as mock:
        mock.get(URL).mock(return_value=httpx.Response(200, json=SNAP))
        out = await ex.explain("cbb", GID)
    assert out["sport"] == "cbb" and out["pick"]["label"] == "Auburn" and out["verdict"]


@pytest.mark.asyncio
async def test_the_service_404s_a_game_not_in_the_snapshot(tmp_path, no_news):
    from explainer.service import NotFound
    ex = make(tmp_path, key=None)
    ex.settings.sport_api_cbb = URL
    with respx.mock() as mock:
        mock.get(URL).mock(return_value=httpx.Response(200, json=SNAP))
        with pytest.raises(NotFound):
            await ex.explain("cbb", "nope")
