"""The segment report: does any market actually have an edge after fees?

Prints one row per segment and writes the same numbers to `data/paper/report.json`.

The gate, exactly as the brief states it. A segment may be called "has an edge"
only when ALL of:

  * at least 300 settled paper bets in that segment,
  * a paired bootstrap confidence interval on mean pnl whose LOWER bound is above
    zero — not merely one that excludes zero, since a segment which lost all 300
    of its bets also excludes zero, and
  * a calibration gap that is not widening.

None of the three can be waived, and there is no override flag. The first run
will almost certainly print "no" for everything, and that is the expected and
correct result: the interesting claim is the one the data refuses to support,
and a report that says so is the product working.

CLOSING-LINE VALUE is reported next to pnl because pnl is noisy and CLV is not:
CLV asks whether we found the price before the market did, which is the part of
the edge that should persist. Positive pnl with negative CLV is luck.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from . import closing as closing_mod
from . import fills as fills_mod
from . import pricebook as pricebook_mod
from . import sequential
from . import rules as rules_mod
from . import segments as segments_mod
from . import sources, stats
from .segments import MIN_SETTLED_GAMES_FLOOR
from .ledger import (KIND_CANDIDATE, KIND_SHADOW, REPLAY_HAIRCUT, STATUS_SETTLED, Ledger,
                     is_replay, resolved, resolved_scores)

REPORT_PATH = Path("data/paper/report.json")


def _won(row: dict) -> bool:
    """The HOLDER's win: a NO row wins when the contract resolves "no".

    The stored outcome stays the contract's result (the calibration
    record pairs it against the YES probability); whether the bet won
    depends on which side the row bought.
    """
    if (row.get("side") or "yes") == "no":
        return row.get("outcome") == "no"
    return row.get("outcome") == "yes"


# The bucket a row with no game id shares with the other such rows of its
# segment. It is not a game id, and it never counts as a game.
NO_GAME_ID = "\x00no_game_id:"


def game_id_of(row: dict) -> str:
    """The row's game id, or "" when it has none.

    `game_id` is the site's own game identifier for NFL, NBA, CFB and PL, and
    the RACE for F1 (whose contracts are one per driver per race).
    """
    return str(row.get("game_id") or "").strip()


def cluster_key(row: dict) -> str:
    """The key a ledger row's evidence is clustered by: one game, one race.

    A row WITH a game id clusters on it. A row WITHOUT one must NOT fall back
    to its ticker: a ladder's rung tickers are unique per rung -- a 12-rung CFB
    spread game holds 12 distinct tickers -- so a ticker fallback would make
    every rung its own "game". That inflates the game count and narrows the
    interval, which is the exact bug the clustering exists to fix. It is
    fail-open, and it was fail-open here until a reviewer caught it.

    So rows with no game id share ONE bucket per segment instead. They count
    as no games at all, and the report says how many rows they were.
    """
    gid = game_id_of(row)
    if gid:
        return gid
    return NO_GAME_ID + str(row.get("segment") or "")


def summarise(rows: list[dict], *, closing: dict[str, dict], gate_cfg: dict,
              force_no: str | None = None, is_current_model: bool = True) -> dict:
    """Every number the report prints for one (segment, model_fingerprint)."""
    settled = [r for r in rows if r.get("status") == STATUS_SETTLED]
    outcomes = [1 if _won(r) else 0 for r in settled]

    pnls = [float(r.get("pnl_per_contract") or 0.0) for r in settled]
    stakes = [float(r.get("stake") or 0.0) for r in settled]
    staked = sum(stakes)

    realised_edge = None
    if settled:
        realised_edge = round((sum(outcomes) / len(outcomes)
                               - stats.fmean(r["model_p"] for r in settled)) * 100.0, 4)

    # The evidence is GAMES, not bets. A Kalshi ladder is many contracts on one
    # game -- a CFB game carries a moneyline, a spread ladder and a total ladder
    # -- so the live ledger holds 239 CFB candidates from 44 games. Counting every
    # rung as an independent bet lets 300 bets be about twenty-five games of
    # evidence, and resampling bets treats thirteen rungs of one game as
    # thirteen independent observations, which makes the interval far too
    # narrow.
    #
    settled_games = {game_id_of(r) for r in settled} - {""}
    all_games = {game_id_of(r) for r in rows} - {""}
    n_settled_no_game_id = sum(1 for r in settled if not game_id_of(r))

    # The interval is on the mean pnl PER GAME, which is a different quantity
    # from the old per-bet interval and a larger number.
    ci = stats.bootstrap_mean_ci_clustered(
        [(cluster_key(r), float(r.get("pnl_per_contract") or 0.0)) for r in settled]
    )
    trend = stats.calibration_trend(settled, min_n=gate_cfg["min_for_calibration_trend"])
    # CLV is a LEADING indicator, so it is measured over EVERY logged row --
    # candidates and shadows, settled and open -- not only the settled ones.
    # An open row's close is known as soon as the market's last pre-kickoff
    # price is, which is before the game; hiding that until settlement would
    # throw away the one thing CLV is for.
    #
    # It is deliberately NOT one of the gate's conditions. CLV says whether the
    # entry was early; it does not say whether the bet won, and a segment is
    # never called "has an edge" on the strength of it.
    clv_pairs = [(cluster_key(r), v) for r in rows
                 if (v := stats.clv_points(r, closing)) is not None]
    clvs = [v for _, v in clv_pairs]

    fingerprint = rows[0].get("model_fingerprint") if rows else None

    reasons: list[str] = []
    if force_no:
        reasons.append(force_no)
    if not is_current_model:
        reasons.append("superseded by a newer model; a fresh sample is required")
    if len(settled) < gate_cfg["min_settled"]:
        reasons.append(f"only {len(settled)} settled bets, need {gate_cfg['min_settled']}")
    min_settled_games = int(gate_cfg.get("min_settled_games", MIN_SETTLED_GAMES_FLOOR))
    if len(settled_games) < min_settled_games:
        reasons.append(f"only {len(settled_games)} settled games, need {min_settled_games}")
    if n_settled_no_game_id:
        # A row that cannot be attributed to a game is evidence we cannot
        # count, and the interval lumps it into one bucket, so the counts and
        # the interval are not describing the same population. Fail closed.
        reasons.append(f"{n_settled_no_game_id} settled rows have no game id, "
                       "so their games are not counted")
    if gate_cfg["require_ci_excludes_zero"]:
        if ci is None:
            reasons.append("no settled bets to put an interval on")
        elif not stats.is_profitable(ci):
            verdict = ("includes zero" if stats.excludes_zero(ci) is False
                       else "is entirely below zero")
            reasons.append(f"pnl interval [{ci[0]:.4f}, {ci[1]:.4f}] {verdict}")
    if gate_cfg["require_calibration_not_widening"]:
        if not trend["measurable"]:
            reasons.append(f"calibration trend needs {trend['min_n']} settled bets, have {trend['n_settled']}")
        elif trend["widening"]:
            reasons.append(f"calibration gap widening ({trend['gap_early']:.2f} -> {trend['gap_late']:.2f} pts)")

    return {
        "segment": rows[0].get("segment") if rows else None,
        "sport": rows[0].get("sport") if rows else None,
        "model_fingerprint": fingerprint,
        "is_current_model": is_current_model,
        "n_logged": len(rows),
        "n_settled": len(settled),
        "n_open": len(rows) - len(settled),
        "n_void": sum(1 for r in rows if r.get("status") == "void"),
        # The evidence, in both units. A segment's bets are not independent of
        # each other -- the rungs of one game move together -- so the number of
        # GAMES is what says how much there is to know.
        "n_bets": len(rows),
        "n_games": len(all_games),
        "n_settled_bets": len(settled),
        "n_settled_games": len(settled_games),
        # Rows that cannot be attributed to a game. They are counted as no
        # games, and the gate says so.
        "n_rows_no_game_id": sum(1 for r in rows if not game_id_of(r)),
        "n_settled_no_game_id": n_settled_no_game_id,
        "hit_rate": round(sum(outcomes) / len(outcomes), 4) if outcomes else None,
        "mean_model_p": round(stats.fmean(r["model_p"] for r in settled), 4) if settled else None,
        "mean_market_price": round(stats.fmean(r["market_price"] for r in settled), 4) if settled else None,
        "mean_edge_points": round(stats.fmean(r["edge"] for r in settled), 4) if settled else None,
        "realised_edge_points": realised_edge,
        "mean_clv_cents": round(stats.fmean(clvs), 4) if clvs else None,
        "n_clv": len(clvs),
        # The share of rows that beat the close. A segment where most rows beat
        # the close is one where the model got in before the market; a segment
        # where few do is one where the entry was late.
        "share_clv_positive": round(sum(1 for v in clvs if v > 0) / len(clvs), 4) if clvs else None,
        # The raw values, so the per-sport roll-up can combine segments without
        # re-deriving them. Dropped before the report is written: it is an
        # intermediate, not a figure a reader should see.
        "_clv_values": clvs,
        "_clv_pairs": clv_pairs,
        **stats.clv_summary(clv_pairs),
        "calibration_gap_points": (round(trend["gap_late"], 4) if trend["measurable"]
                                   else stats.calibration_gap(
                                       [r["model_p"] for r in settled], outcomes)),
        "calibration_trend": trend,
        "pnl": round(sum(pnls), 4),
        "staked": round(staked, 4),
        "roi": round(sum(pnls) / staked, 4) if staked else None,
        "pnl_ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
        "max_drawdown": round(stats.max_drawdown(pnls), 4),
        "qualifies_for_edge_claim": not reasons,
        "disqualifying": reasons,
    }


def _is_legacy_total(row: dict) -> bool:
    """A total row logged before totals were priced at each rung's own line.

    Those rows carry the snapshot's single book-line over_prob for every rung, so
    their edges are fiction. They stay in the append-only ledger but are not evidence.
    """
    return row.get("market") == "total" and not row.get("model_basis")


def _collapse_reasons(reasons: list[str]) -> list[str]:
    """The same reason said once, however many segment groups it applies to.

    Two reasons that differ only in their numbers are one reason: "only 5
    settled bets, need 300" and "only 3 settled bets, need 300" are the same
    problem in two segments. The first of each shape is kept.
    """
    seen: set[str] = set()
    out: list[str] = []
    for reason in reasons:
        shape = _reason_shape(reason)
        if shape in seen:
            continue
        seen.add(shape)
        out.append(reason)
    return out


def _reason_shape(reason: str) -> str:
    """A reason with its numbers removed, so two of them can be compared."""
    import re
    return re.sub(r"-?\d+(?:\.\d+)?", "N", reason)


def _why_not_yet(reasons: list[str], *, n_settled: int, min_settled: int,
                 n_settled_games: int, min_settled_games: int,
                 has_shadow_only: bool) -> str | None:
    """The reason a sport cannot be judged yet, in plain words, or None.

    The gate's own wording is a list of technical phrases written for the person
    reading the source. The page has to say the same thing to a reader who does
    not know what a "segment group" is, so each count shortfall is stated as a
    number still needed and the other conditions are named.

    "needs 295 more settled bets" is both plain and specific. "only 5 settled
    bets, need 300" is neither as plain nor as useful.

    BOTH floors are named when both are short, and each is named in its own
    unit. A reader who sees "needs 97 more settled games" learns something a
    reader of "only 3 settled games, need 100" does not: that the evidence is
    spread too thinly over games, which is a different problem from having too
    few bets.
    """
    if not reasons:
        return None
    parts: list[str] = []
    shortfall = max(0, min_settled - n_settled)
    if shortfall:
        parts.append(f"needs {shortfall} more settled bets (has {n_settled}, needs {min_settled})")
    game_shortfall = max(0, min_settled_games - n_settled_games)
    if game_shortfall:
        parts.append(f"needs {game_shortfall} more settled games (has {n_settled_games}, "
                     f"needs {min_settled_games}); the bets are spread over too few games "
                     "to be independent evidence")
    if has_shadow_only:
        parts.append("its rows are shadows, which carry no stake and cannot support an edge claim")
    for reason in reasons:
        # The counts and the shadow reason are already said above, in plainer
        # words; saying them twice reads as two separate problems.
        if "settled bets" in reason:
            continue
        if "settled games" in reason:
            continue
        if has_shadow_only and "shadow rows carry no stake" in reason:
            continue
        parts.append(reason)
    return "; ".join(parts) if parts else "; ".join(reasons)


def by_side(rows: list[dict]) -> dict:
    """YES vs NO: rows bought, settled, hit rate and mean net c/contract per side."""
    out = {}
    for side in ("yes", "no"):
        part = [r for r in rows if (r.get("side") or "yes") == side]
        settled = [r for r in part if r.get("status") == STATUS_SETTLED]
        pnls = [100.0 * float(r.get("pnl_per_contract") or 0.0) for r in settled]
        out[side] = {"n": len(part), "n_settled": len(settled),
                     "hit_rate": round(sum(1 for r in settled if _won(r)) / len(settled), 4) if settled else None,
                     "net_cents_per_contract": round(stats.fmean(pnls), 4) if pnls else None}
    return out


def _per_sport(rows: list[dict], table: dict[str, dict], gate_cfg: dict,
               legacy_by_sport: dict[str, int]) -> dict[str, dict]:
    """One roll-up per sport, for the page's per-sport rows.

    The per-segment table groups by (segment, model fingerprint), which is what
    the gate is applied to. A reader wants to know how a SPORT is doing, and the
    page needs a sport filter, so the same evidence is rolled up one level up
    here rather than being re-derived in the browser.

    The roll-up is a summary of the segment groups, not a second gate. Whether a
    sport qualifies is the AND of its segment groups' verdicts, so a sport can
    never qualify that one of its segments does not.
    """
    by_sport: dict[str, list[dict]] = {}
    for row in rows:
        sport = row.get("sport")
        if sport:
            by_sport.setdefault(str(sport), []).append(row)
    # The legacy rows are excluded from the evidence ABOVE, so they are not in
    # `rows` by the time this runs; their count is passed in so the sport can
    # still say that some of its rows were set aside.

    out: dict[str, dict] = {}
    for sport, sport_rows in sorted(by_sport.items()):
        settled = [r for r in sport_rows if r.get("status") == STATUS_SETTLED]
        pnls = [float(r.get("pnl_per_contract") or 0.0) for r in settled]
        stakes = [float(r.get("stake") or 0.0) for r in settled]
        staked = sum(stakes)
        # Clustered, for the same reason the per-segment interval is: the rungs
        # of one game are not independent observations.
        ci = stats.bootstrap_mean_ci_clustered(
            [(cluster_key(r), float(r.get("pnl_per_contract") or 0.0)) for r in settled]
        )
        settled_games = {game_id_of(r) for r in settled} - {""}
        all_games = {game_id_of(r) for r in sport_rows} - {""}
        n_settled_no_game_id = sum(1 for r in settled if not game_id_of(r))
        clvs = []
        clv_pairs = []
        for key, s in table.items():
            if not key.startswith(f"{sport}:"):
                continue
            clvs.extend([v for v in (s.get("_clv_values") or []) if v is not None])
            clv_pairs.extend(s.get("_clv_pairs") or [])
        qualifies = [s for s in table.values() if s.get("sport") == sport]
        # A sport qualifies only if EVERY one of its segment groups qualifies.
        # "Any" would let one good segment carry a sport past the gate that its
        # other segments have not cleared.
        sport_qualifies = bool(qualifies) and all(
            s.get("qualifies_for_edge_claim") for s in qualifies)
        min_settled_games = int(gate_cfg.get("min_settled_games", MIN_SETTLED_GAMES_FLOOR))
        reasons: list[str] = []
        for s in qualifies:
            reasons.extend(s.get("disqualifying") or [])
        # Each segment group has its own reasons, and the same reason often
        # applies to all of them ("only 5 settled bets, need 300"). Saying it
        # once per group reads as several separate problems, so the reasons are
        # grouped by their shape: the ones that are the same apart from the
        # numbers are said once.
        unique_reasons = _collapse_reasons(reasons)
        out[sport] = {
            "sport": sport,
            "by_side": by_side(sport_rows),
            "n_logged": len(sport_rows),
            "n_candidates": sum(1 for r in sport_rows if r.get("kind") != KIND_SHADOW),
            "n_shadow": sum(1 for r in sport_rows if r.get("kind") == KIND_SHADOW),
            "n_settled": len(settled),
            "n_open": len(sport_rows) - len(settled),
            # Both units: a sport's bets are not independent of each other, so
            # the number of GAMES is what says how much there is to know.
            "n_bets": len(sport_rows),
            "n_games": len(all_games),
            "n_settled_bets": len(settled),
            "n_settled_games": len(settled_games),
            "n_rows_no_game_id": sum(1 for r in sport_rows if not game_id_of(r)),
            "n_settled_no_game_id": n_settled_no_game_id,
            "segments": len({r.get("segment") for r in sport_rows if r.get("segment")}),
            "segment_groups": len(qualifies),
            "pnl": round(sum(pnls), 4),
            "staked": round(staked, 4),
            "roi": round(sum(pnls) / staked, 4) if staked else None,
            "pnl_ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
            "mean_clv_cents": round(stats.fmean(clvs), 4) if clvs else None,
            "n_clv": len(clvs),
            **stats.clv_summary(clv_pairs),
            "share_clv_positive": (round(sum(1 for v in clvs if v > 0) / len(clvs), 4)
                                    if clvs else None),
            "excluded_legacy_total_rows": legacy_by_sport.get(sport, 0),
            "qualifies_for_edge_claim": sport_qualifies,
            "has_edge_claim": sport_qualifies,
            "why_not_yet": (_why_not_yet(
                unique_reasons,
                n_settled=len(settled),
                min_settled=gate_cfg["min_settled"],
                n_settled_games=len(settled_games),
                min_settled_games=min_settled_games,
                has_shadow_only=bool(sport_rows) and all(r.get("kind") == KIND_SHADOW
                                                        for r in sport_rows),
            ) if not sport_qualifies else None),
        }
    return out


def _total_clv(table: dict) -> dict:
    pairs = [p for s in table.values() for p in (s.get("_clv_pairs") or [])]
    vals = [v for _, v in pairs]
    return {
        "n_clv": len(vals),
        "mean_clv_cents": round(stats.fmean(vals), 4) if vals else None,
        "share_clv_positive": round(sum(1 for v in vals if v > 0) / len(vals), 4) if vals else None,
        **stats.clv_summary(pairs),
    }



# ---------------------------------------------------------------------------
# Q1 scoring and the sport-level verdict (additive; the segment gate is above).
# ---------------------------------------------------------------------------
SCORING_DOCS = {
    "population": "Settled, non-void rows with model_p and market_price. Score rows (one per game+market, "
                  "no stake, earliest pre-kickoff observation) first; candidate and shadow rows are a "
                  "backfill only for (game_id, market) pairs that have no score row, deduped by "
                  "(game_id, market, ticker), earliest logged_at wins. Backfill rows were selected "
                  "for a >= 4 point model-over-market edge, so they flatter the model: read "
                  "n_from_backfill as an upper bound on model quality until score rows dominate.",
    "clipping": "model_p and market_price are clipped to [0.01, 0.99] before log-loss and Brier.",
    "market_price": "The buyable ask (not the mid).",
    "n_games": "Distinct game_id (race for F1). n_from_score_rows / n_from_backfill count ROWS.",
    "paired_logloss_diff": "Mean over games of (market log-loss - model log-loss), each game averaging its "
                           "rows; positive = model better. 95% percentile bootstrap over games, "
                           "2000 resamples, fixed seed.",
    "p_model_better": "Share of bootstrap draws with the paired difference > 0.",
    "games_to_resolve": "More games needed for the CI half-width to fall below 0.005 log-loss at the "
                        "observed SD (iid approximation); null under 10 games.",
}


def _fp_sport(rows: list[dict]) -> dict[str, str | None]:
    """Each sport's current model fingerprint: the one logged most recently."""
    latest: dict[str, tuple[str, str | None]] = {}
    for r in rows:
        sport = r.get("sport")
        if sport and (sport not in latest or (r.get("logged_at") or "") >= latest[sport][0]):
            latest[sport] = (r.get("logged_at") or "", r.get("model_fingerprint"))
    return {k: v[1] for k, v in latest.items()}


def score_points(scores: list[dict], others: list[dict]) -> list[dict]:
    """The Q1 population: settled score rows, plus candidate/shadow backfill (see SCORING_DOCS)."""
    def ok(r):
        return (r.get("outcome") in ("yes", "no") and game_id_of(r)
                and isinstance(r.get("model_p"), (int, float))
                and isinstance(r.get("market_price"), (int, float)))

    def point(r, source):
        return {"sport": r.get("sport"), "game_id": game_id_of(r), "market": r.get("market"),
                "ticker": r.get("ticker"), "model_p": float(r["model_p"]),
                "market_price": float(r["market_price"]), "y": 1 if r["outcome"] == "yes" else 0,
                "source": source, "model_fingerprint": r.get("model_fingerprint"),
                "logged_at": r.get("logged_at") or ""}

    covered = {(r.get("sport"), game_id_of(r), r.get("market")) for r in scores}
    out = [point(r, "score") for r in scores if ok(r)]
    seen: dict[tuple, dict] = {}
    for r in sorted(others, key=lambda r: r.get("logged_at") or ""):
        if _is_legacy_total(r) or not ok(r):
            continue
        if (r.get("sport"), game_id_of(r), r.get("market")) in covered:
            continue
        seen.setdefault((r.get("sport"), game_id_of(r), r.get("market"), r.get("ticker")), r)
    return out + [point(r, "backfill") for r in seen.values()]


def build_scoring(points: list[dict]) -> dict:
    sports = sorted({p["sport"] for p in points if p["sport"]})
    keyed = [dict(p, game_id=f"{p['sport']}|{p['game_id']}") for p in points]
    return {"docs": SCORING_DOCS,
            "per_sport": {s: stats.score_summary([p for p in keyed if p["sport"] == s]) for s in sports},
            "total": stats.score_summary(keyed)}


def _verdict(pnl_rows: list[dict], points: list[dict], *, min_bets: int, min_events: int) -> dict:
    """One sport-level verdict from settled staked rows (Q3) and the Q1 population."""
    groups: dict = {}
    for r in pnl_rows:
        groups.setdefault(f"{r['sport']}|{game_id_of(r)}", []).append(float(r.get("pnl_per_contract") or 0.0))
    n = len(pnl_rows)
    c = stats.cluster_ci(groups, by_row=True)
    mean = c["mean"] if c else None
    sd = None
    needed = None
    if n >= 2:
        vals = [v for g in groups.values() for v in g]
        sd = (sum((v - mean) ** 2 for v in vals) / (n - 1)) ** 0.5
        if mean > 0:
            needed = max(0, math.ceil((1.96 * sd / mean) ** 2 - 1e-9) - n)
    trend = stats.calibration_trend(sorted(pnl_rows, key=lambda r: r.get("logged_at") or ""),
                                    min_n=min_bets)
    q1 = stats.score_summary(points)
    ll_ci = q1["paired_logloss_diff_ci95"]
    pnl_floors = n >= min_bets and len(groups) >= min_events
    q1_floors = q1["n_games"] >= min_events
    pnl_lo, pnl_hi = (c["ci"] if c else (None, None))
    reasons = []
    if not pnl_floors:
        reasons.append(f"{n} settled bets over {len(groups)} games; need {min_bets} bets and {min_events} games")
    if not q1_floors:
        reasons.append(f"{q1['n_games']} scored games; need {min_events} for the Q1 claim")

    if (pnl_floors and pnl_hi < 0) or (q1_floors and ll_ci[1] < 0):
        status = "against"
        if pnl_floors and pnl_hi < 0:
            reasons.append("P&L interval is entirely below zero")
        if q1_floors and ll_ci[1] < 0:
            reasons.append("paired log-loss interval is entirely on the market-better side")
    elif not pnl_floors:
        status = "not_yet"
    elif (pnl_lo > 0 and q1_floors and ll_ci[0] > 0 and trend["measurable"] and not trend["widening"]):
        status = "proven"
    elif mean > 0 and (not q1_floors or q1["paired_logloss_diff"] > 0):
        status = "leaning"
    else:
        status = "not_yet"
        reasons.append("floors met but the point estimate is not favourable and no interval is entirely against")
    if status in ("leaning", "not_yet") and pnl_floors and c and pnl_lo <= 0:
        reasons.append("P&L interval includes zero")
    if status != "proven" and q1_floors and ll_ci[0] <= 0 <= ll_ci[1]:
        reasons.append("paired log-loss interval includes zero")
    if pnl_floors and trend["measurable"] and trend["widening"]:
        reasons.append("calibration gap widening")
    r4 = lambda x: None if x is None else round(x, 4)
    return {
        "status": status, "reasons": reasons,
        "n_settled_bets": n, "n_events": len(groups),
        "min_settled_bets": min_bets, "min_events": min_events,
        "pnl_per_contract": r4(mean), "pnl_per_contract_ci95": None if not c else [r4(pnl_lo), r4(pnl_hi)],
        "pnl_sd_per_contract": r4(sd),
        "needed_bets_at_observed_effect": needed,
        "calibration_trend": trend,
        "q1_paired_logloss_diff": q1["paired_logloss_diff"],
        "q1_paired_logloss_diff_ci95": ll_ci,
        "q1_n_games": q1["n_games"],
        "q1_p_model_better": q1["p_model_better"],
    }


def build_verdicts(rows: list[dict], points: list[dict], scores: list[dict], sport_cfg: dict) -> dict:
    """Per-sport and pooled verdicts, all-time and current-model-only. Pre-stated config; never tuned."""
    bets = [r for r in rows if r.get("kind") != KIND_SHADOW and r.get("status") == STATUS_SETTLED
            and game_id_of(r) and not _is_legacy_total(r)]
    current = _fp_sport(rows + scores)
    cur = lambda r: r.get("model_fingerprint") == current.get(r.get("sport"))
    events = sport_cfg["min_events"]
    default = events["default"]
    sports = sorted({r["sport"] for r in bets + points if r.get("sport")})

    def both(sport, min_events):
        sel = (lambda r: r.get("sport") == sport) if sport else (lambda r: True)
        out = {}
        for name, extra in (("all_time", lambda r: True), ("current_model_only", cur)):
            out[name] = _verdict([r for r in bets if sel(r) and extra(r)],
                                 [p for p in points if sel(p) and extra(p)],
                                 min_bets=sport_cfg["min_settled_bets"], min_events=min_events)
        return out

    return {"config": sport_cfg,
            "per_sport": {s: both(s, events.get(s, default)) for s in sports},
            "pooled": both(None, default)}


def _ordered_game_means(pairs: list[tuple]) -> list[float]:
    """[(game, time key, value)] -> one mean per game, oldest game first."""
    games: dict[str, list] = {}
    for game, when, value in pairs:
        games.setdefault(game, []).append((when, value))
    ordered = sorted(games.values(), key=lambda g: min(w for w, _ in g))
    return [sum(v for _, v in g) / len(g) for g in ordered]


def _cs_block(cs: dict | None) -> dict | None:
    if cs is None:
        return None
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in cs.items()}


def build_anytime_verdicts(rows: list[dict], scores: list[dict], closing: dict[str, dict]) -> dict:
    """Game-clustered 95% confidence sequences on net c/contract and CLV (cents).

    Same cells as `build_verdicts` (per sport and pooled, all-time and
    current-model-only), same settled staked rows. See `sequential` for the
    boundary. The Holm family is declared as: every cell above, separately for
    each metric (so one family per metric). `p_holm` is the adjusted anytime p.
    """
    bets = [r for r in rows if r.get("kind") != KIND_SHADOW and r.get("status") == STATUS_SETTLED
            and game_id_of(r) and not _is_legacy_total(r)]
    current = _fp_sport(rows + scores)
    cells: dict[str, dict] = {}
    for sport in [None] + sorted({r["sport"] for r in bets if r.get("sport")}):
        for name in ("all_time", "current_model_only"):
            part = [r for r in bets if (sport is None or r.get("sport") == sport)
                    and (name == "all_time" or r.get("model_fingerprint") == current.get(r.get("sport")))]
            when = lambda r: r.get("kickoff") or r.get("logged_at") or ""
            pnl = [(game_id_of(r), when(r), float(r.get("pnl_per_contract") or 0.0)) for r in part]
            clv = [(game_id_of(r), when(r), v) for r in part
                   if (v := stats.clv_points(r, closing)) is not None]
            cells[f"{sport or 'pooled'}|{name}"] = {
                "pnl_per_contract": sequential.confidence_sequence(_ordered_game_means(pnl)),
                "clv_cents": sequential.confidence_sequence(_ordered_game_means(clv))}
    out = {"alpha": sequential.ALPHA, "n_tune_games": sequential.N_TUNE,
           "min_games": sequential.MIN_GAMES,
           "family": "all cells x (all_time, current_model_only), one Holm family per metric",
           "cells": {}}
    for metric in ("pnl_per_contract", "clv_cents"):
        adj = sequential.holm({k: (c[metric] or {}).get("p_anytime") for k, c in cells.items()})
        for k, c in cells.items():
            block = _cs_block(c[metric])
            if block is not None:
                block["p_holm"] = round(adj[k], 4)
            out["cells"].setdefault(k, {})[metric] = block
    return out


#: Leg 1 of the promotion test: settled trades a shadow rule needs.
PROMOTION_MIN_N = 150


def promotion_test(trades: list[dict], incumbent: list[dict], *,
                   min_n: int = PROMOTION_MIN_N) -> dict:
    """The three legs a shadow rule must ALL pass to be reported "eligible".

    `trades` are the rule's settled trades and `incumbent` the live model's
    settled candidate rows, each with `game_id` and net `pnl_per_contract`.

      1. n >= min_n settled trades;
      2. low95 of net cents/contract > 0, resampling GAMES (`stats.cluster_ci`,
         by_row: the rungs of one game are one draw);
      3. paired low95 > 0: per rule game, the rule's mean net c/contract minus
         the incumbent's on that game (0 when the incumbent did not bet it),
         games resampled.

    Eligible is the strongest word here; promotion to live needs Kevin.
    """
    by_game: dict[str, list[float]] = {}
    for t in trades:
        by_game.setdefault(str(t["game_id"]), []).append(100.0 * float(t["pnl_per_contract"]))
    inc: dict[str, list[float]] = {}
    for r in incumbent:
        inc.setdefault(str(r["game_id"]), []).append(100.0 * float(r["pnl_per_contract"]))
    paired = {g: [stats.fmean(v) - (stats.fmean(inc[g]) if g in inc else 0.0)]
              for g, v in by_game.items()}
    net = stats.cluster_ci(by_game, by_row=True)
    pair = stats.cluster_ci(paired, by_row=False)
    r4 = lambda x: round(x, 4)
    legs = {"n": len(trades) >= min_n,
            "net_low95": bool(net and net["ci"][0] > 0),
            "paired_low95": bool(pair and pair["ci"][0] > 0)}
    return {
        "n": len(trades), "n_games": len(by_game), "min_n": min_n,
        "net_cents_per_contract": r4(net["mean"]) if net else None,
        "net_ci95": [r4(net["ci"][0]), r4(net["ci"][1])] if net else None,
        "paired_cents_per_contract": r4(pair["mean"]) if pair else None,
        "paired_ci95": [r4(pair["ci"][0]), r4(pair["ci"][1])] if pair else None,
        "legs": legs,
        "eligible": all(legs.values()),
    }


def apply_exclusions(rows: list[dict], scores: list[dict], starts: dict | None):
    """Drop rows no figure may use. Returns (rows, scores, counts[reason][sport]).

    The ledger is append-only, so old rows are never rewritten; the report
    re-derives each row's true start (`sources.row_start`) and excludes:
      in_play          price observed at or after the true start;
      unresolved_start an old row whose game is not in any site schedule, so
                       its price cannot be shown to be pre-game;
      same_p           NFL total rows of one game and log run (same
                       `logged_at`) where different lines carry the SAME
                       model_p: one probability was stamped on several lines.
    `starts=None` (no schedules available) keeps only the same_p rule and
    trusts each row's own kickoff.
    """
    counts: dict[str, dict[str, int]] = {"in_play": {}, "unresolved_start": {}, "same_p": {}}

    def bump(reason, row):
        sport = str(row.get("sport"))
        counts[reason][sport] = counts[reason].get(sport, 0) + 1

    def pre_game(row):
        if starts is None:
            return True
        start = sources.row_start(row, starts)
        if start is None:
            bump("unresolved_start", row)
            return False
        seen = sources.parse_ts(row.get("price_observed_at"))
        if seen is None or seen >= start:
            bump("in_play", row)
            return False
        return True

    rows = [r for r in rows if pre_game(r)]
    scores = [r for r in scores if pre_game(r)]

    groups: dict[tuple, set] = {}
    for r in rows + scores:
        if r.get("sport") == "nfl" and r.get("market") == "total" and r.get("model_p") is not None:
            groups.setdefault((r.get("game_id"), r.get("logged_at"), r.get("model_p")), set()).add(r.get("line"))
    same = {k for k, lines in groups.items() if len(lines) > 1}

    def keep(row):
        key = (row.get("game_id"), row.get("logged_at"), row.get("model_p"))
        if row.get("sport") == "nfl" and row.get("market") == "total" and key in same:
            bump("same_p", row)
            return False
        return True

    return [r for r in rows if keep(r)], [r for r in scores if keep(r)], counts


#: A paper fill is skipped when the bought side's ask has moved MORE than this
#: against us between the frozen decision price and the fill observation.
SLIPPAGE_CAP = 0.03

#: Only a quote this soon after the decision says anything about slippage. A
#: later one measures where the market went (information, i.e. CLV), and
#: setting those rows aside would drop exactly the bets the market moved
#: against, flattering P&L. Collectors run hours apart, so most rows are
#: "unobserved" until quotes are captured near the decision.
FILL_WINDOW_SECONDS = 15 * 60


def fill_observations(observed: list[dict]) -> dict[str, list[tuple]]:
    """{ticker: [(seen_at, yes ask, no ask), ...]} of pre-start quotes, oldest first.

    `observed` is `stats.annotate_observed` output with `_kickoff` set to the
    true start, the same rows the closing line is built from.
    """
    out: dict[str, list[tuple]] = {}
    for o in observed:
        seen, start = o.get("_seen_at"), o.get("_kickoff")
        if not isinstance(o.get("ticker"), str) or seen is None or start is None or seen >= start:
            continue
        out.setdefault(o["ticker"], []).append((seen, o.get("_price"), o.get("_no_price")))
    for quotes in out.values():
        quotes.sort(key=lambda q: q[0])
    return out


def fill_ask(row: dict, fill_obs: dict[str, list[tuple]] | None) -> float | None:
    """The bought side's ask at the first quote of the ticker AFTER the decision.

    The paper fill is modelled one observation late: the decision is the frozen
    logged price, and the next pre-start snapshot is the earliest a real order
    could be checked against the book again. None when there is no such quote.
    """
    decided = sources.parse_ts(row.get("price_observed_at"))
    if decided is None:
        return None
    column = 2 if (row.get("side") or "yes") == "no" else 1
    for quote in (fill_obs or {}).get(row.get("ticker"), []):
        if quote[0] > decided and quote[column] is not None:
            if (quote[0] - decided).total_seconds() > FILL_WINDOW_SECONDS:
                return None
            return quote[column]
    return None


def set_aside_fills(rows: list[dict], fill_obs: dict[str, list[tuple]] | None = None
                    ) -> tuple[list[dict], dict]:
    """Keep rows the book could fill; set the rest aside, with their own figures.

    `fill_short` is True when fewer contracts rested at our ask than we wanted;
    `slippage_cap` is a row whose ask at the fill observation was more than
    SLIPPAGE_CAP worse than the frozen decision price. Neither is P&L evidence
    (the price was not there for us), so no figure uses them; the `fills` block
    reports them separately, graded at the frozen decision price like every
    row. A row with no recorded size, or no later quote, is unknown and kept.
    """
    def slipped(r):
        ask = fill_ask(r, fill_obs)
        return ask is not None and round(ask - float(r["market_price"]), 4) > SLIPPAGE_CAP

    reasons = {"fill_short": lambda r: r.get("fill_short") is True, "slippage_cap": slipped}
    kept, aside = [], {name: [] for name in reasons}
    for row in rows:
        why = next((name for name, test in reasons.items() if test(row)), None)
        (aside[why] if why else kept).append(row)
    known = [r for r in rows if isinstance(r.get("fill_short"), bool)]
    short = sum(1 for r in known if r["fill_short"])

    def block(part):
        settled = [float(r.get("pnl_per_contract") or 0.0) for r in part
                   if r.get("status") == STATUS_SETTLED]
        return {"n": len(part), "n_settled": len(settled), "pnl": round(sum(settled), 4),
                "pnl_per_contract": round(stats.fmean(settled), 4) if settled else None}

    return kept, {
        "n_rows": len(rows),
        "n_depth_known": len(known),
        "n_fill_short": short,
        "fill_rate": round((len(known) - short) / len(known), 4) if known else None,
        "slippage_cap": SLIPPAGE_CAP,
        "n_fill_unobserved": sum(1 for r in rows if fill_ask(r, fill_obs) is None),
        "set_aside": {name: block(part) for name, part in aside.items()},
    }


def replay_vs_forward(replay: list[dict], forward: list[dict]) -> dict:
    """Per sport:market, replay net c/contract after the 1c haircut beside forward.

    Replay is never evidence on its own: this block only states whether the
    two point the same way. Intervals resample games (`stats.cluster_ci`).
    """
    def cell(part, haircut):
        groups: dict[str, list[float]] = {}
        for r in part:
            if r.get("status") == STATUS_SETTLED and isinstance(r.get("pnl_per_contract"), (int, float)):
                groups.setdefault(game_id_of(r) or str(r.get("ticker")), []).append(
                    100.0 * (float(r["pnl_per_contract"]) - haircut))
        c = stats.cluster_ci(groups, by_row=True)
        return (sum(len(v) for v in groups.values()), None if c is None else round(c["mean"], 4),
                None if c is None else [round(c["ci"][0], 4), round(c["ci"][1], 4)])

    out = {}
    for key in sorted({f"{r.get('sport')}:{r.get('market')}" for r in replay}):
        pick = lambda rows: [r for r in rows if f"{r.get('sport')}:{r.get('market')}" == key]
        n_r, m_r, ci_r = cell(pick(replay), REPLAY_HAIRCUT)
        n_f, m_f, ci_f = cell([r for r in pick(forward) if r.get("kind") != KIND_SHADOW], 0.0)
        out[key] = {"replay_n": n_r, "replay_net_cents_per_contract": m_r, "replay_ci95": ci_r,
                    "replay_haircut_cents": REPLAY_HAIRCUT * 100.0,
                    "forward_n": n_f, "forward_net_cents_per_contract": m_f, "forward_ci95": ci_f,
                    "agree_in_direction": None if m_r is None or m_f is None else (m_r > 0) == (m_f > 0)}
    return out


# --------------------------------------------------------------- whale fade
WHALE_KILL_GAMES = 200
WHALE_MILESTONE_BETS = 100
WHALE_ARMS = ("fade_agrees", "fade_conflicts", "none")


def whale_tag(row: dict, triggers: dict[str, dict]) -> tuple[str, bool]:
    """(tag, post_entry) for one ledger row, computed at report time. NFL bets only.

    The ledger row is never touched. A trigger can tag a bet only if its
    trigger_ts is STRICTLY before the bet's entry; otherwise the pair is
    post_entry and the bet is untagged. A row with no readable entry time, or a
    trigger with no readable time, is untagged: no look-ahead can be ruled out,
    so none is allowed.
    """
    from .whale import parse_ts
    trig = triggers.get(row.get("ticker"))
    if row.get("sport") != "nfl" or row.get("kind") == KIND_SHADOW or not trig:
        return "none", False
    entry = parse_ts(row.get("price_observed_at")) or parse_ts(row.get("logged_at"))
    t_ts = parse_ts(trig.get("trigger_ts"))
    if entry is None or t_ts is None:
        return "none", False
    if t_ts >= entry:
        return "none", True
    return ("fade_agrees" if (row.get("side") or "yes") == "no" else "fade_conflicts"), False


def _bet_return(r: dict) -> float | None:
    """Net return per $ risked on one settled bet (per-contract pnl over price + fee)."""
    cost = float(r.get("market_price") or 0.0) + float(r.get("fee") or 0.0)
    return float(r.get("pnl_per_contract") or 0.0) / cost if cost > 0 else None


def _game_means(pairs) -> dict:
    by: dict[str, list[float]] = {}
    for g, v in pairs:
        if g and v is not None:
            by.setdefault(g, []).append(v)
    return {g: sum(v) / len(v) for g, v in by.items()}


def _cs_view(cs: dict | None) -> dict | None:
    return None if cs is None else {k: (round(v, 4) if isinstance(v, float) else v)
                                    for k, v in cs.items()}


def whale_fade(rows: list[dict], triggers: dict[str, dict], *, closing: dict[str, dict]) -> dict:
    """The "whale_fade" report section: tag arms, standalone fade, and the amended gate.

    Arms are built ONLY from pairs `whale_tag` says were pre-entry, so a
    post_entry trigger cannot reach an arm: the filter is the construction.
    """
    arms: dict[str, list[dict]] = {a: [] for a in WHALE_ARMS}
    n_post_entry = 0
    for r in rows:
        if r.get("sport") != "nfl" or r.get("kind") == KIND_SHADOW:
            continue
        tag, post = whale_tag(r, triggers)
        if post:
            n_post_entry += 1
            continue
        arms[tag].append(r)

    arm_out = {}
    for name, members in arms.items():
        settled = [r for r in members if r.get("status") == STATUS_SETTLED
                   and r.get("outcome") in ("yes", "no")]
        stake = sum(float(r.get("stake") or 0.0) for r in settled)
        clvs = [v for r in members if (v := stats.clv_points(r, closing)) is not None]
        arm_out[name] = {
            "n_bets": len(members), "n_settled": len(settled),
            "n_settled_games": len({game_id_of(r) for r in settled} - {""}),
            "net_roi": round(sum(float(r.get("pnl_per_contract") or 0.0) for r in settled) / stake, 4)
            if stake else None,
            "mean_clv_cents": round(stats.fmean(clvs), 4) if clvs else None, "n_clv": len(clvs),
        }

    # (a) the standalone fade, one value per game (the three markets of a game share
    # the part of the event ticker after the series).
    scored = [t for t in triggers.values() if t.get("score_status") == "settled"]
    per_game: dict[str, list[dict]] = {}
    for t in scored:
        per_game.setdefault(str(t.get("event_ticker") or "").split("-", 1)[-1], []).append(t)
    fade_game_roi = [sum(t["pnl_usd"] for t in g) / sum(t["position_usd"] for t in g)
                     for g in per_game.values() if sum(t["position_usd"] for t in g) > 0]
    pnl = sum(t["pnl_usd"] for t in scored)
    pos = sum(t["position_usd"] for t in scored)
    cs_a = stats.mean_cs(fade_game_roi)

    # (b) agrees minus conflicts, paired within a game.
    def arm_games(name):
        return _game_means((game_id_of(r), _bet_return(r)) for r in arms[name]
                           if r.get("status") == STATUS_SETTLED and r.get("outcome") in ("yes", "no"))
    ag, co = arm_games("fade_agrees"), arm_games("fade_conflicts")
    diffs = [ag[g] - co[g] for g in sorted(set(ag) & set(co))]
    cs_b = stats.mean_cs(diffs)

    agrees_clv = arm_out["fade_agrees"]["mean_clv_cents"]
    n_games = len(fade_game_roi)
    passed = bool(cs_a and cs_b and cs_a["lo"] > 0 and cs_b["lo"] > 0
                  and agrees_clv is not None and agrees_clv > 0)
    killed = (not passed) and bool((cs_a and cs_a["hi"] < 0) or n_games >= WHALE_KILL_GAMES)
    status = "pass" if passed else "kill" if killed else "collecting"
    n_tagged = arm_out["fade_agrees"]["n_settled"] + arm_out["fade_conflicts"]["n_settled"]

    return {
        "scope": "NFL; one anonymous >=$1k YES print at <=30c; paper only",
        "arms": arm_out,
        "n_post_entry_excluded": n_post_entry,
        "n_triggers": len(triggers),
        "standalone_fade": {
            "n_scored": len(scored), "n_games": n_games,
            "pnl_usd": round(pnl, 2), "position_usd": round(pos, 2),
            "roi": round(pnl / pos, 4) if pos else None,
        },
        "gate": {
            "status": status,
            "rule": "pass: CS lower bound > 0 on (a) fade ROI and (b) agrees-minus-conflicts, "
                    "and agrees mean CLV > 0. kill: (a) upper bound < 0, or "
                    f"{WHALE_KILL_GAMES} games without a pass. Never auto-promoted.",
            "a_fade_roi_cs95": _cs_view(cs_a),
            "b_agrees_minus_conflicts_cs95": _cs_view(cs_b),
            "agrees_mean_clv_cents": agrees_clv,
            "n_games_a": n_games, "n_games_b": len(diffs),
            "kill_at_games": WHALE_KILL_GAMES,
        },
        "posterior_fade_roi": {"prior": "normal(0, 0.05)",
                               **{k: (round(v, 4) if isinstance(v, float) else v)
                                  for k, v in (stats.skeptical_posterior(fade_game_roi) or {}).items()
                                  if k != "post_ci95"},
                               "post_ci95": [round(x, 4) for x in
                                             (stats.skeptical_posterior(fade_game_roi) or {}).get("post_ci95", [])]},
        "milestone_100_tagged_bets": {
            "reached": n_tagged >= WHALE_MILESTONE_BETS, "n": n_tagged,
            "line": (f"100 tagged bets reached ({n_tagged})" if n_tagged >= WHALE_MILESTONE_BETS
                     else f"100 tagged bets not reached ({n_tagged}/100); status line only, not a decision"),
        },
    }


def build(rows: list[dict], *, closing: dict[str, dict], gate_cfg: dict,
          score_rows: list[dict] | None = None, sport_gate_cfg: dict | None = None,
          starts: dict | None = None, closing_in_play: int = 0,
          fill_obs: dict[str, list[tuple]] | None = None,
          rule_specs: list[dict] | None = None, rule_kills: list[dict] | None = None,
          now=None, replay_rows: list[dict] | None = None,
          line_quotes: dict[str, list[tuple]] | None = None,
          max_delay_minutes: float = fills_mod.MAX_DELAY_MINUTES,
          adverse_fill_haircut: float = fills_mod.ADVERSE_FILL_HAIRCUT,
          whale_triggers: dict[str, dict] | None = None, timed_inputs=None) -> dict:
    # Precedence: in-play, unresolved start, same-p, then legacy total; each row is counted once.
    # Replayed rows never rank a segment or promote a rule; they are only ever
    # shown beside forward results (`replay`), after the haircut.
    n_replay = sum(1 for r in rows if is_replay(r))
    replay = list(replay_rows or []) + [r for r in rows if is_replay(r)]
    rows = [r for r in rows if not is_replay(r)]
    score_rows = [r for r in (score_rows or []) if not is_replay(r)]
    rows, kept_scores, excluded = apply_exclusions(rows, list(score_rows or []), starts)
    rows, fills = set_aside_fills(rows, fill_obs)
    n_legacy = sum(1 for r in rows if _is_legacy_total(r))
    # How many of the set-aside rows each sport had, so a sport can say so.
    legacy_by_sport: dict[str, int] = {}
    for r in rows:
        if _is_legacy_total(r) and r.get("sport"):
            legacy_by_sport[str(r["sport"])] = legacy_by_sport.get(str(r["sport"]), 0) + 1
    rows = [r for r in rows if not _is_legacy_total(r)]
    # Group by (segment, model_fingerprint) so an updated model starts a fresh
    # sample. The gate applies to each group independently.
    by_group: dict[tuple, list[dict]] = {}
    for row in rows:
        key = (row.get("segment"), row.get("model_fingerprint"))
        by_group.setdefault(key, []).append(row)

    # Which fingerprint is "current" for each segment: the one whose most recent
    # logged_at is the latest. A model that has been superseded cannot qualify,
    # even if its own 300 bets looked good.
    current_fp: dict[str, str | None] = {}
    for (segment, fp), bucket in by_group.items():
        if segment is None:
            continue
        latest = max((r.get("logged_at") or "") for r in bucket)
        held = current_fp.get(segment)
        held_latest = None
        if held is not None:
            held_latest = max((r.get("logged_at") or "") for r in by_group.get((segment, held), []))
        if held is None or latest > held_latest:
            current_fp[segment] = fp

    table: dict[str, dict] = {}
    for (segment, fp), bucket in sorted(by_group.items()):
        if segment is None:
            continue
        is_current = (fp == current_fp.get(segment))
        key = f"{segment} :: {fp if fp is not None else 'unknown'}"
        table[key] = summarise(bucket, closing=closing, gate_cfg=gate_cfg,
                               force_no=None if any(r.get("kind") != KIND_SHADOW for r in bucket)
                               else "shadow rows carry no stake and cannot support an edge claim",
                               is_current_model=is_current)

    # Per-segment roll-up: current-model n and all-time n, for the summary line.
    per_segment: dict[str, dict] = {}
    for (segment, fp), bucket in by_group.items():
        if segment is None:
            continue
        agg = per_segment.setdefault(segment, {"all_time_n": 0, "current_model_n": 0,
                                              "fingerprints": set()})
        agg["all_time_n"] += len(bucket)
        agg["fingerprints"].add(fp)
        if fp == current_fp.get(segment):
            agg["current_model_n"] += len(bucket)
    for agg in per_segment.values():
        agg["fingerprints"] = sorted(agg["fingerprints"], key=lambda x: (x is None, str(x)))

    per_sport = _per_sport(rows, table, gate_cfg, legacy_by_sport)

    scores = kept_scores
    points = score_points(scores, rows)
    sport_cfg = sport_gate_cfg or segments_mod.sport_gate({})

    for sport, entry in per_sport.items():
        if isinstance(entry, dict):
            for reason, field in (("in_play", "excluded_in_play_rows"),
                                  ("unresolved_start", "excluded_unresolved_start_rows"),
                                  ("same_p", "excluded_same_p_rows")):
                entry[field] = excluded[reason].get(sport, 0)

    # Preregistered shadow rules: read-only over the ledger, never the gate.
    from datetime import datetime, timezone
    shadow_rules, new_kills = rules_mod.evaluate(
        rule_specs or [], rule_kills or [], scores,
        [r for r in rows if r.get("kind") != KIND_SHADOW and r.get("status") == STATUS_SETTLED],
        now=now or datetime.now(timezone.utc), promotion_test=promotion_test, timed=timed_inputs)

    return {
        "board": board(shadow_rules),
        "shadow_rules": shadow_rules,
        "whale_fade": whale_fade(rows, whale_triggers or {}, closing=closing),
        # Written to rules/kills.jsonl by main(), then dropped from the file.
        "_new_rule_kills": new_kills,
        "replay": replay_vs_forward(replay, rows),
        "scoring": build_scoring(points),
        "verdicts": build_verdicts(rows, points, scores, sport_cfg),
        "schema_version": 1,
        "gate": gate_cfg,
        "totals": {
            "n_logged": len(rows),
            "n_settled": sum(1 for r in rows if r.get("status") == STATUS_SETTLED),
            "n_candidates": sum(1 for r in rows if r.get("kind") != KIND_SHADOW),
            "n_shadow": sum(1 for r in rows if r.get("kind") == KIND_SHADOW),
            "segments": len({r.get("segment") for r in rows if r.get("segment")}),
            "segment_groups": len(table),
            "segments_qualifying": sum(1 for v in table.values() if v["qualifies_for_edge_claim"]),
            "excluded_legacy_total_rows": n_legacy,
            "excluded_replay_rows": n_replay,
            "by_side": by_side(rows),
            "excluded_in_play_rows": sum(excluded["in_play"].values()),
            "excluded_unresolved_start_rows": sum(excluded["unresolved_start"].values()),
            "excluded_same_p_rows": sum(excluded["same_p"].values()),
            "excluded_in_play_closing_observations": closing_in_play,
            "excluded_by_sport": excluded,
            **_total_clv(table),
        },
        "per_segment": per_segment,
        "per_sport": per_sport,
        "segments": table,
        "fills": fills,
        # Added beside, never replacing, the fields above (issue #208).
        "realistic_fills": fills_mod.build_realistic_fills(
            rows, line_quotes, max_delay_minutes=max_delay_minutes,
            haircut_cents=adverse_fill_haircut),
        "anytime_verdicts": build_anytime_verdicts(rows, scores, closing),
    }


def render(report: dict) -> str:
    """The printed table. Fixed width, no dependency on a table library."""
    header = (f"{'segment :: fingerprint':<40} {'n':>5} {'games':>6} {'settled':>7} {'hit':>6} {'model_p':>8} {'price':>6} "
              f"{'edge':>7} {'real.':>7} {'clv':>7} {'clv+':>6} {'pnl':>9} {'roi':>7} {'dd':>7} {'edge?':>6}")
    lines = [
        "paper-trading segment report — PAPER ONLY, no orders, no credentials",
        f"gate: >= {report['gate']['min_settled']} settled bets AND >= "
        f"{report['gate']['min_settled_games']} settled games AND bootstrap CI on pnl "
        f"entirely above zero AND calibration gap not widening",
        "the pnl interval is a CLUSTER bootstrap: it resamples games, not bets, because "
        "the rungs of one game are not independent (its interval is per game)",
        "clv is a leading indicator, not a gate condition: clv+ is the share of "
        "logged rows that beat the market's last pre-kickoff price",
        "",
        header,
        "-" * len(header),
    ]

    def num(value, fmt="{:.4f}", width=None):
        return "—" if value is None else fmt.format(value)

    for name, s in sorted(report["segments"].items()):
        lines.append(
            f"{name:<40} {s['n_logged']:>5} {s['n_games']:>6} {s['n_settled']:>7} {num(s['hit_rate'], '{:.3f}'):>6} "
            f"{num(s['mean_model_p']):>8} {num(s['mean_market_price']):>6} "
            f"{num(s['mean_edge_points'], '{:.2f}'):>7} {num(s['realised_edge_points'], '{:.2f}'):>7} "
            f"{num(s['mean_clv_cents'], '{:+.2f}'):>7} {num(s.get('share_clv_positive'), '{:.2f}'):>6} "
            f"{s['pnl']:>9.2f} {num(s['roi'], '{:+.3f}'):>7} "
            f"{s['max_drawdown']:>7.3f} {('yes' if s['qualifies_for_edge_claim'] else 'no'):>6}"
        )
    if not report["segments"]:
        lines.append("(no segments: the ledger is empty)")
    for key, cell in sorted((report.get("replay") or {}).items()):
        lines.append(f"replay {key}: {cell['replay_net_cents_per_contract']} c/contract after a 1c haircut "
                     f"(n {cell['replay_n']}) vs forward {cell['forward_net_cents_per_contract']} "
                     f"(n {cell['forward_n']}); same direction: {cell['agree_in_direction']}")
    for rid, card in sorted((report.get("shadow_rules") or {}).items()):
        promo = card["promotion"]
        lines.append(f"shadow rule {rid}: {card['status']}, {card['n_trades']} trades "
                     f"({card['n_settled']} settled, {card['n_games']} games) since {card['prereg_at']}; "
                     f"net {promo['net_cents_per_contract']} c/contract {promo['net_ci95']}, "
                     f"paired {promo['paired_cents_per_contract']} {promo['paired_ci95']}"
                     + (f"; Holm p {card['family']['holm_p']} across {card['family']['size']}"
                        if card.get("family") else ""))
    wf = report.get("whale_fade")
    if wf:
        g = wf["gate"]
        lines.append(f"whale fade (NFL, paper only): gate {g['status']}; {wf['standalone_fade']['n_games']} games, "
                     f"fade ROI {wf['standalone_fade']['roi']}; {wf['milestone_100_tagged_bets']['line']}")
    totals = report["totals"]
    lines += [
        "",
        f"{totals['n_logged']} rows logged ({totals['n_candidates']} candidates, "
        f"{totals['n_shadow']} shadow), {totals['n_settled']} settled, "
        f"{totals['segments_qualifying']}/{totals['segment_groups']} segment-groups qualify for an edge claim.",
    ]
    fills = report.get("fills") or {}
    if fills.get("n_rows"):
        rate = fills.get("fill_rate")
        lines.append(f"fill: {fills['n_depth_known']} of {fills['n_rows']} rows have a recorded ask size; "
                     f"fill rate {'—' if rate is None else f'{rate:.1%}'}; set aside from P&L: " +
                     ", ".join(f"{k} {v['n']} (pnl {v['pnl']:+.2f})" for k, v in fills["set_aside"].items()))
    if totals.get("excluded_legacy_total_rows"):
        lines.append(f"{totals['excluded_legacy_total_rows']} earlier total rows excluded (priced at the wrong line).")
    # Current-model vs all-time n per segment.
    per_segment = report.get("per_segment") or {}
    if per_segment:
        lines.append("")
        lines.append("per segment: current-model n / all-time n")
        for seg, agg in sorted(per_segment.items()):
            lines.append(f"  {seg}: {agg['current_model_n']} / {agg['all_time_n']}  "
                         f"({len(agg['fingerprints'])} model fingerprint(s))")
    for name, s in sorted(report["segments"].items()):
        if s["disqualifying"]:
            lines.append(f"  {name}: " + "; ".join(s["disqualifying"]))
    return "\n".join(lines)


def site_starts(root) -> dict | None:
    """{(sport, game_id): true start} from each site's public snapshot, or None without a root.

    PL also contributes ("pl-teams", home, away, date) entries from its
    tracking picks: played fixtures leave the snapshot, and their old
    ledger rows resolve through the fixture key instead (see
    `sources.row_start`).
    """
    if not root:
        return None
    out: dict = {}
    for sport in ("nfl", "nba", "cfb", "pl", "cbb"):
        snap = sources.read_snapshot(Path(root) / sources.SITE_FOR_SPORT[sport] / "data" / "public_snapshot.json")
        for game_id, start in sources.game_starts(snap, sport).items():
            out[(sport, game_id)] = start
    pl_picks = Path(root) / sources.SITE_FOR_SPORT["pl"] / "data" / "tracking_picks.jsonl"
    for key, start in sources.pl_tracking_starts(pl_picks).items():
        out[("pl-teams",) + key] = start
    return out


GOAL = "Find a rule that earns after fees on games it was never tuned on."
SEARCH_DIR = Path("data/paper/search")
_BOARD_ORDER = {"eligible": 0, "collecting": 1, "killed": 2}


def board(shadow_rules: dict, *, search_dir: Path = SEARCH_DIR) -> dict:
    """The page's first answer: one row per preregistered strategy, nearest to real money first.

    `p_edge` is the share of game-resampled draws above zero (1 - the rule's one-sided p).
    The status comes from rules.evaluate unchanged, so "eligible" still means all three
    promotion legs pass, and going live still needs Kevin.
    """
    rows = []
    for rid, r in shadow_rules.items():
        promo = r.get("promotion") or {}
        p = r.get("one_sided_p")
        status = r.get("status") if r.get("status") in _BOARD_ORDER else "collecting"
        rows.append({"id": rid, "title": (r.get("description") or rid).split(". ")[0], "status": status,
                     "settled": r.get("n_settled") or 0, "target": promo.get("min_n") or 150,
                     "net_c": promo.get("net_cents_per_contract"), "ci_c": promo.get("net_ci95"),
                     "p_edge": None if p is None else round(1.0 - p, 4),
                     "days_live": r.get("days_since_prereg")})
    rows.sort(key=lambda x: (_BOARD_ORDER[x["status"]], -(x["p_edge"] if x["p_edge"] is not None else -1),
                             -x["settled"], x["id"]))
    counts = {k: sum(1 for x in rows if x["status"] == k) for k in _BOARD_ORDER}
    search = {"n_rules_tried": None, "n_candidates": None, "n_survivors": None, "path": str(search_dir)}
    tune, hold = Path(search_dir) / "tune.jsonl", Path(search_dir) / "holdout.json"
    if tune.exists():
        search["n_rules_tried"] = sum(1 for line in tune.read_text(encoding="utf-8").splitlines() if line.strip())
    if hold.exists():
        h = json.loads(hold.read_text(encoding="utf-8"))
        search["n_candidates"] = h.get("family_size")
        search["n_survivors"] = sum(1 for v in (h.get("verdicts") or {}).values() if v.get("survives"))
    return {"goal": GOAL, "rows": rows, "counts": counts, "search": search}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", default="data/paper/ledger.jsonl")
    parser.add_argument("--segments", default="data/paper/segments.json")
    parser.add_argument("--sites-root", default=None,
                        help="directory holding the sibling site checkouts")
    parser.add_argument("--lines", nargs="*", default=None,
                        help="Kalshi line .jsonl.gz files to read closing prices from")
    parser.add_argument("--closing", default=closing_mod.DEFAULT_PATH,
                        help="near-kickoff observations from scripts/paper_close.py")
    parser.add_argument("--rules", default=str(rules_mod.RULES_DIR),
                        help="preregistered shadow rule specs and their kills.jsonl")
    parser.add_argument("--backtest", default="data/paper/backtest.jsonl",
                        help="replayed rows (paper/backtest.py); shown beside forward only")
    parser.add_argument("--max-delay-minutes", type=float, default=fills_mod.MAX_DELAY_MINUTES,
                        help="delayed-fill window after the decision (realistic_fills)")
    parser.add_argument("--adverse-fill-haircut", type=float, default=fills_mod.ADVERSE_FILL_HAIRCUT,
                        help="cents per contract charged to delayed fills; 0 = none (see fills.py)")
    parser.add_argument("--whale", default="data/paper/whale_triggers.jsonl",
                        help="trigger/fade records from scripts/paper_whale.py")
    parser.add_argument("--quotes-dir", default=str(pricebook_mod.QUOTES_DIR),
                        help="the hub's 15-minute pre-start quotes (closing.py), for timed rules")
    parser.add_argument("--out", default=str(REPORT_PATH))
    args = parser.parse_args(argv)

    config = segments_mod.load(args.segments)
    specs, kills = rules_mod.load(args.rules)
    ledger = Ledger(args.ledger)
    rows = resolved(ledger)

    files = [Path(p) for p in args.lines] if args.lines else []
    if not files:
        from .sources import discover_sites_root, SITE_FOR_SPORT
        root = args.sites_root or discover_sites_root()
        if root:
            for sport in sorted(SITE_FOR_SPORT):  # sports, not site names: lines_files keys on sport
                files.extend(sources.lines_files(root, sport))
    obs = closing_mod.read_observations(Path(args.closing))
    starts = site_starts(args.sites_root or sources.discover_sites_root())
    # Closing lines use the TRUE start, for the site snapshots too: their own
    # `occurrence` is Kalshi's expected end, which let in-game prices through.
    by_ticker = closing_mod.ticker_starts(rows, starts)
    observed = stats.annotate_observed(sources.read_line_files(files))
    for o in observed:
        o["_kickoff"] = by_ticker.get(o.get("ticker"))
    from_closing = closing_mod.observation_rows(obs, rows, starts)
    closing_in_play = sum(1 for o in from_closing if o["_kickoff"] is not None
                          and o["_seen_at"] is not None and o["_seen_at"] >= o["_kickoff"])
    closing = stats.closing_prices(observed + from_closing)
    fill_obs = fill_observations(observed + from_closing)

    timed_inputs = None
    if any(spec.get("kind") == "timed" for spec in specs):
        from itertools import chain
        from . import timed as timed_mod
        quote_files = sorted(Path(args.quotes_dir).glob("*.jsonl"))
        timed_inputs = timed_mod.inputs(ledger.records(), chain(observed, pricebook_mod.stream(quote_files)))

    from . import whale as whale_mod
    report = build(rows, closing=closing, gate_cfg=segments_mod.gate(config),
                   score_rows=resolved_scores(ledger), sport_gate_cfg=segments_mod.sport_gate(config),
                   starts=starts, closing_in_play=closing_in_play, fill_obs=fill_obs,
                   rule_specs=specs, rule_kills=kills,
                   replay_rows=Ledger(args.backtest).candidates(),
                   line_quotes=fills_mod.index_quotes(observed + from_closing),
                   max_delay_minutes=args.max_delay_minutes,
                   adverse_fill_haircut=args.adverse_fill_haircut,
                   whale_triggers=whale_mod.fold(whale_mod.read_records(Path(args.whale))),
                   timed_inputs=timed_inputs)
    rules_mod.append_kills(report.pop("_new_rule_kills"), args.rules)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(_public(report), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(render(report))
    print(f"\nwrote {out}")
    return 0


def _public(report: dict) -> dict:
    """The report as it is written: without the internal intermediates.

    The segment summaries carry `_clv_values` so the per-sport roll-up can
    combine them. That is a working value, not a figure, and the file the page
    reads should carry only figures.
    """
    out = dict(report)
    out["segments"] = {k: {sk: sv for sk, sv in v.items() if not sk.startswith("_")}
                       for k, v in (report.get("segments") or {}).items()}
    return out


if __name__ == "__main__":
    sys.exit(main())
