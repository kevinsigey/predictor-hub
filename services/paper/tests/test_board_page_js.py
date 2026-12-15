"""The page's board falls back to report.shadow_rules when report.json has no `board` yet."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = Path(__file__).resolve().parents[3] / "paper.html"


def _run(report: dict):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    lib = re.search(r"(\(function \(root\) \{.*?\}\)\(typeof window[^\n]*\);)", HTML.read_text(encoding="utf-8"), re.S)
    assert lib, "PaperLib script block not found"
    js = "var window = {};\n" + lib.group(1) + "\nconsole.log(JSON.stringify(window.PaperLib.boardOf(" + json.dumps(report) + ")));"
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_board_is_used_when_present():
    b = {"goal": "g", "rows": [{"id": "x", "status": "eligible"}], "counts": {"eligible": 1}, "search": {}}
    assert _run({"board": b}) == b


def test_old_report_without_board_still_lists_the_shadow_rules():
    rep = {"shadow_rules": {
        "b": {"status": "killed", "n_settled": 0, "description": "Rule B. More.", "one_sided_p": None,
              "days_since_prereg": 9, "promotion": {"min_n": 150}},
        "a": {"status": "collecting", "n_settled": 5, "description": "Rule A. More.", "one_sided_p": 0.25,
              "days_since_prereg": 3, "promotion": {"min_n": 150, "net_cents_per_contract": -2.0, "net_ci95": [-9, 5]}}}}
    out = _run(rep)
    assert [r["id"] for r in out["rows"]] == ["a", "b"]
    assert out["rows"][0]["title"] == "Rule A" and out["rows"][0]["p_edge"] == 0.75
    assert out["counts"] == {"eligible": 0, "collecting": 1, "killed": 1}
