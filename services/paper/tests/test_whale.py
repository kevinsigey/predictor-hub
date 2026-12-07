"""The NFL large-print watcher (#204 B): detector, scoring, idempotency, rate limits.

PAPER ONLY. No network: the pass runs against a fake client. The golden replay
rebuilds a tape for each of the tracker's 262 scoped settled rows (the raw tapes
are past Kalshi's ~70-day retention) containing the recorded trigger plus decoys
the detector must ignore.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from paper import whale
from paper.fees import kalshi_fee_cents
from paper.whale import (RateLimited, detect_trigger, find_fade_ref, iso, parse_tape, score_fade,
                         taker_fee_dollars)

FIXTURE = Path(__file__).parent / "fixtures" / "whale" / "scoped_settled.jsonl"
ROWS = [json.loads(line) for line in FIXTURE.read_text().splitlines()]


def raw(tid, ts, yes, count, side="yes"):
    return {"trade_id": tid, "created_time": iso(ts), "yes_price_dollars": repr(round(yes, 6)),
            "no_price_dollars": repr(round(1 - yes, 6)), "count_fp": repr(float(count)),
            "taker_side": side}


# ------------------------------------------------------------ 1. golden replay
def golden_tape(r: dict) -> list[dict]:
    anchor, t0, p = r["close_ts"], r["trigger_ts"], r["price"]
    tape = [
        raw("d-small", t0 - 7200, 0.20, 4000),                 # $800: under $1k
        raw("d-pricey", t0 - 120, 0.55, 5000),                 # big but above 30c
        raw("d-no-taker", t0 - 60, 0.20, 10000, side="no"),    # big, but a NO buy
        raw("d-before-window", anchor - 172800 - 3600, 0.10, 20000),
        raw(r["trade_id"], t0, p, r["count"]),                 # the recorded trigger
        raw("d-second", t0 + 60, 0.10, 20000),                 # a later qualifying print
        raw("d-too-soon", t0 + 300, 0.40, 50, side="no"),      # NO print inside the 10m delay
        raw("d-ref", r["exec_ts"], 1 - r["exec_price"], r["contracts"], side="no"),
        raw("d-after", r["exec_ts"] + 60, 0.50, 100),
    ]
    return sorted(tape, key=lambda t: t["created_time"])


def test_fixture_is_the_262_scoped_settled_rows():
    assert len(ROWS) == 262
    assert len({r["trade_id"] for r in ROWS}) == 262


def test_golden_replay_reproduces_every_scoped_row():
    matched = 0
    for r in ROWS:
        tape = parse_tape(golden_tape(r))
        trig = detect_trigger(tape, r["close_ts"])
        assert trig is not None and trig["id"] == r["trade_id"], r["ticker"]
        assert abs(trig["yes"] - r["price"]) <= 0.01
        assert abs(trig["count"] * trig["yes"] - r["notional"]) <= 0.01
        ref = find_fade_ref(tape, trig["ts"])
        assert ref["fade_ref_trade_id"] == "d-ref"
        s = score_fade(ref, r["result"])
        assert s["status"] == "settled"
        assert s["exec_price"] == pytest.approx(r["exec_price"], abs=0.01)
        assert s["position_usd"] == pytest.approx(r["position_usd"], abs=0.01)
        assert s["fee_usd"] == r["fee_usd"]
        assert s["pnl_usd"] == pytest.approx(r["pnl_usd"], abs=0.02)
        matched += 1
    assert matched == 262


def test_window_edges():
    a = 1_800_000_000.0
    big = lambda ts: parse_tape([raw("x", ts, 0.20, 6000)])
    assert detect_trigger(big(a - 172800), a)            # 48h before: in
    assert detect_trigger(big(a - 172801), a) is None    # just before the window
    assert detect_trigger(big(a - 600), a)               # 10 min before: in
    assert detect_trigger(big(a - 599), a) is None       # inside the last 10 min: out
    assert detect_trigger(parse_tape([raw("x", a - 3600, 0.31, 6000)]), a) is None
    assert detect_trigger(parse_tape([raw("x", a - 3600, 0.30, 3333)]), a) is None   # $999.9
    assert detect_trigger(parse_tape([raw("x", a - 3600, 0.30, 3334)]), a)           # $1000.2


# ------------------------------------------------------------------ 3. fees
def test_fee_matches_the_trackers_charged_fee_on_every_row():
    for r in ROWS:
        assert taker_fee_dollars(r["contracts"], r["exec_price"]) == r["fee_usd"], r["ticker"]


def test_hub_fee_function_agrees_only_for_whole_contracts():
    """fees.py takes integer contracts; the tracker charges fractional ones."""
    whole = [r for r in ROWS if r["contracts"] == int(r["contracts"])]
    assert whole
    for r in whole:
        assert kalshi_fee_cents(r["exec_price"] * 100, contracts=int(r["contracts"])) / 100 == r["fee_usd"]
    assert any(kalshi_fee_cents(r["exec_price"] * 100, contracts=max(1, round(r["contracts"]))) / 100
               != r["fee_usd"] for r in ROWS if r["contracts"] != int(r["contracts"]))


# ------------------------------------------------------------ fake Kalshi API
ANCHOR = 1_800_000_000.0
NOW = ANCHOR - 5 * 3600


class FakeClient:
    def __init__(self, markets: dict, tapes: dict, *, fail_on_tape_call: int | None = None,
                 results: dict | None = None):
        self.markets, self.tapes, self.results = markets, tapes, results or {}
        self.fail_on, self.tape_calls, self.polled = fail_on_tape_call, 0, []

    def get(self, path, params=None):
        params = params or {}
        if path == "/events":
            evs = sorted({m["event_ticker"] for m in self.markets.values()
                          if m["event_ticker"].startswith(params["series_ticker"])})
            return {"events": [{"event_ticker": e} for e in evs], "cursor": ""}
        if path == "/markets":
            return {"markets": [m for m in self.markets.values()
                                if m["event_ticker"] == params["event_ticker"]], "cursor": ""}
        if path == "/markets/trades":
            self.tape_calls += 1
            if self.fail_on is not None and self.tape_calls >= self.fail_on:
                raise RateLimited("HTTP 429")
            self.polled.append(params["ticker"])
            trades = [t for t in self.tapes.get(params["ticker"], [])
                      if whale.parse_ts(t["created_time"]) >= params["min_ts"]]
            trades.sort(key=lambda t: t["created_time"], reverse=True)
            start = int(params.get("cursor") or 0)
            page = trades[start:start + params["limit"]]
            more = start + params["limit"] < len(trades)
            return {"trades": page, "cursor": str(start + params["limit"]) if more else ""}
        if path.startswith("/markets/"):
            tk = path.split("/")[-1]
            res = self.results.get(tk)
            return {"market": {"status": "settled" if res else "active", "result": res}}
        raise AssertionError(path)


def market(tk, series="KXNFLGAME", **over):
    m = {"ticker": tk, "event_ticker": f"{series}-26OCT25AAABBB",
         "expected_expiration_time": iso(ANCHOR),
         "close_time": iso(ANCHOR + 2 * 86400)}   # the placeholder, ~2 days after the game
    m.update(over)
    return m


def whale_tape(tid="w1", ts=ANCHOR - 3 * 3600):
    return [raw(tid, ts, 0.25, 6000), raw("n1", ts + 700, 0.30, 400, side="no"),
            raw("n2", ts + 800, 0.30, 400, side="no")]


def run(client, tmp_path, now=NOW):
    return whale.run(client, now=now, triggers_path=tmp_path / "t.jsonl",
                     state_path=tmp_path / "s.json")


def lines(tmp_path):
    p = tmp_path / "t.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_a_pass_writes_trigger_and_fade_reference(tmp_path):
    c = FakeClient({"A": market("A")}, {"A": whale_tape()})
    s = run(c, tmp_path)
    assert s["complete"] and s["new_triggers"] == 1 and s["new_fade_refs"] == 1
    trig, ref = lines(tmp_path)
    assert trig["record"] == "trigger" and trig["series"] == "KXNFLGAME" and trig["league"] == "NFL"
    assert trig["trigger_price"] == 0.25 and trig["trigger_dollars"] == 1500.0
    assert trig["hours_to_close_at_trigger"] == 3.0 and trig["tape_truncated"] is False
    assert ref["fade_ref_price"] == pytest.approx(0.70) and ref["fade_ref_trade_id"] == "n1"


def test_settlement_scores_the_fade_once(tmp_path):
    c = FakeClient({"A": market("A")}, {"A": whale_tape()}, results={"A": "no"})
    s = run(c, tmp_path)
    assert s["new_scores"] == 1
    score = lines(tmp_path)[-1]
    assert score["record"] == "fade_score" and score["result"] == "no"
    assert score["position_usd"] == pytest.approx(100.0)
    assert score["pnl_usd"] > 0 and score["fee_usd"] > 0
    run(c, tmp_path)
    assert sum(1 for x in lines(tmp_path) if x["record"] == "fade_score") == 1
    folded = whale.fold(lines(tmp_path))["A"]
    assert folded["score_status"] == "settled" and folded["position_usd"] == 100.0


# ------------------------------------------------------------ 4. idempotency
def test_repolling_writes_no_duplicates(tmp_path):
    c = FakeClient({"A": market("A"), "B": market("B", "KXNFLTOTAL")},
                   {"A": whale_tape(), "B": whale_tape("w2")})
    run(c, tmp_path)
    before = (tmp_path / "t.jsonl").read_text()
    for _ in range(3):
        run(c, tmp_path)
    assert (tmp_path / "t.jsonl").read_text() == before
    # even with the watermark thrown away, the same tape adds nothing
    (tmp_path / "s.json").unlink()
    run(c, tmp_path)
    assert (tmp_path / "t.jsonl").read_text() == before


# ---------------------------------------------------------------- 5. 429
def test_429_stops_the_pass_persists_watermarks_and_resumes(tmp_path, monkeypatch, capsys):
    mk = {t: market(t) for t in ("A", "B", "C")}
    tapes = {"A": whale_tape("wa"), "B": whale_tape("wb"), "C": whale_tape("wc")}
    c = FakeClient(mk, tapes, fail_on_tape_call=2)
    s = run(c, tmp_path)
    assert s["complete"] is False and "429" in s["error"]
    assert s["markets_scanned"] == 1 and s["markets_in_window"] == 3
    assert c.tape_calls == 2                      # stopped at once, no retry-hammering
    state = json.loads((tmp_path / "s.json").read_text())
    assert set(state["watermarks"]) == {"A"}      # the interrupted market is NOT advanced
    assert {x["market_ticker"] for x in lines(tmp_path)} == {"A"}

    c2 = FakeClient(mk, tapes)                    # next pass: no 429
    s2 = run(c2, tmp_path)
    assert s2["complete"] and s2["markets_scanned"] == 3
    assert sorted(c2.polled) == ["A", "B", "C"]
    trig = [x for x in lines(tmp_path) if x["record"] == "trigger"]
    assert sorted(x["market_ticker"] for x in trig) == ["A", "B", "C"]

    # the CLI says so, and exits nonzero
    monkeypatch.setattr(whale, "KalshiClient", lambda: FakeClient(mk, tapes, fail_on_tape_call=1))
    monkeypatch.setattr(whale.time, "time", lambda: NOW)
    rc = whale.main(["--triggers", str(tmp_path / "t2.jsonl"), "--state", str(tmp_path / "s2.json")])
    err = capsys.readouterr().err
    assert rc == 3 and "incomplete pass" in err


def test_resume_reads_only_trades_newer_than_the_watermark(tmp_path):
    c = FakeClient({"A": market("A")}, {"A": whale_tape()})
    run(c, tmp_path)
    mark = json.loads((tmp_path / "s.json").read_text())["watermarks"]["A"]
    assert mark == whale.parse_ts(whale_tape()[-1]["created_time"])


# ------------------------------------------------------------- 6. the anchor
def test_the_anchor_is_expected_expiration_not_close_time(tmp_path):
    # A print 3h before the game. Judged against the placeholder close_time
    # (game + 2 days) it is 51h out, outside the window: zero triggers.
    c = FakeClient({"A": market("A")}, {"A": whale_tape()})
    run(c, tmp_path)
    trig = lines(tmp_path)[0]
    assert trig["anchor_source"] == "expected_expiration_time" and trig["anchor"] == iso(ANCHOR)
    # and a print inside the placeholder's window but outside the real one is ignored
    late = {"A": [raw("late", ANCHOR + 5 * 3600, 0.2, 9000)]}
    sub = tmp_path / "x"
    sub.mkdir()
    assert run(FakeClient({"A": market("A")}, late), sub)["new_triggers"] == 0


def test_occurrence_datetime_is_the_fallback_and_close_time_never_is(tmp_path):
    m = market("A", expected_expiration_time=None, occurrence_datetime=iso(ANCHOR))
    assert whale.anchor_of(m) == (ANCHOR, "occurrence_datetime")
    only_close = market("A", expected_expiration_time=None)
    assert whale.anchor_of(only_close) is None
    c = FakeClient({"A": only_close}, {"A": whale_tape()})
    s = run(c, tmp_path)
    assert s["no_anchor"] == 1 and s["new_triggers"] == 0 and c.tape_calls == 0


def test_only_markets_within_48h_get_tape_polls(tmp_path):
    far = market("FAR", expected_expiration_time=iso(NOW + 72 * 3600))
    near = market("NEAR", expected_expiration_time=iso(NOW + 47 * 3600))
    c = FakeClient({"FAR": far, "NEAR": near}, {})
    run(c, tmp_path)
    assert c.polled == ["NEAR"]


def test_other_series_are_never_enumerated(tmp_path):
    c = FakeClient({"X": market("X", "KXNBAGAME")}, {"X": whale_tape()})
    assert run(c, tmp_path)["markets_in_window"] == 0


def test_tape_cap_sets_the_truncated_flag(tmp_path):
    big = [raw(f"t{i}", ANCHOR - 40 * 3600 + i, 0.5, 10) for i in range(10_500)]
    c = FakeClient({"A": market("A")}, {"A": big + whale_tape(ts=ANCHOR - 41 * 3600)})
    run(c, tmp_path)
    assert json.loads((tmp_path / "s.json").read_text())["truncated"] == ["A"]
    assert c.tape_calls == 10
