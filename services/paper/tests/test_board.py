"""The strategy board: the page's first answer, one row per preregistered strategy."""
from __future__ import annotations

import json
from pathlib import Path

from paper import report

GOAL = "Find a rule that earns after fees on games it was never tuned on."


def summary(status, settled=0, p=None, days=3.0, net=None, ci=None):
    return {"status": status, "n_settled": settled, "n_trades": settled, "one_sided_p": p,
            "days_since_prereg": days, "description": "Rule. More.",
            "promotion": {"min_n": 150, "net_cents_per_contract": net, "net_ci95": ci}}


def test_board_sorts_and_counts(tmp_path):
    b = report.board({"a": summary("collecting", 20, 0.3), "b": summary("killed"),
                      "c": summary("collecting", 5, 0.1), "d": summary("eligible", 160, 0.01)},
                     search_dir=tmp_path)
    assert [r["id"] for r in b["rows"]] == ["d", "c", "a", "b"]
    assert b["rows"][1]["target"] == 150 and b["rows"][1]["p_edge"] == 0.9
    assert b["goal"] == GOAL
    assert b["counts"] == {"eligible": 1, "collecting": 2, "killed": 1}


def test_board_never_says_edge_below_the_bar(tmp_path):
    b = report.board({"a": summary("collecting", 149, 0.001)}, search_dir=tmp_path)
    assert b["rows"][0]["status"] == "collecting"


def test_board_unknown_p_is_none_not_zero(tmp_path):
    b = report.board({"a": summary("collecting", 0, None)}, search_dir=tmp_path)
    assert b["rows"][0]["p_edge"] is None


def test_board_reads_the_search_outputs(tmp_path):
    (tmp_path / "tune.jsonl").write_text("\n".join(json.dumps({"id": str(i)}) for i in range(7)))
    (tmp_path / "holdout.json").write_text(json.dumps({"family_size": 3, "verdicts": {
        "x": {"survives": False}, "y": {"survives": True}, "z": {"survives": False}}}))
    s = report.board({}, search_dir=tmp_path)["search"]
    assert (s["n_rules_tried"], s["n_candidates"], s["n_survivors"]) == (7, 3, 1)


def test_page_leads_with_the_board_and_collapses_the_rest():
    html = (Path(__file__).resolve().parents[3] / "paper.html").read_text(encoding="utf-8")
    main = html[html.index("<main"):]
    assert main.index('id="board"') < main.index("<details")
    assert "Model health" in html and "Backtest log" in html
    assert 'id="rule-cards"' not in html  # the board replaces the card wall
