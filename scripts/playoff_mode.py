"""
playoff_mode.py — build the playoff bracket payload for the Tribune.

Fantrax hands back the post-season schedule as SDS brackets: once the regular
season ends, every matchup slot is a placeholder such as {"seed": 4} or
{"bye": true} with no team names attached. This module turns those slots into
something the paper can print:

  * seeds 1-3 are the three DIVISION WINNERS, ordered by record then points
    (the league's own convention — the Tribune follows it, it does not invent it)
  * seeds 4-6 are the best remaining teams, same ordering
  * week-15 slots resolve to real teams, because those seeds ARE the field
  * later-round slots stay as "Seed N" unless Fantrax has already filled in a
    real team, so the paper never guesses a matchup that hasn't happened

The payload is deterministic: no LLM, no network.
"""
from __future__ import annotations

def _record(pts: str) -> tuple[int, int, int]:
    try:
        w, l, t = (int(x) for x in str(pts).split("-"))
        return w, l, t
    except (ValueError, AttributeError):
        return 0, 0, 0


def playoff_settings(bundle: dict) -> dict:
    raw = bundle.get("_raw_league_info") or {}
    p = raw.get("playoffs") or {}
    return {
        "used": bool(p.get("used")),
        "first": int(p.get("firstPlayoffPeriod") or 0),
        "last_regular": int(p.get("lastRegularSeasonPeriod") or 0),
        "teams": int(p.get("numPlayoffTeams") or 0),
    }


def is_playoff_week(bundle: dict, displayed_week: int) -> bool:
    s = playoff_settings(bundle)
    return bool(s["used"] and s["first"] and displayed_week >= s["first"])


def build_seeds(bundle: dict, num_teams: int) -> list[dict]:
    """Division winners first, then the best of the rest. Record, then points."""
    division = {}
    for tid, info in (bundle.get("_raw_league_info") or {}).get("teamInfo", {}).items():
        division[tid] = info.get("division") or ""

    rows = []
    for s in bundle.get("standings") or []:
        w, l, t = _record(s.get("points"))
        rows.append({
            "team_id": s.get("teamId"),
            "team": s.get("teamName") or "",
            "w": w, "l": l, "t": t,
            "record": f"{w}-{l}" + (f"-{t}" if t else ""),
            "pf": float(s.get("totalPointsFor") or 0.0),
            "division": division.get(s.get("teamId"), ""),
        })
    if not rows:
        return []

    key = lambda r: (-r["w"], -r["pf"])
    winners = {}
    for dv in {r["division"] for r in rows}:
        pool = [r for r in rows if r["division"] == dv]
        if pool:
            winners[dv] = min(pool, key=key)

    winner_ids = {w["team_id"] for w in winners.values()}
    seeded = sorted(winners.values(), key=key)
    rest = sorted([r for r in rows if r["team_id"] not in winner_ids], key=key)
    seeded += rest[: max(0, num_teams - len(seeded))]

    out = []
    for i, r in enumerate(seeded[:num_teams], 1):
        out.append({**r, "seed": i, "division_winner": r["team_id"] in winner_ids})
    return out


def _slot(side: dict, seed_map: dict, resolve_seeds: bool) -> dict:
    """One side of a bracket game: real team if known, else a labelled slot.

    ``resolve_seeds`` is true only in the opening playoff week, where the seeds
    in the bracket ARE the field. In later rounds Fantrax keeps the original
    seed numbers as placeholders for "winner of that slot", so resolving them
    to a team would print a matchup that may never happen.
    """
    if not isinstance(side, dict):
        return {"label": "TBD", "team": None, "seed": None, "resolved": False}
    if side.get("bye"):
        return {"label": "BYE", "team": None, "seed": None, "resolved": True, "bye": True}

    name = side.get("name")
    tid = side.get("id")
    seed = side.get("seed")
    if name:
        return {"label": name, "team": name, "team_id": tid, "seed": seed, "resolved": True}
    if seed is not None:
        if resolve_seeds:
            team = seed_map.get(int(seed))
            if team:
                return {"label": team["team"], "team": team["team"], "team_id": team["team_id"],
                        "seed": int(seed), "resolved": True}
        return {"label": "TBD", "team": None, "seed": int(seed), "resolved": False}
    return {"label": "TBD", "team": None, "seed": None, "resolved": False}


def build_playoff(bundle: dict, displayed_week: int) -> dict | None:
    settings = playoff_settings(bundle)
    if not (settings["used"] and settings["first"]):
        return None
    if displayed_week < settings["first"]:
        return None

    seeds = build_seeds(bundle, settings["teams"] or 6)
    seed_map = {s["seed"]: s for s in seeds}
    first_week = displayed_week == settings["first"]

    block = next((b for b in bundle.get("matchups") or []
                  if int(b.get("period") or 0) == displayed_week), None)
    games, byes = [], []
    for g in (block or {}).get("matchupList", []):
        a = _slot(g.get("away") or {}, seed_map, first_week)
        h = _slot(g.get("home") or {}, seed_map, first_week)
        if a.get("bye") and h.get("seed"):
            byes.append({"seed": h["seed"], "team": h["team"],
                         "team_id": h.get("team_id")})
            continue
        if h.get("bye") and a.get("seed"):
            byes.append({"seed": a["seed"], "team": a["team"],
                         "team_id": a.get("team_id")})
            continue
        games.append({
            "away": a,
            "home": h,
            "away_projected": g.get("away_projected_points"),
            "home_projected": g.get("home_projected_points"),
            "unresolved": not (a["resolved"] and h["resolved"]),
        })

    qualified = {s["team_id"] for s in seeds}
    eliminated = [
        {"team_id": s.get("teamId"), "team": s.get("teamName") or ""}
        for s in bundle.get("standings") or []
        if s.get("teamId") not in qualified
    ]

    return {
        "mode": "playoff",
        "first_playoff_week": settings["first"],
        "last_regular_week": settings["last_regular"],
        "num_teams": settings["teams"],
        "round": min(3, displayed_week - settings["first"] + 1),
        "rounds_total": 3,
        "week": displayed_week,
        "seeds": seeds,
        "byes": byes,
        "games": games,
        "eliminated": eliminated,
        "championship_week": settings["first"] + 2,
    }
