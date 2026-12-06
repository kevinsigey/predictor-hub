"""
NFL large-print watcher and standalone fade scoring. PAPER ONLY.

Part of kevinsigey/predictor-hub#204 (package B). No orders, no credentials: every
request is an unauthenticated read against Kalshi's public API.

The signal (spec section 3, exact):

  * Trigger: the FIRST taker YES buy of >= $1,000 notional at a YES price <= $0.30,
    in [anchor - 48h, anchor - 10 min]. One trigger per market ticker.
  * Fade: NO on the same market. Reference print = the first trade at or after
    trigger + 10 min; the paper fill is that trade's NO price, position =
    min($100, that trade's NO dollar depth), taker fee = ceil-to-cent of
    0.07 * C * P * (1 - P).
  * Series: KXNFLGAME, KXNFLSPREAD, KXNFLTOTAL only.

The "large print" is one anonymous trade on the public tape. The tape carries no
trader identifier and nothing here tries to recover one.

The anchor is the market's real event time: `expected_expiration_time`, else
`occurrence_datetime`. An OPEN market's `close_time` is a placeholder about two
days after the game, so it is never used for an open market; `close_time` is
only used to anchor a SETTLED market. A market with no usable anchor is skipped
and counted, never guessed.

Files (append-only JSONL, one record per kind per market ticker):
  data/paper/whale_triggers.jsonl   record = trigger | fade_ref | fade_score
  data/paper/whale_state.json       per-market watermarks (newest scanned trade ts)

Failure handling: on HTTP 429 (or any other fetch failure) the pass STOPS at
once, the watermarks of markets that were fully scanned are saved, and `run`
returns complete=False. A market whose scan was interrupted keeps its old
watermark, so the next pass re-reads it. An incomplete pass never reports a
trigger count for the markets it did not scan.

The fee: services/paper/paper/fees.py takes an INTEGER contract count and a
whole-cent price. The tracker this reproduces charges for a fractional contract
count (position $ / price), so on 72 of the 262 golden rows the hub's function
differs from the tracker's charged fee. `taker_fee_dollars` below is the
tracker's arithmetic (ceil-to-cent, exact decimals); fees.py is left untouched.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"

NFL_SERIES = ("KXNFLGAME", "KXNFLSPREAD", "KXNFLTOTAL")

TRIGGERS_PATH = Path("data/paper/whale_triggers.jsonl")
STATE_PATH = Path("data/paper/whale_state.json")

MIN_NOTIONAL = 1000.0
MAX_YES_PRICE = 0.30
WINDOW_BEFORE_S = 48 * 3600
WINDOW_END_BEFORE_S = 600        # trigger must be at or before anchor - 10 min
FADE_DELAY_S = 600
POSITION_CAP_USD = 100.0
SCAN_AHEAD_S = 48 * 3600         # tape polls start 48h before the anchor
SCAN_BEHIND_S = 12 * 3600        # ...and stop 12h after it (late prints still need a look)
MAX_TAPE_PAGES = 10
PAGE_LIMIT = 1000
MIN_INTERVAL_S = 0.16            # <= 7 requests/second
MAX_REQUESTS = 900               # hard per-pass guard

REC_TRIGGER = "trigger"
REC_FADE_REF = "fade_ref"
REC_FADE_SCORE = "fade_score"


class FetchError(RuntimeError):
    """A read failed; the pass must stop and say it is incomplete."""


class RateLimited(FetchError):
    """HTTP 429."""


# --------------------------------------------------------------- client ---
class KalshiClient:
    """Unauthenticated, read-only, paced GETs. Nothing here can write to Kalshi."""

    def __init__(self, base: str = BASE_URL, *, sleep=time.sleep):
        self.base = base
        self.requests = 0
        self._sleep = sleep

    def get(self, path: str, params: dict | None = None) -> dict:
        if self.requests >= MAX_REQUESTS:
            raise FetchError(f"request cap {MAX_REQUESTS} reached")
        self.requests += 1
        self._sleep(MIN_INTERVAL_S)
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                   "User-Agent": "paper-whale/1"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise RateLimited("HTTP 429") from exc
            raise FetchError(f"HTTP {exc.code} for {path}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise FetchError(f"{type(exc).__name__} for {path}") from exc


# ----------------------------------------------------------------- time ---
def parse_ts(value) -> float | None:
    """ISO-8601 string -> epoch seconds, or None when missing or unreadable."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def anchor_of(market: dict) -> tuple[float, str] | None:
    """(epoch, source) for an OPEN market, or None. Never `close_time`."""
    for key in ("expected_expiration_time", "occurrence_datetime"):
        ts = parse_ts(market.get(key))
        if ts is not None:
            return ts, key
    return None


# ----------------------------------------------------------------- fees ---
def taker_fee_dollars(contracts: float, price: float) -> float:
    """ceil-to-cent of 0.07 * C * P * (1 - P), exact decimal arithmetic."""
    if contracts <= 0:
        return 0.0
    cents = (Decimal("0.07") * Decimal(contracts) * Decimal(str(price))
             * (1 - Decimal(str(price))) * 100)
    return float(cents.to_integral_value(rounding=ROUND_CEILING)) / 100.0


# ------------------------------------------------------------- detection ---
def parse_tape(trades: list[dict]) -> list[dict]:
    """Raw API trades -> time-ordered dicts (ts, yes, no, count, side_yes, id)."""
    out = []
    for t in trades:
        ts = parse_ts(t.get("created_time"))
        if ts is None:
            continue
        try:
            out.append({"ts": ts, "yes": float(t["yes_price_dollars"]),
                        "no": float(t["no_price_dollars"]), "count": float(t["count_fp"]),
                        "side_yes": t.get("taker_side") == "yes", "id": t.get("trade_id")})
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda x: x["ts"])
    return out


def detect_trigger(tape: list[dict], anchor_ts: float) -> dict | None:
    """The first qualifying print in [anchor - 48h, anchor - 10 min], or None."""
    for t in tape:
        if (t["side_yes"] and t["yes"] <= MAX_YES_PRICE
                and t["count"] * t["yes"] >= MIN_NOTIONAL
                and anchor_ts - WINDOW_BEFORE_S <= t["ts"] <= anchor_ts - WINDOW_END_BEFORE_S):
            return t
    return None


def find_fade_ref(tape: list[dict], trigger_ts: float) -> dict | None:
    """The first trade at or after trigger + 10 min, as a NO fill; None if not seen yet.

    Like the tracker: it is THAT trade or nothing. If its NO price is not a
    tradable price the fade is unexecutable; the search does not slide on to a
    later trade.
    """
    t0 = trigger_ts + FADE_DELAY_S
    for t in tape:
        if t["ts"] < t0:
            continue
        price = t["no"]
        depth = t["count"] * price
        ok = 0.0 < price < 1.0 and depth > 0
        return {"fade_ref_trade_id": t["id"], "fade_ref_ts": iso(t["ts"]),
                "fade_ref_price": price, "fade_ref_depth_usd": round(depth, 4),
                "fade_ref_count": t["count"], "fade_ref_unexecutable": not ok}
    return None


def score_fade(ref: dict | None, result: str) -> dict:
    """The standalone fade at settlement; field names mirror the tracker ledger."""
    if ref is None or ref.get("fade_ref_unexecutable"):
        return {"status": "unexecutable", "result": result,
                "note": "no executable print >=10m after trigger"}
    price = float(ref["fade_ref_price"])
    position = min(POSITION_CAP_USD, float(ref["fade_ref_count"]) * price)
    contracts = position / price
    win = result == "no"
    fee = taker_fee_dollars(contracts, price)
    pnl = contracts * ((1.0 if win else 0.0) - price) - fee
    return {"status": "settled", "result": result, "exec_price": price,
            "exec_ts": ref["fade_ref_ts"], "position_usd": position,
            "contracts": contracts, "fee_usd": fee, "pnl_usd": pnl}


# ---------------------------------------------------------------- files ---
def read_records(path: Path = TRIGGERS_PATH) -> list[dict]:
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()]


def fold(records: list[dict]) -> dict[str, dict]:
    """ticker -> trigger record with its fade_ref / fade_score fields folded on.

    The file is append-only; this is the read-side merge. The first record of
    each kind per ticker wins, so a stray duplicate can change nothing.
    """
    out: dict[str, dict] = {}
    for rec in records:
        tk = rec.get("market_ticker")
        kind = rec.get("record")
        if kind == REC_TRIGGER:
            out.setdefault(tk, {k: v for k, v in rec.items() if k != "record"})
    seen = set()
    for rec in records:
        tk, kind = rec.get("market_ticker"), rec.get("record")
        if tk in out and kind in (REC_FADE_REF, REC_FADE_SCORE) and (tk, kind) not in seen:
            seen.add((tk, kind))
            body = {k: v for k, v in rec.items() if k not in ("record", "market_ticker")}
            if kind == REC_FADE_SCORE:
                body = {"score_" + k if k == "status" else k: v for k, v in body.items()}
            out[tk].update(body)
    return out


def _append(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")


def load_state(path: Path = STATE_PATH) -> dict:
    if Path(path).exists():
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"watermarks": {}, "truncated": []}


def save_state(state: dict, path: Path = STATE_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


# ------------------------------------------------------------- the pass ---
def _paged(client, path: str, params: dict, key: str, max_pages: int) -> tuple[list[dict], bool]:
    """All pages (newest first for trades). truncated=True when the cap binds."""
    items: list[dict] = []
    cursor = ""
    for _ in range(max_pages):
        body = client.get(path, {**params, **({"cursor": cursor} if cursor else {})})
        items += body.get(key) or []
        cursor = body.get("cursor") or ""
        if not cursor:
            return items, False
    return items, True


def open_markets(client) -> list[dict]:
    """Open in-scope markets via /events then /markets?event_ticker (spec section 9)."""
    out = []
    for series in NFL_SERIES:
        events, _ = _paged(client, "/events", {"series_ticker": series, "status": "open",
                                               "limit": 200}, "events", 5)
        for ev in events:
            mk, _ = _paged(client, "/markets", {"event_ticker": ev["event_ticker"],
                                                "limit": 1000}, "markets", 3)
            for m in mk:
                m.setdefault("series_ticker", series)
                out.append({**m, "_series": series})
    return out


def _tape(client, ticker: str, min_ts: float) -> tuple[list[dict], bool]:
    # /markets/trades?ticker= is the form the reference tracker used against the
    # live API; it returns the same rows as /markets/{ticker}/trades.
    raw, trunc = _paged(client, "/markets/trades",
                        {"ticker": ticker, "min_ts": int(min_ts), "limit": PAGE_LIMIT},
                        "trades", MAX_TAPE_PAGES)
    return parse_tape(raw), trunc


def _trigger_record(m: dict, trig: dict, anchor: float, source: str, trunc: bool) -> dict:
    return {"record": REC_TRIGGER, "market_ticker": m["ticker"],
            "event_ticker": m.get("event_ticker"), "series": m["_series"], "league": "NFL",
            "trigger_trade_id": trig["id"], "trigger_ts": iso(trig["ts"]),
            "trigger_price": trig["yes"], "trigger_dollars": round(trig["count"] * trig["yes"], 2),
            "trigger_contracts": trig["count"],
            "hours_to_close_at_trigger": round((anchor - trig["ts"]) / 3600.0, 2),
            "anchor": iso(anchor), "anchor_source": source,
            "fade_ref_ts": None, "fade_ref_price": None, "fade_ref_depth_usd": None,
            "tape_truncated": trunc}


def run(client, *, now: float | None = None, triggers_path: Path = TRIGGERS_PATH,
        state_path: Path = STATE_PATH) -> dict:
    """One pass. Returns a summary; `complete` is False if anything stopped it."""
    now = time.time() if now is None else now
    state = load_state(state_path)
    marks: dict = state.setdefault("watermarks", {})
    truncated = set(state.setdefault("truncated", []))
    records = read_records(triggers_path)
    known = fold(records)
    summary = {"complete": True, "error": None, "markets_in_window": 0, "markets_scanned": 0,
               "no_anchor": 0, "new_triggers": 0, "new_fade_refs": 0, "new_scores": 0}

    def log(rec):
        _append(triggers_path, rec)

    def fade_ref_step(ticker, trig_ts, tape):
        entry = known[ticker]
        if entry.get("fade_ref_trade_id") or entry.get("fade_ref_price") is not None:
            return
        ref = find_fade_ref(tape, trig_ts)
        if ref:
            log({"record": REC_FADE_REF, "market_ticker": ticker, **ref})
            entry.update(ref)
            summary["new_fade_refs"] += 1

    try:
        markets = open_markets(client)
        todo = []
        for m in markets:
            a = anchor_of(m)
            if a is None:
                summary["no_anchor"] += 1
                continue
            if a[0] - SCAN_AHEAD_S <= now <= a[0] + SCAN_BEHIND_S:
                todo.append((a[0], a[1], m))
        todo.sort(key=lambda x: x[0])
        summary["markets_in_window"] = len(todo)

        for anchor, source, m in todo:
            tk = m["ticker"]
            wm = marks.get(tk)
            floor = anchor - WINDOW_BEFORE_S - 300
            tape, trunc = _tape(client, tk, max(wm, floor) if wm else floor)
            if tk not in known:
                trig = detect_trigger(tape, anchor)
                if trig:
                    rec = _trigger_record(m, trig, anchor, source, trunc)
                    log(rec)
                    known[tk] = {k: v for k, v in rec.items() if k != "record"}
                    summary["new_triggers"] += 1
            if tk in known:
                fade_ref_step(tk, parse_ts(known[tk]["trigger_ts"]), tape)
            if tape:
                marks[tk] = max(wm or 0.0, tape[-1]["ts"])
            if trunc:
                truncated.add(tk)
            summary["markets_scanned"] += 1

        # Settlement: score every trigger whose market has resolved.
        for tk, entry in sorted(known.items()):
            if entry.get("score_status"):
                continue
            body = client.get(f"/markets/{tk}")
            mk = body.get("market", {})
            if mk.get("status") not in ("settled", "finalized") or mk.get("result") not in ("yes", "no"):
                continue
            if entry.get("fade_ref_price") is None:
                trig_ts = parse_ts(entry["trigger_ts"])
                tape, _ = _tape(client, tk, trig_ts + FADE_DELAY_S)
                fade_ref_step(tk, trig_ts, tape)
            ref = entry if entry.get("fade_ref_price") is not None else None
            if ref is not None and "fade_ref_count" not in ref:
                ref = None
            scored = score_fade(ref, mk["result"])
            log({"record": REC_FADE_SCORE, "market_ticker": tk,
                 "settled_at": iso(now), **scored})
            entry["score_status"] = scored["status"]
            summary["new_scores"] += 1
    except FetchError as exc:
        summary["complete"] = False
        summary["error"] = str(exc)
    finally:
        state["truncated"] = sorted(truncated)
        state["updated_at"] = iso(now)
        save_state(state, state_path)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    parser.add_argument("--triggers", default=str(TRIGGERS_PATH))
    parser.add_argument("--state", default=str(STATE_PATH))
    args = parser.parse_args(argv)
    s = run(KalshiClient(), triggers_path=Path(args.triggers), state_path=Path(args.state))
    if not s["complete"]:
        print(f"incomplete pass: stopped on {s['error']}; scanned {s['markets_scanned']} of "
              f"{s['markets_in_window']} markets in window; watermarks saved; "
              f"{s['new_triggers']} trigger(s) found so far (unscanned markets are NOT counted as "
              "having none)", file=sys.stderr)
        return 3
    print(f"pass complete: {s['markets_scanned']} markets scanned, {s['new_triggers']} new trigger(s), "
          f"{s['new_fade_refs']} fade reference(s), {s['new_scores']} scored, "
          f"{s['no_anchor']} without an anchor")
    return 0


if __name__ == "__main__":
    sys.exit(main())
