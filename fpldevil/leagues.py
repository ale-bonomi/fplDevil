"""Mini-league view: what your nearest rivals own, and where to differ.

Rival squads are their most recent public picks (the last deadline that has
passed). Next week's picks stay hidden until the deadline, so the template
is last week's teams.

Each rival is weighted by how close their total is to yours:
``weight = exp(-|gap| / GAP_SCALE)``. A rival level on points counts fully; one
40 points away counts about a third as much.

Strategy tilts the expected points of each player by how much of that weighted
field owns him:

    score = xpts * (1 + tilt * (share - 0.5))

``medium`` (tilt 0) is plain expected points. ``safe`` lifts players the field
owns, so you rise and fall with them. ``aggressive`` lifts players the field
lacks, the differentials that move you past them when they score.
"""
from __future__ import annotations

import math

import pandas as pd

from .api import FPLClient
from .data import GameData, load_game_data
from .projections import fetch_histories, project, quick_candidates
from . import timing
from .config import PlannerParams, apply_plan_mode
from .horizon import fixture_run, move_weeks, squad_weeks
from .optimizer import rank_transfers
from .nemesis import build_nemesis
from .override import apply_override
from .report import _fixture_for, week_sheet
from .squad import load_manager_team

GAP_SCALE = 40.0
PAGE_SIZE = 50
TILT = {"safe": 0.8, "medium": 0.0, "aggressive": -0.8}
STRATEGY_LABELS = {"safe": "Safe", "medium": "Medium", "aggressive": "Aggressive"}
SQUAD_SHAPE = {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3}
UNAVAILABLE = {"i", "s", "u", "n"}


def entry_leagues(client: FPLClient, team_id: int) -> list[dict]:
    """The classic leagues on a manager's entry. Private leagues come first."""
    entry = client.entry(int(team_id))
    rows = []
    for league in (entry.get("leagues") or {}).get("classic", []) or []:
        rows.append({
            "id": int(league["id"]),
            "name": str(league.get("name") or league["id"]),
            "rank": league.get("entry_rank"),
            "size": league.get("rank_count"),
            "private": league.get("league_type") == "x",
        })
    rows.sort(key=lambda row: (not row["private"], row["size"] or 0))
    return rows


def league_table(client: FPLClient, league_id: int, page: int = 1) -> dict:
    """One page of a classic league's standings, for scrolling the whole table."""
    raw = client.league_standings(int(league_id), max(1, int(page)))
    meta = raw.get("league") or {}
    standings = raw.get("standings") or {}
    rows = [{
        "id": int(row["entry"]),
        "name": str(row.get("entry_name") or row["entry"]),
        "manager": str(row.get("player_name") or ""),
        "rank": row.get("rank"),
        "last_rank": row.get("last_rank"),
        "total": int(row.get("total") or 0),
        "event_total": int(row.get("event_total") or 0),
    } for row in standings.get("results") or []]
    return {"id": int(league_id), "name": str(meta.get("name") or league_id),
            "page": int(standings.get("page") or page), "has_next": bool(standings.get("has_next")),
            "rows": rows}


def rival_weight(gap: float) -> float:
    return math.exp(-abs(float(gap)) / GAP_SCALE)


def tilted(xpts: float, share: float, strategy: str) -> float:
    return float(xpts) * (1.0 + TILT.get(strategy, 0.0) * (float(share) - 0.5))


def _standing_page(client: FPLClient, league_id: int, rank: int | None) -> list[dict]:
    page = 1 if not rank else (int(rank) - 1) // PAGE_SIZE + 1
    standings = client.league_standings(int(league_id), page).get("standings") or {}
    return list(standings.get("results") or [])


def _short(data: GameData, team_id) -> str:
    if "short_name" in data.teams.columns and team_id in data.teams.index:
        return str(data.teams.loc[team_id, "short_name"])
    return str(team_id)


def _player_row(data: GameData, pid: int) -> dict:
    row = data.players.loc[pid]
    return {"id": int(pid), "name": str(row["web_name"]), "team": _short(data, row["team"]),
            "pos": str(row["pos"]), "price": round(float(row["price"]), 1)}


def _available(data: GameData, pid: int) -> bool:
    row = data.players.loc[pid]
    if str(row.get("status") or "a") in UNAVAILABLE:
        return False
    chance = row.get("chance_of_playing_next_round")
    return chance is None or pd.isna(chance) or float(chance) >= 50


def build_leagues(client: FPLClient, team_id: int, league_ids: list[int] | None = None, *,
                  strategy: str = "medium", horizon: int = 3, max_rivals: int = 30,
                  history_top: int = 150, nemesis: int | None = None, ctx=None,
                  override: dict | None = None) -> dict:
    """``ctx`` is a prebuilt GameContext; with it, projections are reused instead of refitted.
    ``override`` is your correction to the public squad (see ``override.py``)."""
    strategy = strategy if strategy in TILT else "medium"
    data = ctx.data if ctx is not None else load_game_data(client)
    team = apply_override(load_manager_team(client, data, int(team_id)), data, override)
    entry = client.entry(int(team_id))
    leagues = entry_leagues(client, team_id)
    known = {row["id"]: row for row in leagues}
    if not league_ids:
        league_ids = [row["id"] for row in leagues if row["private"]][:3]
    league_ids = [int(x) for x in league_ids]
    last_gw = int(entry.get("current_event") or data.next_gw - 1)
    gw = data.next_gw
    gws = [g for g in data.remaining_gws][:max(1, int(horizon))]
    notes: list[str] = []

    # ----------------------------------------------------------- rivals
    you_total = None
    rivals: dict[int, dict] = {}
    used_leagues = []
    for lid in league_ids:
        try:
            rows = _standing_page(client, lid, (known.get(lid) or {}).get("rank"))
        except Exception as exc:  # noqa: BLE001
            notes.append(f"League {lid} could not be read: {exc}")
            continue
        name = (known.get(lid) or {}).get("name")
        try:
            meta = client.league_standings(lid, 1).get("league") or {}
            name = name or meta.get("name")
        except Exception:  # noqa: BLE001
            pass
        used_leagues.append({"id": lid, "name": name or str(lid)})
        for row in rows:
            eid = int(row["entry"])
            if eid == int(team_id):
                you_total = int(row.get("total") or 0)
                continue
            rival = rivals.setdefault(eid, {
                "id": eid,
                "name": str(row.get("entry_name") or eid),
                "manager": str(row.get("player_name") or ""),
                "total": int(row.get("total") or 0),
                "leagues": [],
            })
            rival["leagues"].append(name or str(lid))
    if you_total is None:
        you_total = int(entry.get("summary_overall_points") or 0)
    for rival in rivals.values():
        rival["gap"] = rival["total"] - you_total
        rival["weight"] = rival_weight(rival["gap"])
    nearest = sorted(rivals.values(), key=lambda r: (abs(r["gap"]), -r["total"]))[:max_rivals]

    squads: dict[int, list[dict]] = {}
    for rival in nearest:
        try:
            picks = client.picks(rival["id"], last_gw)
        except Exception:  # noqa: BLE001
            continue
        squads[rival["id"]] = [p for p in picks.get("picks", []) if int(p["element"]) in data.players.index]
        rival["chip"] = picks.get("active_chip")
    nearest = [r for r in nearest if r["id"] in squads]

    # ----------------------------------------------------- projections
    owned = [int(p) for p in team.players]
    rival_ids = {int(p["element"]) for picks in squads.values() for p in picks}
    if nemesis and int(nemesis) != int(team_id):
        try:
            rival_ids |= {int(p["element"]) for p in client.picks(int(nemesis), last_gw).get("picks", [])
                          if int(p["element"]) in data.players.index}
        except Exception:  # noqa: BLE001
            pass
    if ctx is not None:
        proj = ctx.proj
    else:
        hist_ids = set(owned) | rival_ids
        if history_top:
            hist_ids |= {int(p) for p in quick_candidates(data, history_top)}
        histories = fetch_histories(client, data, sorted(hist_ids))
        proj = project(data, histories=histories)
    gws = [g for g in gws if g in proj.ev.columns]
    xh = proj.ev[gws].sum(axis=1) if gws else proj.ev.iloc[:, 0] * 0
    xnext = proj.ev[gw] if gw in proj.ev.columns else xh * 0
    sheet = week_sheet(data, proj, owned, gw)

    total_w = sum(r["weight"] for r in nearest) or 1.0
    share: dict[int, float] = {}
    eo: dict[int, float] = {}
    cap_share: dict[int, float] = {}
    owners: dict[int, int] = {}
    for rival in nearest:
        w = rival["weight"] / total_w
        for pick in squads[rival["id"]]:
            pid = int(pick["element"])
            mult = int(pick.get("multiplier", 1))
            if mult > 0:
                share[pid] = share.get(pid, 0.0) + w
            eo[pid] = eo.get(pid, 0.0) + w * mult
            owners[pid] = owners.get(pid, 0) + 1
            if pick.get("is_captain"):
                cap_share[pid] = cap_share.get(pid, 0.0) + w
    your_mult = {pid: 0 for pid in owned}
    for pid in sheet.lineup:
        your_mult[int(pid)] = 2 if pid == sheet.captain else 1

    def fixtures(pid: int) -> list[dict]:
        return [{"gw": int(g), "text": _fixture_for(data, proj, pid, int(g)),
                 "xpts": round(float(proj.ev.at[pid, g]), 1)} for g in gws]

    def describe(pid: int) -> dict:
        return {**_player_row(data, pid), "share": round(share.get(pid, 0.0), 3),
                "eo": round(eo.get(pid, 0.0), 3), "xpts": round(float(xh.get(pid, 0.0)), 1),
                "next": round(float(xnext.get(pid, 0.0)), 1), "owned": pid in your_mult,
                "fixtures": fixtures(pid)}

    # -------------------------------------------------------- template
    template = []
    for pos, count in SQUAD_SHAPE.items():
        pool = [pid for pid in share if str(data.players.loc[pid, "pos"]) == pos]
        pool.sort(key=lambda pid: (-share[pid], -float(xh.get(pid, 0.0))))
        template.extend(describe(pid) for pid in pool[:count])
    missing = [row for row in template if not row["owned"]]

    # --------------------------------------------------------- threats
    threats = [pid for pid in share if pid not in your_mult and _available(data, pid)]
    threats.sort(key=lambda pid: -float(xh.get(pid, 0.0)) * share[pid])
    threats = [{**describe(pid), "swing": round(float(xh.get(pid, 0.0)) * share[pid], 1)}
               for pid in threats[:5]]

    # --------------------------------------------------------- moves
    club_count: dict[int, int] = {}
    for pid in owned:
        club = int(data.players.loc[pid, "team"])
        club_count[club] = club_count.get(club, 0) + 1

    def budget_for(out: int) -> float:
        return float(team.selling_price.get(out, data.players.loc[out, "price"])) + float(team.bank)

    def club_ok(inn: int, out: int) -> bool:
        club = int(data.players.loc[inn, "team"])
        out_club = int(data.players.loc[out, "team"])
        return club_count.get(club, 0) - (1 if out_club == club else 0) < 3

    # The same squad-level ranking as Schemes (what each move adds to your best XI
    # plus captain, discounted week by week), on expected points tilted by how many
    # rivals start each player. On Medium the tilt is zero, so the two pages agree.
    factor = pd.Series({int(pid): 1.0 + TILT[strategy] * (share.get(int(pid), 0.0) - 0.5)
                        for pid in proj.ev.index})
    tilted_ev = proj.ev[gws].mul(factor, axis=0) if gws else proj.ev.iloc[:, :0]
    pp = PlannerParams(allow_chips=False)
    apply_plan_mode(pp, "short", len(data.remaining_gws))
    try:
        ranked = rank_transfers(tilted_ev, data.players, owned, team.bank, team.free_transfers,
                                team.selling_price, pp, n=60)
    except Exception as exc:  # noqa: BLE001
        ranked = []
        notes.append(f"Strategy moves could not be ranked: {exc}")
    games = timing.deadline_games(data, offline=bool(getattr(client, "offline_dir", None)))
    moves = []
    for move in ranked:
        if move.net <= 0:
            break
        if float(xh.get(move.in_id, 0.0)) <= float(xh.get(move.out_id, 0.0)):
            continue  # cheap check before the exact one below
        weeks = move_weeks(data, proj, owned, move.out_id, move.in_id, gws)
        points = sum(w["gain"] for w in weeks)
        if points <= 0:
            # The tilt may favour a differential, but never one that costs you points.
            continue
        moves.append({"in": {**describe(int(move.in_id)), "run": fixture_run(data, proj, int(move.in_id), gws)},
                      "out": {**describe(int(move.out_id)), "run": fixture_run(data, proj, int(move.out_id), gws)},
                      "gain": round(float(move.net), 1), "hits": int(move.hits),
                      "points": round(points, 1),
                      "timing": timing.transfer_timing(data, int(move.out_id), int(move.in_id), games)})
        if len(moves) == 5:
            break

    # ---------------------------------------------------------- rivals
    yours = set(your_mult)
    your_next = sum(float(xnext.get(pid, 0.0)) * mult for pid, mult in your_mult.items())
    rival_rows = []
    for rival in sorted(nearest, key=lambda r: abs(r["gap"])):
        picks = squads[rival["id"]]
        theirs = {int(p["element"]) for p in picks}
        captain = next((int(p["element"]) for p in picks if p.get("is_captain")), None)
        starters = [(int(p["element"]), int(p.get("multiplier", 1))) for p in picks if int(p.get("multiplier", 1)) > 0]
        flagged = [describe(pid) for pid, _ in starters if not _available(data, pid)]
        only_theirs = sorted(theirs - yours, key=lambda pid: -float(xh.get(pid, 0.0)))[:3]
        only_yours = sorted(yours - theirs, key=lambda pid: -float(xh.get(pid, 0.0)))[:3]
        rival_rows.append({
            "id": rival["id"], "name": rival["name"], "manager": rival["manager"],
            "total": rival["total"], "gap": rival["gap"], "weight": round(rival["weight"], 2),
            "leagues": rival["leagues"], "chip": rival.get("chip"),
            "captain": data.name(captain) if captain is not None else None,
            "next": round(sum(float(xnext.get(pid, 0.0)) * mult for pid, mult in starters), 1),
            "flagged": flagged,
            "weeks": squad_weeks(data, proj, sorted(theirs), gws),
            "only_theirs": [describe(pid) for pid in only_theirs],
            "only_yours": [describe(pid) for pid in only_yours],
        })

    # ------------------------------------------------- captains, differentials
    cap_pool = {int(pid) for pid in sheet.lineup if str(data.players.loc[pid, "pos"]) != "GKP"}
    cap_pool |= {pid for pid in cap_share if pid in data.players.index}
    captaincy = []
    for pid in sorted(cap_pool, key=lambda pid: -float(xnext.get(pid, 0.0)))[:8]:
        captaincy.append({**_player_row(data, pid), "next": round(float(xnext.get(pid, 0.0)), 1),
                          "cap_share": round(cap_share.get(pid, 0.0), 3),
                          "start_share": round(share.get(pid, 0.0), 3), "owned": pid in your_mult,
                          "captain": pid == sheet.captain,
                          "edge": round(float(xnext.get(pid, 0.0)) * (1 - cap_share.get(pid, 0.0)), 1)})
    differentials = sorted(({**_player_row(data, pid), "owners": owners.get(pid, 0),
                             "xpts": round(float(xh.get(pid, 0.0)), 1)} for pid in owned),
                           key=lambda row: (row["owners"], -row["xpts"]))

    nemesis_block = None
    if nemesis:
        nemesis_block = build_nemesis(
            client, data, nemesis_id=int(nemesis), team_id=int(team_id), you_total=you_total,
            your_mult=your_mult, captain=sheet.captain, last_gw=last_gw, gws=gws, xh=xh, xnext=xnext,
            describe=describe, budget_for=budget_for, club_ok=club_ok,
            available=lambda pid: _available(data, pid), notes=notes)
        if nemesis_block is not None:
            nemesis_block["weeks"] = squad_weeks(data, proj, nemesis_block.pop("squad_ids"), gws)

    if not nearest and not nemesis_block:
        notes.append("No rival squads could be read. Check the league IDs.")
    return {
        "team": {"id": int(team_id), "name": team.name, "total": you_total,
                 "bank": round(float(team.bank), 1), "next": round(your_next, 1)},
        "leagues": leagues,
        "used": used_leagues,
        "strategy": strategy,
        "strategy_label": STRATEGY_LABELS[strategy],
        "gw": int(gw),
        "picks_gw": last_gw,
        "from_gw": int(gws[0]) if gws else int(gw),
        "to_gw": int(gws[-1]) if gws else int(gw),
        "rival_count": len(nearest),
        "your_weeks": squad_weeks(data, proj, owned, gws),
        "captaincy": captaincy,
        "differentials": differentials,
        "gap_scale": GAP_SCALE,
        "template": template,
        "missing": missing,
        "threats": threats,
        "moves": moves,
        "rivals": rival_rows,
        "nemesis": nemesis_block,
        "notes": notes,
    }
