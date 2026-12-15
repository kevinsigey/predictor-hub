"""Forward `timed` shadow rules: decide at start - 1h from the hub's own quotes, judged only after prereg_at."""
from __future__ import annotations

import pytest

from paper import rules, timed
from paper.pricebook import PriceBook

START = "2026-12-20T00:00:00+00:00"


def spec(**prm):
    p = {"prob": "half", "min_edge": 0.02, "band": [0.30, 0.70], "side": "both", "timing": "1h", "move": "none"}
    p.update(prm)
    return {"id": "nba-spread-1h", "kind": "timed", "description": "d", "population": "score", "sport": "nba",
            "market": "spread", "parameters": p, "metric": "net", "prereg_at": "2026-12-16T05:00:00Z",
            "promotion": {"min_n": 150}, "kill": {"max_days": 60, "max_trades": 300}}


def inputs(start=START, logged="2026-12-19T15:00:00+00:00", quote_ts="2026-12-19T22:50:00+00:00"):
    ledger = [{"record": "candidate", "sport": "nba", "market": "spread", "game_id": "G1", "ticker": "T",
               "model_p": 0.70, "logged_at": logged, "model_generated_at": logged, "kickoff": start},
              {"record": "settle", "ticker": "T", "source_result": "yes"}]
    quotes = [{"ticker": "T", "snapshot_ts": quote_ts, "yes_bid": 0.50, "yes_ask": 0.52, "no_ask": 0.50}]
    return timed.inputs(ledger, quotes)


def test_timed_rule_bets_one_hour_before_start_from_the_quote_then():
    [t] = rules.trades(spec(), [], timed=inputs())
    assert t["rule_id"] == "nba-spread-1h" and t["side"] == "yes" and t["price"] == 0.52
    assert t["decided_at"] == "2026-12-19T23:00:00+00:00" and t["pnl_per_contract"] > 0
    assert "exploratory" not in t


def test_timed_rule_counts_only_decisions_after_prereg():
    assert rules.trades(spec(), [], timed=inputs(start="2026-12-16T05:30:00+00:00",
                                                   logged="2026-12-15T15:00:00+00:00",
                                                   quote_ts="2026-12-16T04:20:00+00:00")) == []


def test_no_quote_at_the_decision_means_no_trade_and_no_inputs_means_no_trades():
    assert rules.trades(spec(), [], timed=inputs(quote_ts="2026-12-19T15:30:00+00:00")) == []
    assert rules.trades(spec(), [], timed=None) == []


def test_validate_rejects_a_timed_spec_without_its_parameters_or_with_earliest():
    s = spec()
    del s["parameters"]["move"]
    with pytest.raises(ValueError, match="move"):
        rules.validate(s)
    with pytest.raises(ValueError, match="timing"):
        rules.validate(spec(timing="earliest"))
    assert rules.validate(spec())["kind"] == "timed"


def test_evaluate_passes_timed_inputs_through():
    from paper.report import promotion_test
    from datetime import datetime, timezone
    out, kills = rules.evaluate([spec()], [], [], [], now=datetime(2026, 12, 21, tzinfo=timezone.utc),
                                promotion_test=promotion_test, timed=inputs())
    assert out["nba-spread-1h"]["n_settled"] == 1 and out["nba-spread-1h"]["kind"] == "timed" and kills == []


def test_report_main_judges_a_timed_rule_from_the_quote_files(tmp_path):
    import json
    from paper import report
    from conftest import config
    rules_dir, qdir = tmp_path / "rules", tmp_path / "quotes"
    rules_dir.mkdir(), qdir.mkdir()
    (rules_dir / "nba-spread-1h.json").write_text(json.dumps(spec()))
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(
        json.dumps({"record": "candidate", "sport": "nba", "market": "spread", "game_id": "G1", "ticker": "T",
                    "model_p": 0.70, "logged_at": "2026-12-19T15:00:00+00:00", "kickoff": START}) + "\n")
    (qdir / "2026-12.jsonl").write_text(json.dumps(
        {"ticker": "T", "snapshot_ts": "2026-12-19T22:50:00+00:00", "yes_bid": 0.50, "yes_ask": 0.52,
         "no_ask": 0.50}) + "\n")
    seg, out = tmp_path / "segments.json", tmp_path / "report.json"
    seg.write_text(json.dumps(config()))
    assert report.main(["--ledger", str(ledger), "--segments", str(seg), "--sites-root", str(tmp_path / "none"),
                        "--closing", str(tmp_path / "none.jsonl"), "--rules", str(rules_dir),
                        "--quotes-dir", str(qdir), "--out", str(out)]) == 0
    rule = json.loads(out.read_text())["shadow_rules"]["nba-spread-1h"]
    assert rule["n_trades"] == 1 and rule["n_settled"] == 0


def test_follow_rule_trades_when_the_price_moved_toward_the_model():
    groups, _, results = inputs()
    early = {"ticker": "T", "snapshot_ts": "2026-12-19T16:50:00+00:00", "yes_bid": 0.44, "yes_ask": 0.46, "no_ask": 0.56}
    late = {"ticker": "T", "snapshot_ts": "2026-12-19T22:50:00+00:00", "yes_bid": 0.50, "yes_ask": 0.52, "no_ask": 0.50}
    [t] = rules.trades(spec(move="toward"), [], timed=(groups, PriceBook([early, late]), results))
    assert t["side"] == "yes"
    assert rules.trades(spec(move="toward"), [], timed=(groups, PriceBook([late]), results)) == []
