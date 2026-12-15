"""College basketball facts, built from the published snapshot.

CBB has no running API: CBB_Predictor commits `data/site/cbb.json` twice a day
and the site reads that file. So the bundle the other sports serve at
`/facts/{id}` is built here instead, from the same file, and every figure in it
is one the site already shows. Same shapes as NBA's builder, minus a `line`:
the snapshot carries no sportsbook spread or total, so no key may look like one.
"""
from __future__ import annotations

from datetime import datetime


def _time(value) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _matchups(rankings: list, home: str, away: str, pick: str) -> list[dict]:
    """Each side's adjusted offence against the other's adjusted defence, as ranks.

    Ranked over the whole table: higher `off` is better, lower `dfn` is better.
    The duel favours whichever unit ranks higher; a tie favours nobody.
    """
    rows = [r for r in rankings if isinstance(r, dict) and r.get("team")
            and _num(r.get("off")) is not None and _num(r.get("dfn")) is not None]
    n = len(rows)
    off = {r["team"]: i + 1 for i, r in enumerate(sorted(rows, key=lambda r: -r["off"]))}
    dfn = {r["team"]: i + 1 for i, r in enumerate(sorted(rows, key=lambda r: r["dfn"]))}
    out = []
    for key, attacker, defender in (("home_offence", home, away), ("away_offence", away, home)):
        a, d = off.get(attacker), dfn.get(defender)
        if a is None or d is None:
            continue
        toward = attacker if a < d else defender if d < a else None
        out.append({"id": key, "attacker": attacker, "defender": defender,
                    "stat": "adjusted offence", "foil": "adjusted defence",
                    "attacker_rank": a, "defender_rank": d, "n_teams": n,
                    "toward_pick": None if toward is None else toward == pick})
    return out


def facts_from_snapshot(snapshot: dict, id: str, now: datetime) -> dict | None:
    """The facts bundle for one game in the snapshot, or None if it is not there."""
    game = next((g for g in snapshot.get("games") or [] if g.get("game_id") == id), None)
    if game is None:
        return None
    home, away = game["home"], game["away"]
    p = _num(game.get("home_win_prob"))
    tip, made = _time(game.get("tip_off")), _time(snapshot.get("generated_at"))

    pick = None
    if p is not None:
        # Home wins a 50/50 tie, the site's own rule.
        pick = {"label": home, "prob": p} if p >= 0.5 else {"label": away, "prob": 1.0 - p}
    if pick is None:
        timing = "none"
    elif tip is None or made is None:
        timing = "unknown"
    else:
        timing = "pre_kickoff" if made < tip else "rebuilt"

    graded = next((r for r in (snapshot.get("results") or {}).get("picks") or []
                   if (r.get("date"), r.get("home"), r.get("away")) == (game.get("date"), home, away)
                   and r.get("home_pts") is not None), None)
    status = "final" if graded else "live" if tip is not None and tip <= now else "upcoming"
    result = None
    if graded:
        result = {"score": f"{home} {graded['home_pts']}-{graded['away_pts']}"}
        if timing == "pre_kickoff" and isinstance(graded.get("hit"), bool):
            result["pick_won"] = graded["hit"]

    markets = []
    if p is not None:
        markets.append({"market": "moneyline", "model": {home: p, away: 1.0 - p}})
    if (m := _num(game.get("pred_margin"))) is not None:
        markets.append({"market": "spread", "model_margin": m})
    if (t := _num(game.get("pred_total"))) is not None:
        markets.append({"market": "total", "model_total": t})

    context = {}
    if pick and (rows := _matchups(snapshot.get("rankings") or [], home, away, pick["label"])):
        context["matchups"] = rows

    pre = (snapshot.get("results") or {}).get("pre_tip") or {}
    record = None
    if isinstance(pre.get("n"), int) and pre["n"] > 0:
        record = {"label": "Picks made before tip-off", "hits": int(pre.get("correct") or 0), "settled": pre["n"]}

    return {"sport": "cbb", "id": id, "title": f"{away} at {home}",
            "starts_at": game.get("tip_off") or game.get("date") or "",
            "status": status, "pick_timing": timing, "pick": pick, "markets": markets,
            "context": context, "record": record, "result": result}
