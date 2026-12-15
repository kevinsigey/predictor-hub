"""Search CLI: tune freezes the family before the holdout; the holdout is opened once."""
from __future__ import annotations

import gzip
import json
from datetime import datetime, timedelta, timezone

import pytest

from paper import search


def run_fixture(tmp_path, stage):
    lines = tmp_path / "sites" / "NBA_Predictor" / "data" / "lines"
    if not lines.exists():
        lines.mkdir(parents=True)
        rows, snaps = [], []
        base = datetime(2026, 11, 20, 20, tzinfo=timezone.utc)
        for i in range(20):
            start = base + timedelta(days=i)
            t = f"T{i}"
            rows.append({"record": "candidate", "sport": "nba", "market": "moneyline", "game_id": f"g{i}",
                         "ticker": t, "logged_at": (start - timedelta(hours=8)).isoformat(),
                         "kickoff": start.isoformat(), "model_p": 0.6})
            for h in (8, 7, 1):
                snaps.append({"ticker": t, "snapshot_ts": (start - timedelta(hours=h)).isoformat(),
                              "yes_bid": 0.48, "yes_ask": 0.50, "no_ask": 0.52})
            snaps.append({"ticker": t, "snapshot_ts": (start + timedelta(hours=4)).isoformat(),
                          "result": "yes" if i % 3 else "no"})
        with gzip.open(lines / "kalshi_nba_lines_2026-11-20.jsonl.gz", "wt") as f:
            f.write("\n".join(json.dumps(s) for s in snaps))
        (tmp_path / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    return search.main(["--sites-root", str(tmp_path / "sites"), "--ledger", str(tmp_path / "ledger.jsonl"),
                        "--out", str(tmp_path / "out"), "--stage", stage])


def test_holdout_needs_frozen_candidates_first(tmp_path):
    with pytest.raises(SystemExit, match="run --stage tune first"):
        run_fixture(tmp_path, "holdout")


def test_holdout_refuses_to_run_twice_and_tune_is_locked_after(tmp_path):
    assert run_fixture(tmp_path, "tune") == 0
    assert run_fixture(tmp_path, "holdout") == 0
    with pytest.raises(SystemExit, match="holdout already opened"):
        run_fixture(tmp_path, "holdout")
    with pytest.raises(SystemExit, match="holdout already opened"):
        run_fixture(tmp_path, "tune")


def test_tune_writes_every_rule_exploratory_and_freezes_family(tmp_path):
    run_fixture(tmp_path, "tune")
    rows = [json.loads(l) for l in (tmp_path / "out" / "tune.jsonl").read_text().splitlines()]
    assert len(rows) == 504 * len(search.MARKETS) and all(r["exploratory"] for r in rows)
    fam = json.loads((tmp_path / "out" / "candidates.json").read_text())
    assert set(fam["hypotheses"]) == {"longshot-fade", "nba-clv"} and "blends" in fam


def test_holdout_only_scores_games_in_the_window(tmp_path):
    run_fixture(tmp_path, "tune")
    run_fixture(tmp_path, "holdout")
    out = json.loads((tmp_path / "out" / "holdout.json").read_text())
    starts = [t["start"] for m in out["trades"].values() for t in m]
    assert all("2026-12-01" <= s < "2026-12-16" for s in starts)
