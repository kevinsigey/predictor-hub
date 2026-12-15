"""Price book: the latest Kalshi quote at or before a moment, never a stale one."""
from __future__ import annotations

from paper.pricebook import PriceBook
from paper.sources import parse_ts as ts


def snap(ticker, stamp, yb, ya, na, result=None):
    return {"ticker": ticker, "snapshot_ts": stamp, "yes_bid": yb, "yes_ask": ya, "no_ask": na, "result": result}


def test_latest_quote_at_or_before_regardless_of_order():
    b = PriceBook([snap("T", "2026-11-01T12:20:00+00:00", .50, .52, .50),
                   snap("T", "2026-11-01T12:00:00+00:00", .40, .42, .60),
                   snap("T", "2026-11-01T12:20:00+00:00", .50, .52, .50)])
    q = b.quote_at("T", ts("2026-11-01T12:25:00+00:00"))
    assert (q.yes_ask, q.no_ask, q.mid) == (.52, .50, .51)
    assert b.quote_at("T", ts("2026-11-01T11:59:00+00:00")) is None


def test_stale_quote_is_skipped():
    b = PriceBook([snap("T", "2026-11-01T12:00:00+00:00", .40, .42, .60)])
    assert b.quote_at("T", ts("2026-11-01T12:31:00+00:00")) is None
    assert b.quote_at("T", ts("2026-11-01T12:30:00+00:00")) is not None


def test_ticker_filter_and_results():
    b = PriceBook([snap("T", "2026-11-01T12:00:00+00:00", .4, .42, .6),
                   snap("T", "2026-11-02T03:00:00+00:00", None, None, None, result="yes"),
                   snap("U", "2026-11-01T12:00:00+00:00", .4, .42, .6, result="no")], tickers={"T"})
    assert b.results() == {"T": "yes"}
    assert b.quote_at("U", ts("2026-11-01T12:00:00+00:00")) is None


def test_mid_needs_a_two_sided_book():
    b = PriceBook([snap("T", "2026-11-01T12:00:00+00:00", 0, .42, 1.0)])
    assert b.quote_at("T", ts("2026-11-01T12:00:00+00:00")).mid is None


def test_load_adds_the_hub_quote_files_to_the_site_snapshots(tmp_path):
    import gzip
    import json
    from paper import pricebook
    lines = tmp_path / "sites" / "NBA_Predictor" / "data" / "lines"
    lines.mkdir(parents=True)
    with gzip.open(lines / "2026-12-15.jsonl.gz", "wt") as f:
        f.write(json.dumps(snap("T", "2026-12-15T15:30:00+00:00", 0.40, 0.42, 0.60)) + "\n")
    qdir = tmp_path / "quotes"
    qdir.mkdir()
    (qdir / "2026-12.jsonl").write_text(json.dumps(snap("T", "2026-12-15T23:00:00+00:00", 0.50, 0.52, 0.50)) + "\n")
    book = pricebook.load(tmp_path / "sites", ["nba"], {"T"}, quotes_dir=qdir)
    assert book.quote_at("T", ts("2026-12-15T23:10:00+00:00")).yes_ask == 0.52
    assert book.quote_at("T", ts("2026-12-15T15:45:00+00:00")).yes_ask == 0.42
    assert pricebook.load(tmp_path / "sites", ["nba"], {"T"}, quotes_dir=tmp_path / "none") \
        .quote_at("T", ts("2026-12-15T23:10:00+00:00")) is None
