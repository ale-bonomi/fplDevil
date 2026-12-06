"""Three chip strategies for the page: the best one, and two others worth weighing.

Everything is scored from the season chip calendar (``chips.chip_calendar``):
the projected points each chip adds in each gameweek. The three strategies rank
the same assignments three ways:

  * Max points      : the most projected points, as the planner would play it.
  * Strike early    : near weeks count more. Projections are firmer close in, and
                      a chip played is a chip injuries and rotation cannot spoil.
  * Keep powder dry : later weeks count more. Doubles and blanks are announced
                      late in the season, and a chip held keeps that option open.

The two alternatives are re-scored on plain projected points, so the page shows
what each one gives up against the best.
"""
from __future__ import annotations

import pandas as pd

from .chips import ChipCalendar, assignment_value, chip_calendar, chip_gain, rank_assignments
from .config import CHIP_NAMES
from .data import GameData
from .squad import ManagerTeam

EARLY_RATE = 0.92      # weight per gameweek further away, "strike early"
LATE_RATE = 1.05       # weight per gameweek further away, "keep powder dry"

PROFILES = [
    ("max", "Max points",
     "Every chip in the week it projects to add the most points."),
    ("early", "Strike early",
     "Bank the gains while the projections are firm. Less exposed to injuries and rotation."),
    ("late", "Keep powder dry",
     "Hold chips for later weeks, when doubles and blanks are announced and the fixture list is known."),
]


def _windows(team: ManagerTeam) -> list[tuple[int, int, list[str]]]:
    out = []
    for s, e in sorted({(s, e) for _, s, e in team.chips_available}):
        held = [c for c, cs, ce in team.chips_available if (cs, ce) == (s, e)]
        out.append((s, e, held))
    return out


def _why(table: dict, chip: str, gw: int, assignment: dict[str, int]) -> str:
    r = table[gw]
    doubles, blanks = int(r["doubles"]), int(r["blanks"])
    fixtures = []
    if doubles:
        fixtures.append(f"{doubles} club{'s' if doubles != 1 else ''} play twice")
    if blanks:
        fixtures.append(f"{blanks} club{'s' if blanks != 1 else ''} blank")
    tail = f" {', '.join(fixtures).capitalize()}." if fixtures else ""
    gain = chip_gain(table, chip, gw, assignment)
    if chip == "3xc":
        return f"{r['tc_player']} is the best captain that week at {gain:.1f} expected.{tail}"
    if chip == "bboost":
        gap = gw - assignment.get("wildcard", gw)
        if 0 < gap <= 3:
            weeks = "The week" if gap == 1 else f"{gap} weeks"
            return f"{weeks} after the Wildcard, a bench built for it adds {gain:.1f}.{tail}"
        return f"Your bench projects {gain:.1f} that week.{tail}"
    if chip == "freehit":
        return f"A one-week squad beats your XI by {gain:.1f}.{tail}"
    if chip == "wildcard":
        return f"Your squad is {gain:.1f} behind the best six-week squad, after normal transfers.{tail}"
    return tail.strip()


def _deadline(data: GameData, gw: int) -> str | None:
    dl = data.deadline(gw)
    return None if dl is None or pd.isna(dl) else dl.isoformat()


Plan = dict  # {(start, stop): {chip: gw}}: one assignment per chip window


def _plan_value(table: dict, plan: Plan) -> float:
    return float(sum(assignment_value(table, a) for a in plan.values()))


def _ranked(table: dict, team: ManagerTeam, gws: list[int], score=None, top: int = 1):
    """Per chip window, its assignments best first under ``score``."""
    out = {}
    for s, e, held in _windows(team):
        wgws = [g for g in gws if s <= g <= e]
        if wgws:
            out[(s, e)] = rank_assignments(table, held, [wgws] * len(held), top=top, score=score)
    return out


def _assign(table: dict, team: ManagerTeam, gws: list[int], score) -> Plan:
    """Best assignment for every window under ``score``; windows don't interact."""
    return {w: ranked[0][1] for w, ranked in _ranked(table, team, gws, score).items() if ranked}


def _distinct(table: dict, team: ManagerTeam, gws: list[int], taken: list[Plan]) -> Plan | None:
    """Best plan that differs from every one in ``taken``, changing one window of the first."""
    best, best_val = None, None
    for w, ranked in _ranked(table, team, gws, top=40).items():
        for _, a in ranked:
            plan = dict(taken[0])
            plan[w] = a
            if any(plan == t for t in taken):
                continue
            val = _plan_value(table, plan)
            if best_val is None or val > best_val:
                best, best_val = plan, val
            break
    return best


def build_chip_strategies(data: GameData, proj, team: ManagerTeam, cal: ChipCalendar | None = None) -> dict:
    gw0 = int(data.next_gw)
    held = [{"id": c, "name": CHIP_NAMES.get(c, c), "from": int(s), "to": int(e)}
            for c, s, e in team.chips_available]
    if not team.chips_available:
        return {"gw": gw0, "held": [], "strategies": [], "table": [],
                "notes": ["No chips left to play this season."]}
    if cal is None:
        budget = team.bank + sum(team.selling_price.get(p, float(data.players.loc[p, "price"]))
                                 for p in team.players)
        last = max(e for _, _, e in team.chips_available)
        gws = [g for g in proj.ev.columns if gw0 <= g <= last]
        cal = chip_calendar(data, proj.ev[gws], team.players, budget, team.chips_available)
    frame = cal.table
    gws = [int(g) for g in frame.index]
    table = frame.to_dict("index")

    def weighted(rate):
        def score(a: dict[str, int], _val: float) -> float:  # noqa: ARG001
            return sum(chip_gain(table, c, g, a) * rate ** (g - gw0) for c, g in a.items())
        return score

    picks = {
        "max": _assign(table, team, gws, None),
        "early": _assign(table, team, gws, weighted(EARLY_RATE)),
        "late": _assign(table, team, gws, weighted(LATE_RATE)),
    }
    # Keep the three distinct: an alternative that matches an earlier one becomes the
    # next-best assignment that differs.
    seen: list[Plan] = []
    for key, _, _ in PROFILES:
        if picks[key] in seen:
            alt = _distinct(table, team, gws, seen) if seen else None
            if alt is not None:
                picks[key] = alt
        seen.append(picks[key])

    best_total = _plan_value(table, picks["max"])
    strategies = []
    for key, title, blurb in PROFILES:
        plan = picks[key]
        if not plan:
            continue
        total = _plan_value(table, plan)
        rows = []
        for (s, e), a in plan.items():
            for chip, g in a.items():
                rows.append({
                    "chip": chip,
                    "name": CHIP_NAMES.get(chip, chip),
                    "gw": int(g),
                    "window": [int(s), int(e)],
                    "gain": round(chip_gain(table, chip, g, a), 1),
                    "why": _why(table, chip, g, a),
                    "deadline": _deadline(data, g),
                })
        rows.sort(key=lambda r: r["gw"])
        strategies.append({
            "key": key,
            "title": title,
            "blurb": blurb,
            "recommended": key == "max",
            "total": round(total, 1),
            "vs_best": round(total - best_total, 1),
            "picks": rows,
        })

    tab = []
    for g in gws:
        r = table[g]
        tab.append({
            "gw": g,
            "deadline": _deadline(data, g),
            "doubles": int(r["doubles"]),
            "blanks": int(r["blanks"]),
            "tc_player": str(r["tc_player"]),
            "3xc": round(float(r["tc_gain"]), 1),
            "bboost": round(float(r["bb_gain"]), 1),
            "bboost_after_wc": round(float(r["bb_gain_after_wc"]), 1),
            "freehit": round(float(r["fh_gain"]), 1),
            "wildcard": round(float(r["wc_gain"]), 1),
        })
    return {"gw": gw0, "held": held, "strategies": strategies, "table": tab, "notes": list(cal.notes)}
