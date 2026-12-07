"""Archnemesis: one rival you want to finish above, wherever they sit.

Everything here serves a single number, your chance of finishing the season
above them:

    margin = sum over players of (your multiplier - their multiplier) * xpts
    P(above) = Phi((margin_mean - gap) / sqrt(margin_var + rest_var))

``gap`` is their total minus yours. ``margin`` covers the horizon, where both
squads are known. A player you both start cancels out. Each player's points are
treated as independent with variance ``VAR_PER_POINT * xpts``, which is close
to what FPL scores show. ``rest_var`` is the weeks after the horizon: no edge
either way, but each adds the spread your weekly head-to-head scores have shown
this season (or the horizon's own spread per week, early in the season).

Moves and captains are ranked by how much they lift that chance. That makes the
strategy follow the table on its own: behind them, the chance rises with
variance, so players they lack (differentials) count for more; ahead of them,
it rises as variance falls, so covering their players counts for more.

Their squad is the last one FPL made public, captain included.
"""
from __future__ import annotations

import math

from .config import CHIP_NAMES
from .data import GameData
from .squad import remaining_chips

VAR_PER_POINT = 2.5
MIN_SD = 1.0


def chance(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


class Duel:
    """Margin mean and variance between two sets of multipliers."""

    def __init__(self, xpts: dict[int, float], yours: dict[int, int], theirs: dict[int, int], gap: float,
                 rest_var: float = 0.0):
        self.rest_var = float(rest_var)
        self.x = xpts
        self.yours = dict(yours)
        self.theirs = dict(theirs)
        self.gap = float(gap)
        self.mean = 0.0
        self.var = 0.0
        for pid in set(self.yours) | set(self.theirs):
            d = self.yours.get(pid, 0) - self.theirs.get(pid, 0)
            x = max(self.x.get(pid, 0.0), 0.0)
            self.mean += d * x
            self.var += d * d * VAR_PER_POINT * x

    def z(self, mean: float | None = None, var: float | None = None) -> float:
        mean = self.mean if mean is None else mean
        var = self.var if var is None else var
        return (mean - self.gap) / max(math.sqrt(max(var, 0.0) + self.rest_var), MIN_SD)

    def _term(self, pid: int, mine: int, x: dict[int, float] | None = None) -> tuple[float, float]:
        x = max((x or self.x).get(pid, 0.0), 0.0)
        d = mine - self.theirs.get(pid, 0)
        return d * x, d * d * VAR_PER_POINT * x

    def swap(self, out: int, inn: int) -> tuple[float, float]:
        """Mean and variance after ``inn`` replaces ``out`` on the same multiplier."""
        m = self.yours.get(out, 0)
        mean, var = self.mean, self.var
        for pid, before, after in ((out, m, 0), (inn, self.yours.get(inn, 0), m)):
            b_mean, b_var = self._term(pid, before)
            a_mean, a_var = self._term(pid, after)
            mean += a_mean - b_mean
            var += a_var - b_var
        return mean, var

    def armband(self, old: int, new: int, week: dict[int, float]) -> tuple[float, float]:
        """Mean and variance when the armband moves for one week only."""
        mean, var = self.mean, self.var
        for pid, delta in ((old, -1), (new, 1)):
            x = max(week.get(pid, 0.0), 0.0)
            base = self.yours.get(pid, 0) - self.theirs.get(pid, 0)
            # The week's share of this player's horizon points, at base and with the armband shifted.
            mean += delta * x
            var += ((base + delta) ** 2 - base ** 2) * VAR_PER_POINT * x
        return mean, var


def _their_multipliers(picks: dict) -> dict[int, int]:
    """Last week's picks as a normal week: no Bench Boost, Triple Captain as 2x."""
    out = {}
    for p in picks.get("picks", []) or []:
        pid = int(p["element"])
        if int(p.get("position", 1)) > 11:
            out[pid] = 0
        elif p.get("is_captain"):
            out[pid] = 2
        else:
            out[pid] = 1
    return out


def _form(history: dict, weeks: int = 5) -> list[dict]:
    rows = history.get("current", []) or []
    return [{"gw": int(r["event"]), "points": int(r.get("points", 0)) - int(r.get("event_transfers_cost", 0) or 0)}
            for r in rows][-weeks:]


def build_nemesis(client, data: GameData, *, nemesis_id: int, team_id: int, you_total: int,
                  your_mult: dict[int, int], captain: int | None, last_gw: int, gws: list[int],
                  xh, xnext, describe, budget_for, club_ok, available, notes: list[str]) -> dict | None:
    nemesis_id = int(nemesis_id)
    if nemesis_id == int(team_id):
        notes.append("Your archnemesis can't be your own team.")
        return None
    try:
        entry = client.entry(nemesis_id)
        picks = client.picks(nemesis_id, last_gw)
    except Exception as exc:  # noqa: BLE001
        notes.append(f"Archnemesis {nemesis_id} could not be read: {exc}")
        return None
    try:
        history = client.entry_history(nemesis_id)
    except Exception:  # noqa: BLE001
        history = {}
    try:
        your_history = client.entry_history(int(team_id))
    except Exception:  # noqa: BLE001
        your_history = {}

    theirs = {pid: m for pid, m in _their_multipliers(picks).items() if pid in data.players.index}
    total = int(entry.get("summary_overall_points") or 0)
    gap = total - int(you_total)
    x = {int(pid): float(v) for pid, v in xh.items()}
    week = {int(pid): float(v) for pid, v in xnext.items()}

    # ------------------------------------------------------ head to head
    yours_by_gw = {int(r["event"]): int(r.get("points", 0)) - int(r.get("event_transfers_cost", 0) or 0)
                   for r in your_history.get("current", []) or []}
    won = lost = drawn = 0
    diffs = []
    duel_weeks = []
    for row in history.get("current", []) or []:
        gw = int(row["event"])
        if gw not in yours_by_gw:
            continue
        theirs_pts = int(row.get("points", 0)) - int(row.get("event_transfers_cost", 0) or 0)
        diffs.append(yours_by_gw[gw] - theirs_pts)
        duel_weeks.append({"gw": gw, "you": yours_by_gw[gw], "them": theirs_pts})
        if yours_by_gw[gw] > theirs_pts:
            won += 1
        elif yours_by_gw[gw] < theirs_pts:
            lost += 1
        else:
            drawn += 1

    horizon = Duel(x, your_mult, theirs, gap)
    after = [g for g in data.remaining_gws if gws and g > gws[-1]]
    if len(diffs) >= 4:
        mean_d = sum(diffs) / len(diffs)
        weekly_var = sum((d - mean_d) ** 2 for d in diffs) / (len(diffs) - 1)
    else:
        weekly_var = horizon.var / max(len(gws), 1)
    duel = Duel(x, your_mult, theirs, gap, rest_var=weekly_var * len(after))
    z0 = duel.z()
    behind = gap > duel.mean
    held = remaining_chips(data.chip_windows, history, data.next_gw) if history else []
    chips_left = sorted({CHIP_NAMES.get(c, c) for c, s, e in held if s <= data.next_gw <= e})
    your_held = remaining_chips(data.chip_windows, your_history, data.next_gw) if your_history else []
    your_chips = sorted({CHIP_NAMES.get(c, c) for c, s, e in your_held if s <= data.next_gw <= e})

    # ------------------------------------------------------ battle lines
    def edge(pid: int) -> float:
        return (your_mult.get(pid, 0) - theirs.get(pid, 0)) * x.get(pid, 0.0)

    their_weapons = sorted((pid for pid in theirs if edge(pid) < 0), key=edge)[:5]
    your_weapons = sorted((pid for pid in your_mult if edge(pid) > 0), key=lambda pid: -edge(pid))[:5]
    shared = sorted((pid for pid in theirs if theirs[pid] > 0 and your_mult.get(pid, 0) > 0),
                    key=lambda pid: -x.get(pid, 0.0))
    their_captain = next((pid for pid, m in theirs.items() if m == 2), None)
    flagged = [describe(pid) for pid, m in theirs.items() if m > 0 and not available(pid)]

    def weapon(pid: int) -> dict:
        return {**describe(pid), "edge": round(edge(pid), 1),
                "yours_mult": your_mult.get(pid, 0), "theirs_mult": theirs.get(pid, 0)}

    # ------------------------------------------------------------- moves
    starters = [pid for pid, m in your_mult.items() if m > 0]
    candidates = [int(pid) for pid in data.players.index
                  if int(pid) not in your_mult and available(int(pid)) and x.get(int(pid), 0.0) > 0]
    candidates.sort(key=lambda pid: -x.get(pid, 0.0))
    best_by_out: dict[int, tuple[int, float, float, float]] = {}
    for inn in candidates[:250]:
        pos = str(data.players.loc[inn, "pos"])
        price = float(data.players.loc[inn, "price"])
        for out in starters:
            if str(data.players.loc[out, "pos"]) != pos:
                continue
            if price > budget_for(out) + 1e-9 or not club_ok(inn, out):
                continue
            mean, var = duel.swap(out, inn)
            z = duel.z(mean, var)
            if z <= z0 + 1e-9:
                continue
            if out not in best_by_out or z > best_by_out[out][1]:
                best_by_out[out] = (inn, z, mean, var)
    moves = []
    for out, (inn, z, mean, var) in sorted(best_by_out.items(), key=lambda kv: -kv[1][1])[:5]:
        moves.append({
            "in": describe(inn), "out": describe(out),
            "covers": theirs.get(inn, 0) > 0, "drops_cover": theirs.get(out, 0) > 0,
            "chance": round(chance(z), 4), "lift": round(chance(z) - chance(z0), 4),
            "margin": round(mean - duel.mean, 1), "sd": round(math.sqrt(max(var, 0.0)), 1),
        })

    # ----------------------------------------------------------- captain
    captains = []
    if captain is not None:
        for pid in starters:
            mean, var = duel.armband(captain, pid, week) if pid != captain else (duel.mean, duel.var)
            z = duel.z(mean, var)
            captains.append({**describe(pid), "chance": round(chance(z), 4),
                             "lift": round(chance(z) - chance(z0), 4), "current": pid == captain,
                             "theirs_mult": theirs.get(pid, 0)})
        captains.sort(key=lambda row: -row["chance"])
        captains = captains[:4]

    manager = " ".join(str(entry.get(k) or "") for k in ("player_first_name", "player_last_name")).strip()
    return {
        "id": nemesis_id,
        "name": str(entry.get("name") or nemesis_id),
        "manager": manager,
        "total": total,
        "gap": gap,
        "chip": picks.get("active_chip"),
        "mode": "hunt" if behind else "shadow",
        "chance": round(chance(z0), 4),
        "final_gw": int(after[-1]) if after else (int(gws[-1]) if gws else int(data.next_gw)),
        "weekly_sd": round(math.sqrt(max(weekly_var, 0.0)), 1),
        "margin": round(duel.mean, 1),
        "sd": round(math.sqrt(max(duel.var, 0.0)), 1),
        "their_next": round(sum(week.get(pid, 0.0) * m for pid, m in theirs.items()), 1),
        "captain": describe(their_captain) if their_captain is not None else None,
        "record": {"won": won, "lost": lost, "drawn": drawn},
        "form": _form(history),
        "your_form": _form(your_history),
        "chips_left": chips_left,
        "your_chips": your_chips,
        "their_weapons": [weapon(pid) for pid in their_weapons],
        "your_weapons": [weapon(pid) for pid in your_weapons],
        "shared": [describe(pid) for pid in shared[:6]],
        "shared_count": len(shared),
        "flagged": flagged,
        "moves": moves,
        "captains": captains,
        "duel_weeks": duel_weeks,
        "lineups": sorted(({**describe(pid), "yours_mult": your_mult.get(pid, 0), "theirs_mult": theirs.get(pid, 0),
                            "in_yours": pid in your_mult, "in_theirs": pid in theirs}
                           for pid in set(your_mult) | set(theirs)),
                          key=lambda row: -row["xpts"]),
        "squad_ids": sorted(theirs),
    }
