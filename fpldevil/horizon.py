"""The next six gameweeks, player by player, for the page.

Everything here reads the projections the planner already made (``proj.ev``,
players x gameweeks). Nothing is refitted. The page draws these numbers as the
horizon heatmap, the fixture swing, the payback curve of a transfer and the
gap race against rivals.
"""
from __future__ import annotations

import re

import pandas as pd

from .data import GameData
from .optimizer import best_xi_points

HORIZON = 6
UNAVAILABLE = {"i", "s", "u", "n"}
_FIXTURE = re.compile(r"\s*([^,(]+?)\((H|a)\)\s*(\d)")


def horizon_gws(data: GameData, proj, n: int = HORIZON) -> list[int]:
    """The next ``n`` gameweeks that have projections."""
    return [int(g) for g in list(data.remaining_gws)[:n] if g in proj.ev.columns]


def parse_fixtures(raw) -> list[dict]:
    """``"BUR(a) 2, LEE(H) 3"`` as opponent, venue and difficulty (1 easy to 5 hard)."""
    if raw is None or (isinstance(raw, float) and pd.isna(raw)):
        return []
    return [{"opp": opp.strip(), "venue": "H" if tag == "H" else "A", "fdr": int(mark)}
            for opp, tag, mark in _FIXTURE.findall(str(raw))]


def club_fixtures(proj, club, gw: int) -> list[dict]:
    text = proj.fixture_text
    if text is None or gw not in text.columns or club not in text.index:
        return []
    return parse_fixtures(text.at[club, gw])


def _ev(proj, pid: int, gw: int) -> float:
    try:
        value = float(proj.ev.at[pid, gw])
    except (KeyError, TypeError, ValueError):
        return 0.0
    return 0.0 if pd.isna(value) else value


def _short(data: GameData, club) -> str:
    if "short_name" in data.teams.columns and club in data.teams.index:
        return str(data.teams.loc[club, "short_name"])
    return str(club)


def available(data: GameData, pid: int) -> bool:
    row = data.players.loc[pid]
    if str(row.get("status") or "a") in UNAVAILABLE:
        return False
    chance = row.get("chance_of_playing_next_round")
    return chance is None or pd.isna(chance) or float(chance) >= 50


def player_row(data: GameData, proj, pid: int, gws: list[int]) -> dict:
    """One player's next weeks: opponent, difficulty and expected points per gameweek."""
    row = data.players.loc[pid]
    club = row["team"]
    cells = [{"gw": gw, "xpts": round(_ev(proj, pid, gw), 1), "fixtures": club_fixtures(proj, club, gw)}
             for gw in gws]
    return {
        "id": int(pid),
        "name": data.name(pid),
        "team": _short(data, club),
        "pos": str(row["pos"]),
        "price": round(float(row["price"]), 1),
        "cells": cells,
        "total": round(sum(c["xpts"] for c in cells), 1),
    }


def squad_weeks(data: GameData, proj, squad: list[int], gws: list[int]) -> list[dict]:
    """Best XI plus captain from ``squad`` in each gameweek."""
    squad = [int(p) for p in squad if p in data.players.index and p in proj.ev.index]
    rows = []
    for gw in gws:
        if len(squad) < 11:
            rows.append({"gw": gw, "xpts": 0.0, "captain": None})
            continue
        pts, _, cap = best_xi_points(proj.ev[gw], data.players, squad)
        rows.append({"gw": gw, "xpts": round(pts, 1), "captain": data.name(cap)})
    return rows


def move_weeks(data: GameData, proj, squad: list[int], out_id: int, in_id: int, gws: list[int]) -> list[dict]:
    """What one transfer adds to the best XI plus captain, gameweek by gameweek."""
    squad = [int(p) for p in squad]
    after = [p for p in squad if p != int(out_id)] + [int(in_id)]
    rows = []
    for gw in gws:
        before, _, _ = best_xi_points(proj.ev[gw], data.players, squad)
        now, _, _ = best_xi_points(proj.ev[gw], data.players, after)
        rows.append({"gw": gw, "gain": round(now - before, 1)})
    return rows


def fixture_run(data: GameData, proj, pid: int, gws: list[int]) -> list[dict]:
    """A player's next fixtures: opponent, FPL difficulty (1-5) and expected points per week."""
    club = int(data.players.loc[pid, "team"])
    fx = data.fixtures
    rows = []
    for g in gws:
        games = fx[(fx["event"] == g) & ((fx["team_h"] == club) | (fx["team_a"] == club))]
        opp = []
        for _, f in games.iterrows():
            home = int(f["team_h"]) == club
            other = int(f["team_a"] if home else f["team_h"])
            col = "team_h_difficulty" if home else "team_a_difficulty"
            fdr = int(f[col]) if col in f and not pd.isna(f[col]) else 3
            opp.append({"opp": _short(data, other), "venue": "H" if home else "A", "fdr": fdr})
        xp = float(proj.ev.at[pid, g]) if g in proj.ev.columns else 0.0
        rows.append({"gw": int(g), "fixtures": opp, "xpts": round(xp, 1)})
    return rows


def build_horizon(data: GameData, proj, squad: list[int], lineup: list[int], bench: list[int],
                  gws: list[int], *, rating: dict | None = None, per_pos: int = 3) -> dict:
    """The six-week view: your 15, the best targets you don't own, and fixtures by club."""
    owned = {int(p) for p in squad}
    order = [int(p) for p in lineup] + [int(p) for p in bench]
    order += [int(p) for p in squad if int(p) not in order]
    starters = {int(p) for p in lineup}
    players = []
    for pid in order:
        row = player_row(data, proj, pid, gws)
        row["starter"] = pid in starters
        players.append(row)

    totals = proj.ev[gws].sum(axis=1) if gws else proj.ev.iloc[:, 0] * 0
    targets = []
    for pos in ("GKP", "DEF", "MID", "FWD"):
        pool = [int(pid) for pid in data.players.index[data.players["pos"] == pos]
                if int(pid) not in owned and pid in totals.index and available(data, int(pid))]
        pool.sort(key=lambda pid: -float(totals.get(pid, 0.0)))
        targets.extend(player_row(data, proj, pid, gws) for pid in pool[:per_pos])
    targets.sort(key=lambda row: -row["total"])

    clubs = []
    seen = []
    for pid in order:
        club = data.players.loc[pid, "team"]
        if club in seen:
            continue
        seen.append(club)
        cells = [{"gw": gw, "fixtures": club_fixtures(proj, club, gw)} for gw in gws]
        hard = [f["fdr"] for c in cells for f in c["fixtures"]]
        clubs.append({"team": _short(data, club), "cells": cells,
                      "ease": round(sum(hard) / len(hard), 2) if hard else None})

    weeks = squad_weeks(data, proj, order, gws)
    ceilings = {w["gw"]: w for w in (rating or {}).get("weeks") or []}
    for week in weeks:
        rated = ceilings.get(week["gw"])
        week["ceiling"] = rated["ceiling"] if rated else None
        week["rating"] = rated["rating"] if rated else None
    return {"gws": gws, "players": players, "targets": targets, "clubs": clubs, "weeks": weeks}
