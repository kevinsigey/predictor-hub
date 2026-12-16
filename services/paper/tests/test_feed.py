"""The VPS feed merge: append only rows the repo file does not already hold."""
import json

from paper import feed


def _lines(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def test_merge_appends_only_new_rows_and_skips_torn_lines(tmp_path):
    path = tmp_path / "closing.jsonl"
    path.write_text(_lines({"ticker": "A", "observed_at": "t1", "yes_price": 0.4}))
    body = _lines({"ticker": "A", "observed_at": "t1", "yes_price": 0.4},
                  {"ticker": "A", "observed_at": "t2", "yes_price": 0.5}) + '{"torn\n'
    assert feed.merge(path, body, ("ticker", "observed_at")) == 1
    assert feed.merge(path, body, ("ticker", "observed_at")) == 0  # idempotent
    rows = [json.loads(l) for l in path.read_text().splitlines()]
    assert [r["observed_at"] for r in rows] == ["t1", "t2"]


def test_main_pulls_closing_and_both_months_and_tolerates_a_dead_feed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    served = {
        "https://f/closing.jsonl": _lines({"ticker": "A", "observed_at": "t1"}),
        "https://f/quotes/2026-12.jsonl": _lines({"ticker": "A", "snapshot_ts": "s1"}),
    }
    got = []

    def get(url):
        got.append(url)
        return (200, served[url]) if url in served else (404, "")

    from datetime import datetime, timezone
    assert feed.main(get, ["--base", "https://f"], now=datetime(2026, 12, 1, tzinfo=timezone.utc)) == 0
    assert "https://f/quotes/2026-11.jsonl" in got
    assert (tmp_path / "data/paper/closing.jsonl").read_text().count("\n") == 1
    assert (tmp_path / "data/paper/quotes/2026-12.jsonl").read_text().count("\n") == 1
    assert feed.main(lambda url: (0, ""), ["--base", "https://f"]) == 0  # feed down: warn, never fail the job


def test_rows_missing_a_key_field_are_skipped(tmp_path):
    path = tmp_path / "q.jsonl"
    body = _lines({"ticker": "A"}, {"snapshot_ts": "s"}, {"ticker": "A", "snapshot_ts": "s"})
    assert feed.merge(path, body, ("ticker", "snapshot_ts")) == 1


def test_a_non_data_200_warns(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    feed.main(lambda url: (200, "<html>hub page</html>"), ["--base", "https://f"])
    assert "no rows" in capsys.readouterr().err


def test_append_after_a_torn_last_line_keeps_the_new_row(tmp_path):
    path = tmp_path / "closing.jsonl"
    path.write_text('{"ticker": "A", "observed_at": "t1"}\n{"torn')
    assert feed.merge(path, _lines({"ticker": "B", "observed_at": "t2"}), ("ticker", "observed_at")) == 1
    rows = [json.loads(l) for l in path.read_text().splitlines() if l != '{"torn']
    assert [r["ticker"] for r in rows] == ["A", "B"]
