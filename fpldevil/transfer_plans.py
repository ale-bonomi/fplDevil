"""Transfer plans: your squad at its selling prices, the market, and a rating for any draft.

FPL only lets you keep half of a player's price rise (rounded down to £0.1m), so
the money a sale raises is often less than the price the app shows. The page
plans with these numbers so a transfer that looks affordable here is affordable
in the official app.

A draft is the squad after its transfers plus the bank left over. It is rated
with the same team rating as the Home page (out of 100 over the next five
gameweeks) and its expected points over the next six, minus any hits.
"""
from __future__ import annotations

from collections import Counter

import pandas as pd

from .config import HIT_COST, MAX_PER_TEAM, POSITIONS, SQUAD_LIMITS, SQUAD_SIZE
from .data import GameData
from .horizon import horizon_gws
from .optimizer import best_xi_points
from .rating import rate_team
from .squad import ManagerTeam

RATE_WEEKS = 5


def _short(data: GameData, club) -> str:
    if "short_name" in data.teams.columns and club in data.teams.index:
        return str(data.teams.loc[club, "short_name"])
    return str(club)


def _xpts(proj, pid: int, gws: list[int]) -> list[float]:
    out = []
    for g in gws:
        try:
            v = float(proj.ev.at[pid, g])
        except (KeyError, TypeError, ValueError):
            v = 0.0
        out.append(round(0.0 if pd.isna(v) else v, 1))
    return out


def _row(data: GameData, proj, pid: int, gws: list[int]) -> dict:
    row = data.players.loc[pid]
    chance = row.get("chance_of_playing_next_round")
    xs = _xpts(proj, pid, gws)
    return {
        "id": int(pid),
        "name": str(row["web_name"]),
        "team": _short(data, row["team"]),
        "club": int(row["team"]),
        "pos": str(row["pos"]),
        "price": round(float(row["price"]), 1),
        "status": str(row.get("status") or "a"),
        "chance": None if chance is None or pd.isna(chance) else int(chance),
        "news": str(row.get("news") or ""),
        "xpts": xs,
        "total": round(sum(xs), 1),
    }


def squad_rows(data: GameData, proj, team: ManagerTeam) -> dict:
    """The 15 you own with purchase, selling and current prices."""
    gws = horizon_gws(data, proj)
    rows = []
    for pid in team.players:
        r = _row(data, proj, pid, gws)
        r["selling_price"] = round(float(team.selling_price.get(pid, r["price"])), 1)
        r["purchase_price"] = (round(float(team.purchase_price[pid]), 1)
                               if pid in team.purchase_price else None)
        rows.append(r)
    order = {"GKP": 0, "DEF": 1, "MID": 2, "FWD": 3}
    rows.sort(key=lambda r: (order.get(r["pos"], 9), -r["total"]))
    return {
        "gws": gws,
        "bank": round(float(team.bank), 1),
        "free_transfers": int(team.free_transfers),
        "picks_gw": team.gw,
        "players": rows,
    }


def market_rows(data: GameData, proj) -> dict:
    """Every player at today's price with his next six weeks."""
    gws = horizon_gws(data, proj)
    rows = [_row(data, proj, int(pid), gws) for pid in data.players.index]
    rows.sort(key=lambda r: -r["total"])
    return {"gw": int(data.next_gw), "gws": gws, "players": rows}


def check_squad(data: GameData, squad: list[int], bank: float) -> list[str]:
    """Rule breaks in a draft squad, as sentences. Empty when it is legal."""
    problems = []
    if len(squad) != SQUAD_SIZE or len(set(squad)) != SQUAD_SIZE:
        problems.append(f"A squad needs {SQUAD_SIZE} different players; this one has {len(set(squad))}.")
    missing = [pid for pid in squad if pid not in data.players.index]
    if missing:
        problems.append("Some players are no longer in the FPL game.")
        return problems
    pos = Counter(int(data.players.loc[pid, "element_type"]) for pid in squad)
    for q, n in SQUAD_LIMITS.items():
        if pos.get(q, 0) != n:
            problems.append(f"{n} {POSITIONS[q]} needed, this squad has {pos.get(q, 0)}.")
    clubs = Counter(int(data.players.loc[pid, "team"]) for pid in squad)
    for club, n in clubs.items():
        if n > MAX_PER_TEAM:
            problems.append(f"{n} players from {_short(data, club)}; the limit is {MAX_PER_TEAM}.")
    if bank < -1e-6:
        problems.append(f"£{-bank:.1f}m short. Sell for more or buy cheaper.")
    return problems


def rate_plan(data: GameData, proj, team: ManagerTeam, squad: list[int], bank: float,
              transfers: int | None = None, time_limit: float = 5.0) -> dict:
    """Team rating and six-week points for a draft squad, against the squad you own now."""
    squad = [int(p) for p in squad]
    bank = round(float(bank), 1)
    problems = check_squad(data, squad, bank)
    if transfers is None:
        transfers = len(set(squad) - set(team.players))
    hits = max(0, int(transfers) - int(team.free_transfers))
    out = {"valid": not problems, "problems": problems, "transfers": int(transfers),
           "hits": hits, "hit_cost": hits * HIT_COST, "bank": bank}
    if problems:
        return out
    rate_gws = [g for g in list(data.remaining_gws)[:RATE_WEEKS] if g in proj.ev.columns]
    six = horizon_gws(data, proj)
    rating = rate_team(proj.ev[rate_gws], data.players, squad, bank, team.selling_price,
                       time_limit=time_limit)
    weeks = []
    for g in six:
        pts, _, cap = best_xi_points(proj.ev[g], data.players, squad)
        base, _, _ = best_xi_points(proj.ev[g], data.players, team.players)
        weeks.append({"gw": int(g), "xpts": round(pts, 1), "base": round(base, 1),
                      "captain": data.name(cap)})
    total = sum(w["xpts"] for w in weeks)
    base = sum(w["base"] for w in weeks)
    out.update({
        "rating": rating.rating,
        "weighted_xpts": rating.xpts,
        "ceiling": rating.ceiling,
        "from": int(rate_gws[0]), "to": int(rate_gws[-1]),
        "weeks": weeks,
        "xpts": round(total, 1),
        "gain": round(total - base - hits * HIT_COST, 1),
        "net_xpts": round(total - hits * HIT_COST, 1),
    })
    return out
