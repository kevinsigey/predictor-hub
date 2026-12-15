"""Preregistered shadow rules: written down before their data, judged only on it.

A rule is a JSON spec in `data/paper/rules/<id>.json`. It names what it bets,
the exact threshold and metric, `prereg_at` (UTC), the promotion test and the
kill limits, all before a single row it will be judged on exists. Then:

  * only ledger rows DECIDED after `prereg_at` count -- a row decided earlier is
    the data the idea came from, not evidence for it;
  * a rule is killed at its kill limit (60 days or 300 trades, whichever comes
    first) unless it is eligible by then. A kill is appended to
    `data/paper/rules/kills.jsonl` and is terminal: a killed id never reports
    anything but killed again, whatever its later trades look like;
  * shadows never change live behaviour. Nothing in `log.py`, `settle.py` or the
    segment gate reads this module; the report only says "eligible", and
    promotion to live needs Kevin's approval.

The only population implemented is the ledger's score rows (one per game and
market, the earliest proven pre-start observation of the YES rung). A trade is
one contract of a side at that side's own ask, held to settlement, net of the
Kalshi taker fee. The spec's `kind` says how the side is chosen:

  * "disagreement" (the default): the model's side when |model_p - mid| is big;
  * "strict_edge": p = 0.5*model_p + 0.5*mid, trade the side with the larger
    p_side - ask - fee - margin, only if that is >= 0 and the price filters hold;
  * "timed": decide at the stated time before the start (parameters.timing,
    "6h" or "1h") from the latest model candidate and the latest Kalshi quote at
    or before that moment (paper/timed.py, priced from the hub's 15-minute
    quotes), one bet per game-market; only decisions after prereg_at count;
  * "market_blend": the same gate with p = logistic(a + b*logit(model_p) +
    c*logit(mid)), a/b/c frozen in the spec by scripts/fit_market_blend.py. Its
    summary also carries the paired per-game log loss of the blend vs the mid.

Specs that share a `family` get a Holm-adjusted one-sided p beside their own
promotion test. "Eligible" is still the promotion test alone.

PAPER ONLY.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

from . import sources, stats
from .fees import kalshi_fee_cents
from .ledger import is_replay

RULES_DIR = Path("data/paper/rules")
KILLS_FILE = "kills.jsonl"

#: The kill limits a spec may not loosen.
MAX_DAYS = 60
MAX_TRADES = 300

REQUIRED = ("id", "description", "population", "sport", "market", "parameters", "metric",
            "prereg_at", "promotion", "kill")
KINDS = ("disagreement", "strict_edge", "market_blend", "timed")
#: Parameters each non-default kind cannot run without.
KIND_PARAMS = {
    "strict_edge": ("min_edge_after_fee", "min_lead_minutes", "max_spread_points",
                    "min_price", "max_price", "min_yes_price"),
}
KIND_PARAMS["market_blend"] = KIND_PARAMS["strict_edge"] + ("a", "b", "c")
KIND_PARAMS["timed"] = ("prob", "min_edge", "band", "side", "timing", "move")


def validate(spec: dict) -> dict:
    """The spec, or ValueError. A rule that cannot be read is not a rule."""
    missing = [k for k in REQUIRED if k not in spec]
    if missing:
        raise ValueError(f"rule {spec.get('id')!r} is missing {missing}")
    if spec.get("kind", "disagreement") not in KINDS:
        raise ValueError(f"rule {spec['id']}: unknown kind {spec.get('kind')!r}")
    lacking = [k for k in KIND_PARAMS.get(spec.get("kind"), ()) if k not in spec["parameters"]]
    if lacking:
        raise ValueError(f"rule {spec['id']}: {spec['kind']} needs parameters {lacking}")
    if spec.get("kind") == "timed" and (spec["parameters"]["timing"] not in ("6h", "1h")
                                         or spec["parameters"]["prob"] not in ("model", "half")):
        raise ValueError(f"rule {spec['id']}: timed needs timing 6h|1h and prob model|half")
    if spec["population"] != "score":
        raise ValueError(f"rule {spec['id']}: unknown population {spec['population']!r}")
    stamp = sources.parse_ts(spec["prereg_at"])
    if stamp is None or not spec["prereg_at"].endswith(("Z", "+00:00")):
        raise ValueError(f"rule {spec['id']}: prereg_at must be a UTC timestamp")
    written = sources.parse_ts(spec.get("written_at"))
    if written is not None and stamp < written:
        raise ValueError(f"rule {spec['id']}: prereg_at may not precede written_at")
    kill = spec["kill"]
    if not (0 < kill.get("max_days", 0) <= MAX_DAYS and 0 < kill.get("max_trades", 0) <= MAX_TRADES):
        raise ValueError(f"rule {spec['id']}: kill limits may not exceed {MAX_DAYS} days / {MAX_TRADES} trades")
    return spec


def load(directory: Path | str = RULES_DIR) -> tuple[list[dict], list[dict]]:
    """(validated specs, kill records) from the rules directory."""
    directory = Path(directory)
    if not directory.is_dir():
        return [], []
    specs = [validate(json.loads(p.read_text(encoding="utf-8")))
             for p in sorted(directory.glob("*.json"))]
    kills_path = directory / KILLS_FILE
    kills = [json.loads(line) for line in kills_path.read_text(encoding="utf-8").splitlines()
             if line.strip()] if kills_path.exists() else []
    return specs, kills


def append_kills(records: list[dict], directory: Path | str = RULES_DIR) -> None:
    """Append-only, like the ledger."""
    if not records:
        return
    path = Path(directory) / KILLS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record, sort_keys=True) + "\n")


def trades(spec: dict, score_rows: list[dict], *, timed=None) -> list[dict]:
    """The rule's trades: one per qualifying score row decided after prereg_at.

    `timed` is (groups, book, results) from `timed.inputs`; without it a timed rule has no trades.
    """
    kind = spec.get("kind", "disagreement")
    if kind == "timed":
        return _timed_trades(spec, timed) if timed else []
    if kind == "disagreement":
        return _disagreement_trades(spec, score_rows)
    if kind == "strict_edge":
        return _edge_trades(spec, score_rows, lambda p, mid: 0.5 * p + 0.5 * mid)
    if kind == "market_blend":
        return _edge_trades(spec, score_rows, blend_fn(spec["parameters"]))
    raise ValueError(f"rule {spec['id']}: unknown kind {kind!r}")


def _timed_trades(spec: dict, inputs) -> list[dict]:
    from .timed import Rule, replay  # timed imports blend_fn from here
    prm, prereg = spec["parameters"], sources.parse_ts(spec["prereg_at"])
    rule = Rule(spec["sport"], spec["market"], prm["prob"], float(prm["min_edge"]), tuple(prm["band"]),
                prm["side"], prm["timing"], prm["move"])
    made, _ = replay(rule, *inputs)
    out = []
    for t in made:
        if sources.parse_ts(t["decided_at"]) > prereg:
            t.pop("exploratory", None)
            out.append({**t, "rule_id": spec["id"]})
    return out


def _logit(p: float) -> float:
    p = stats._clip(p)
    return math.log(p / (1.0 - p))


def blend_fn(prm: dict):
    """p_blend(model_p, mid) = logistic(a + b*logit(model_p) + c*logit(mid)), inputs clipped."""
    a, b, c = float(prm["a"]), float(prm["b"]), float(prm["c"])
    return lambda p, mid: 1.0 / (1.0 + math.exp(-(a + b * _logit(p) + c * _logit(mid))))


def _eligible_rows(spec: dict, score_rows: list[dict]):
    """(row, decided, start, ask, mid, model_p) for the spec's rows decided after prereg_at."""
    prereg = sources.parse_ts(spec["prereg_at"])
    for row in score_rows:
        if row.get("sport") != spec["sport"] or row.get("market") != spec["market"] or is_replay(row):
            continue
        decided = sources.parse_ts(row.get("price_observed_at") or row.get("logged_at"))
        start = sources.parse_ts(row.get("kickoff"))
        if decided is None or start is None or decided <= prereg:
            continue
        ask, mid, p = row.get("market_price"), row.get("market_mid"), row.get("model_p")
        if not all(isinstance(v, (int, float)) for v in (ask, mid, p)):
            continue
        yield row, decided, start, ask, mid, p


def _edge_trades(spec: dict, score_rows: list[dict], prob) -> list[dict]:
    """strict_edge / market_blend: the side with the larger edge after fee and margin."""
    prm = spec["parameters"]
    out = []
    for row, decided, start, ask, mid, p in _eligible_rows(spec, score_rows):
        if (start - decided).total_seconds() < 60.0 * prm["min_lead_minutes"]:
            continue
        bid = round(2.0 * mid - ask, 4)
        if ask - bid > prm["max_spread_points"] / 100.0 + 1e-9:  # float: 0.50-0.42 > 0.08
            continue
        p_yes = prob(p, mid)
        sides = []
        for side, p_side, price in (("yes", p_yes, ask), ("no", 1.0 - p_yes, round(1.0 - bid, 4))):
            if not (0.01 < price < 0.99):
                continue
            fee = kalshi_fee_cents(price * 100.0, contracts=1) / 100.0
            sides.append((p_side - price - fee - prm["min_edge_after_fee"], side, p_side, price, fee))
        if not sides:
            continue
        edge, side, p_side, price, fee = max(sides)
        if edge < 0 or not (prm["min_price"] <= price <= prm["max_price"]):
            continue
        if side == "yes" and price < prm["min_yes_price"]:
            continue
        outcome = row.get("outcome")
        pnl = None
        if outcome in ("yes", "no"):
            pnl = round((1.0 if outcome == side else 0.0) - price - fee, 6)
        out.append({"rule_id": spec["id"], "game_id": row.get("game_id"), "ticker": row.get("ticker"),
                    "side": side, "price": price, "fee": fee, "p_side": round(p_side, 6),
                    "edge": round(edge, 6), "decided_at": decided.isoformat(), "outcome": outcome,
                    "pnl_per_contract": pnl})
    return out


def blend_logloss(spec: dict, score_rows: list[dict]) -> dict:
    """Paired per-game log loss, mid minus blend (positive = blend better), games resampled.

    Over every settled score row the rule could have seen (decided after
    prereg_at), not just its trades: the question is whether the blend prices
    the population better than the market does.
    """
    blend = blend_fn(spec["parameters"])
    groups: dict = {}
    for row, _, _, _, mid, p in _eligible_rows(spec, score_rows):
        if row.get("outcome") not in ("yes", "no"):
            continue
        y = 1 if row["outcome"] == "yes" else 0
        groups.setdefault(row.get("game_id"), []).append(
            stats.log_loss(mid, y) - stats.log_loss(blend(p, mid), y))
    c = stats.cluster_ci(groups, by_row=False)
    r6 = lambda x: round(x, 6)
    return {"n_games": len(groups), "n_rows": sum(len(v) for v in groups.values()),
            "paired_logloss_diff": r6(c["mean"]) if c else None,
            "paired_logloss_diff_ci95": [r6(c["ci"][0]), r6(c["ci"][1])] if c else None}


def one_sided_p(settled: list[dict]) -> float | None:
    """Bootstrap p for H0 'net c/contract <= 0': share of game-resampled draws not above 0.

    The same resampling as promotion_test's net leg (stats.cluster_ci, by_row).
    """
    by_game: dict[str, list[float]] = {}
    for t in settled:
        by_game.setdefault(str(t["game_id"]), []).append(100.0 * float(t["pnl_per_contract"]))
    c = stats.cluster_ci(by_game, by_row=True)
    if c is None or len(by_game) < 2:
        return None
    # +1 correction: a finite bootstrap never proves p == 0.
    return round(max(1.0 - c["p_positive"], 1.0 / (stats.SCORE_ITERS + 1)), 6)


def holm(pvalues: list[float | None]) -> list[float]:
    """Holm step-down adjusted p-values, in input order. A missing p counts as 1."""
    ps = [1.0 if p is None else float(p) for p in pvalues]
    m = len(ps)
    adj, running = [0.0] * m, 0.0
    for rank, i in enumerate(sorted(range(m), key=lambda i: ps[i])):
        running = max(running, min(1.0, (m - rank) * ps[i]))
        adj[i] = running
    return adj


def _disagreement_trades(spec: dict, score_rows: list[dict]) -> list[dict]:
    prm = spec["parameters"]
    prereg = sources.parse_ts(spec["prereg_at"])
    out = []
    for row in score_rows:
        if row.get("sport") != spec["sport"] or row.get("market") != spec["market"] or is_replay(row):
            continue
        decided = sources.parse_ts(row.get("price_observed_at") or row.get("logged_at"))
        start = sources.parse_ts(row.get("kickoff"))
        if decided is None or start is None or decided <= prereg:
            continue
        if (start - decided).total_seconds() < 3600.0 * prm["min_lead_hours"]:
            continue
        ask, mid, p = row.get("market_price"), row.get("market_mid"), row.get("model_p")
        if not all(isinstance(v, (int, float)) for v in (ask, mid, p)):
            continue
        bid = round(2.0 * mid - ask, 4)
        if ask - bid > prm["max_spread_points"] / 100.0 + 1e-9:  # float: 0.50-0.42 > 0.08
            continue
        d = p - mid
        if abs(d) < prm["min_disagreement"]:
            continue
        # The model's side, at that side's own ask: Kalshi's NO ask is 1 - YES bid.
        side = "yes" if d > 0 else "no"
        price = ask if side == "yes" else round(1.0 - bid, 4)
        if not (0.01 < price < 0.99):
            continue
        fee = kalshi_fee_cents(price * 100.0, contracts=1) / 100.0
        outcome = row.get("outcome")
        pnl = None
        if outcome in ("yes", "no"):
            pnl = round((1.0 if outcome == side else 0.0) - price - fee, 6)
        out.append({"rule_id": spec["id"], "game_id": row.get("game_id"), "ticker": row.get("ticker"),
                    "side": side, "price": price, "fee": fee, "disagreement": round(d, 6),
                    "decided_at": decided.isoformat(), "outcome": outcome, "pnl_per_contract": pnl})
    return out


def evaluate(specs: list[dict], kills: list[dict], score_rows: list[dict],
             incumbent: list[dict], *, now: datetime, promotion_test, timed=None) -> tuple[dict, list[dict]]:
    """({rule id: summary}, new kill records). `promotion_test` is report's three legs."""
    killed = {k["rule_id"]: k for k in kills}
    out, new_kills = {}, []
    for spec in specs:
        made = trades(spec, score_rows, timed=timed)
        settled = [t for t in made if t["pnl_per_contract"] is not None]
        games = {t["game_id"] for t in made}
        inc = [r for r in incumbent if r.get("sport") == spec["sport"] and r.get("market") == spec["market"]
               and r.get("game_id") in games and isinstance(r.get("pnl_per_contract"), (int, float))]
        promo = promotion_test(settled, inc, min_n=spec["promotion"]["min_n"])
        days = (now - sources.parse_ts(spec["prereg_at"])).total_seconds() / 86400.0
        kill = killed.get(spec["id"])
        if kill is None and not promo["eligible"] and (
                days >= spec["kill"]["max_days"] or len(made) >= spec["kill"]["max_trades"]):
            kill = {"record": "rule_kill", "rule_id": spec["id"], "killed_at": now.isoformat(),
                    "reason": "kill limit reached without passing the promotion test",
                    "n_trades": len(made), "days": round(days, 2)}
            new_kills.append(kill)
            killed[spec["id"]] = kill
        status = "killed" if kill else ("eligible" if promo["eligible"] else "collecting")
        out[spec["id"]] = {
            "id": spec["id"], "description": spec["description"], "sport": spec["sport"],
            "market": spec["market"], "prereg_at": spec["prereg_at"], "status": status,
            "kill": kill, "kill_limits": spec["kill"], "days_since_prereg": round(max(days, 0.0), 2),
            "n_trades": len(made), "n_settled": len(settled), "n_games": len(games),
            "n_yes": sum(1 for t in made if t["side"] == "yes"),
            "n_no": sum(1 for t in made if t["side"] == "no"),
            # Score rows carry no size, so a shadow's fill rate is not measured.
            "fill_rate": None,
            "promotion": promo,
            "kind": spec.get("kind", "disagreement"),
            "one_sided_p": one_sided_p(settled),
        }
        if spec.get("kind") == "market_blend":
            out[spec["id"]]["blend_logloss"] = blend_logloss(spec, score_rows)
    # Holm across each declared family, beside (never instead of) the promotion test.
    families: dict[str, list[str]] = {}
    for spec in specs:
        if spec.get("family"):
            families.setdefault(spec["family"], []).append(spec["id"])
    for family, ids in families.items():
        for rid, adj in zip(ids, holm([out[rid]["one_sided_p"] for rid in ids])):
            out[rid]["family"] = {"id": family, "size": len(ids), "holm_p": round(adj, 6)}
    return out, new_kills
