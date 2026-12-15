"""This week's team sheet for the local page.

The lineup, captain and vice are the squad you already own. The transfer
watchlist is the best single moves, ranked, and none of them are applied.
Injury text,
playing chance and return dates come from the FPL feed, using the same
return-date parser as the projections.
"""
from __future__ import annotations

import pandas as pd

from .api import FPLClient
from . import shotmaps, timing
from .channels import _display_team, _side_text, build_outlooks, week_board
from .config import CHIP_NAMES, PlannerParams, apply_plan_mode
from .data import GameData, load_game_data
from .horizon import build_horizon, fixture_run, horizon_gws, move_weeks
from .matchups import opponents_for, started_last_match
from .minutes_watch import minutes_flags
from .override import apply_override, override_summary
from .optimizer import rank_transfers
from .projections import _return_date, fetch_histories, project, quick_candidates
from .rating import rate_team
from .report import _fixture_for, week_sheet
from .roles import effective_role, load_roles
from .squad import ManagerTeam, load_manager_team
from .transfer_plans import squad_rows

_STATUS = {
    "a": "Available",
    "d": "Doubtful",
    "i": "Injured",
    "s": "Suspended",
    "u": "Unavailable",
    "n": "Unavailable",
}


def injury_record(news: str, status: str, chance, ref: pd.Timestamp) -> dict | None:
    """A squad player's FPL news, or None when nothing is flagged."""
    status = status or "a"
    if chance is None or (isinstance(chance, float) and pd.isna(chance)):
        chance_i = None
    else:
        chance_i = int(chance)
    news = (news or "").strip()
    if status == "a" and chance_i in (None, 100) and not news:
        return None
    back = _return_date(news, ref)
    if back is not None:
        when = f"{int(back.day)} {back.strftime('%b')}"
        kind = "Suspended until" if status == "s" or "suspended" in news.lower() else "Expected back"
        when_label = f"{kind} {when}"
    elif "unknown" in news.lower():
        when_label = "Unknown return date"
    else:
        when_label = None
    label = _STATUS.get(status, status)
    bits = [label]
    if chance_i is not None:
        bits.append(f"{chance_i}% chance of playing")
    if when_label:
        bits.append(when_label)
    card = when_label or (f"{chance_i}% chance" if chance_i is not None and chance_i < 100 else label)
    return {
        "status": status,
        "label": label,
        "chance": chance_i,
        "news": news,
        "return": when_label,
        "summary": " · ".join(bits),
        "card": card,
    }


def _ref(data: GameData) -> pd.Timestamp:
    ref = data.deadline(data.next_gw)
    if ref is None or pd.isna(ref):
        return pd.Timestamp.now(tz="UTC")
    return ref


def _booked_role(roles: dict, data: GameData, pid: int) -> str | None:
    """A role you set, when the saved name still matches this player."""
    book = (roles.get("players") or {}).get(str(int(pid)))
    if not book or book.get("web_name") != str(data.players.loc[pid, "web_name"]):
        return None
    role = effective_role(book)
    return role or None


def _specific_role(roles: dict, data: GameData, pid: int) -> str | None:
    """A role more specific than the FPL position, for the player card."""
    role = _booked_role(roles, data, pid)
    if not role:
        return None
    pos = str(data.players.loc[pid, "pos"])
    if role == pos or (role == "GK" and pos == "GKP"):
        return None
    return role


def _facing_role(roles: dict, data: GameData, pid: int) -> str:
    return _booked_role(roles, data, pid) or str(data.players.loc[pid, "pos"])


def _short(data: GameData, team_id: int) -> str:
    if "short_name" in data.teams.columns and team_id in data.teams.index:
        return str(data.teams.loc[team_id, "short_name"])
    return str(team_id)


def _history_ids(data: GameData, owned: list[int], gw: int, history_top: int) -> list[int]:
    """Squad, transfer candidates, and likely starters on the clubs you face."""
    ids = {int(pid) for pid in owned}
    if history_top:
        ids |= {int(pid) for pid in quick_candidates(data, history_top)}
    clubs = {int(data.players.loc[pid, "team"]) for pid in owned}
    fx = data.fixtures[data.fixtures["event"] == gw]
    opponents = set()
    for _, fixture in fx.iterrows():
        home, away = int(fixture["team_h"]), int(fixture["team_a"])
        if home in clubs:
            opponents.add(away)
        if away in clubs:
            opponents.add(home)
    for club in opponents:
        roster = data.players[data.players["team"] == club]
        if "minutes" in roster.columns:
            roster = roster.sort_values("minutes", ascending=False)
        ids.update(int(pid) for pid in roster.head(14).index)
    return sorted(ids)


def _player(data: GameData, proj, pid: int, gw: int, ref: pd.Timestamp, roles: dict | None = None) -> dict:
    row = data.players.loc[pid]
    short = data.teams.loc[row["team"], "short_name"] if "short_name" in data.teams.columns else str(row["team"])
    try:
        xpts = float(proj.ev.at[pid, gw])
    except (KeyError, TypeError, ValueError):
        xpts = 0.0
    minutes = None
    try:
        raw = float(proj.xmins.at[pid, gw])
        if not pd.isna(raw):
            minutes = int(round(raw))
    except (KeyError, TypeError, ValueError):
        minutes = None
    note = injury_record(str(row.get("news") or ""), str(row.get("status") or "a"),
                         row.get("chance_of_playing_next_round"), ref)
    return {
        "id": int(pid),
        "name": str(row["web_name"]),
        "team": str(short),
        "pos": str(row["pos"]),
        "price": round(float(row["price"]), 1),
        "xpts": round(xpts, 1),
        "minutes": minutes,
        "fixture": _fixture_for(data, proj, int(pid), gw),
        "availability": note,
        "role": _specific_role(roles or {}, data, int(pid)),
    }


def _watch(data, proj, ranked, team: ManagerTeam, gw: int, horizon: list[int] | None = None,
           flags: dict | None = None, games: dict | None = None) -> dict:
    moves = []
    for move in ranked:
        inn = data.players.loc[move.in_id]
        short = data.teams.loc[inn["team"], "short_name"] if "short_name" in data.teams.columns else ""
        moves.append({
            "rank": move.rank,
            "out": data.name(move.out_id),
            "out_id": int(move.out_id),
            "in": data.name(move.in_id),
            "in_id": int(move.in_id),
            "in_team": str(short),
            "in_pos": str(inn["pos"]),
            "in_price": round(float(inn["price"]), 1),
            "this": round(move.this_week, 1),
            "later": round(move.later, 1),
            "net": round(move.net, 1),
            "hits": move.hits,
            "fixture": _fixture_for(data, proj, move.in_id, gw),
            "weeks": move_weeks(data, proj, team.players, move.out_id, move.in_id, horizon or [gw]),
            "minutes_flag": (flags or {}).get(int(move.in_id)),
            "timing": timing.transfer_timing(data, int(move.out_id), int(move.in_id), games),
            "out_fixtures": fixture_run(data, proj, int(move.out_id), horizon or [gw]),
            "in_fixtures": fixture_run(data, proj, int(move.in_id), horizon or [gw]),
        })
    return {
        "moves": moves,
        "hits": moves[0]["hits"] if moves else 0,
        "free_transfers": team.free_transfers,
        "bank": round(float(team.bank), 1),
        "note": None,
    }


def _chips(team: ManagerTeam, gw: int) -> list[dict]:
    held = []
    for chip, start, stop in team.chips_available:
        held.append({
            "id": chip,
            "name": CHIP_NAMES.get(chip, chip),
            "from": int(start),
            "to": int(stop),
            "open": int(start) <= int(gw) <= int(stop),
        })
    return held


def _rating(data: GameData, proj, team: ManagerTeam) -> dict:
    gws = list(data.remaining_gws)[:5]
    if not gws:
        return {"note": "No gameweeks left to rate."}
    try:
        rating = rate_team(proj.ev[gws], data.players, team.players, team.bank,
                           team.selling_price, time_limit=5.0)
    except Exception as exc:  # noqa: BLE001
        return {"note": str(exc)}
    leaks = []
    for leak in rating.leaks:
        inn = data.players.loc[leak.in_id]
        leaks.append({
            "out": data.name(leak.out_id),
            "in": data.name(leak.in_id),
            "in_team": _short(data, int(inn["team"])),
            "in_pos": str(inn["pos"]),
            "in_price": round(float(inn["price"]), 1),
            "gain": round(float(leak.gain), 1),
        })
    return {
        "rating": rating.rating,
        "xpts": rating.xpts,
        "ceiling": rating.ceiling,
        "squad_value": rating.squad_value,
        "from": int(rating.weeks[0].gw),
        "to": int(rating.weeks[-1].gw),
        "weights": list(rating.weights),
        "weeks": [{
            "gw": week.gw,
            "rating": week.rating,
            "xpts": week.xpts,
            "ceiling": week.ceiling,
            "captain": data.name(week.captain),
        } for week in rating.weeks],
        "leaks": leaks,
        "note": None,
    }


def _outlook_row(summary: dict, outlook) -> dict:
    return {
        "name": outlook.name,
        "team": outlook.team,
        "pos": outlook.pos,
        "price": round(float(outlook.price), 1),
        "shoots": _side_text(outlook.sides),
        "open_weeks": outlook.open_weeks,
        "total": round(float(outlook.total), 1),
        "weeks": [{
            "gw": week.gw,
            "opponent": _display_team(week.opponent, summary),
            "venue": week.venue,
            "channel": week.channel,
            "conceded": round(float(week.conceded), 1),
            "open": bool(week.open),
        } for week in outlook.weeks],
    }


def _channels(data: GameData, owned: list[int], gw: int, summary: dict | None) -> dict | None:
    """Your shot sides and the transfer targets over the next three gameweeks."""
    if not summary:
        return None
    gws = [g for g in data.remaining_gws if int(g) >= int(gw)][:3]
    if not gws:
        return None
    squad, targets, typical = build_outlooks(data, summary, owned, gws)
    return {
        "from": summary.get("from"),
        "to": summary.get("to"),
        "typical": round(float(typical), 1),
        "from_gw": int(gws[0]),
        "to_gw": int(gws[-1]),
        "squad": [_outlook_row(summary, outlook) for outlook in squad],
        "targets": [_outlook_row(summary, outlook) for outlook in targets],
    }


def _team_fixtures(data: GameData, team_id: int, gw: int) -> list[tuple[int, str]]:
    fx = data.fixtures
    block = fx[(fx["event"] == gw) & ((fx["team_h"] == team_id) | (fx["team_a"] == team_id))]
    if "kickoff_time" in block.columns:
        block = block.sort_values("kickoff_time")
    rows = []
    for _, fixture in block.iterrows():
        home = int(fixture["team_h"]) == int(team_id)
        opponent = int(fixture["team_a"] if home else fixture["team_h"])
        rows.append((opponent, "H" if home else "A"))
    return rows


def _faces(data: GameData, histories: dict, owned: list[int], gw: int, roles: dict) -> list[dict]:
    """Who each owned player meets among the other side's previous starters."""
    rows = []
    for pid in owned:
        role = _facing_role(roles, data, int(pid))
        if role in ("GK", "GKP"):
            continue
        team_id = int(data.players.loc[pid, "team"])
        fixtures = _team_fixtures(data, team_id, gw)
        if not fixtures:
            continue
        for opponent, venue in fixtures:
            starters = started_last_match(data.players, data.fixtures, histories, opponent)
            opposition = [(spid, _facing_role(roles, data, spid)) for spid in starters]
            faced = opponents_for(role, opposition)
            rows.append({
                "name": data.name(pid),
                "role": role,
                "opponent": _short(data, opponent),
                "venue": venue,
                "recorded": bool(starters),
                "faces": [{"name": data.name(spid), "role": opp_role} for spid, opp_role in faced],
            })
    return rows


def _blank_board() -> dict:
    return {"attack": {"best": [], "worst": []}, "defense": {"best": [], "worst": []}}


def _matchups(data: GameData, owned: list[int], gw: int, ratings=None, roles: dict | None = None,
              summary: dict | None = None) -> dict:
    if not summary:
        return {"typical": None, "from": None, "to": None,
                "owned": _blank_board(), "league": _blank_board()}
    return week_board(data, summary, owned, gw, ratings=ratings, roles=roles)


def build_week(client: FPLClient, team_id: int, *, history_top: int = 150,
               mode: str = "short", time_limit: float = 45.0, ctx=None, keep: dict | None = None,
               override: dict | None = None) -> dict:
    """This week's sheet, plus the squad rating, chips, flanks, and who you face.

    ``ctx`` is a prebuilt GameContext; with it, nothing league-wide is fetched or refitted.
    ``keep``, when given, is filled with the data, projections and team used, so the
    chips and transfer-plan pages can reuse them.
    ``override`` is your correction to the public squad (see ``override.py``).
    """
    data = ctx.data if ctx is not None else load_game_data(client)
    public = load_manager_team(client, data, int(team_id))
    team = apply_override(public, data, override)
    roles = load_roles()
    shots = shotmaps.current_summary(data, refresh=not getattr(client, "offline_dir", None))
    gw = data.next_gw
    if ctx is not None:
        histories, proj = ctx.histories, ctx.proj
    else:
        hist_ids = _history_ids(data, team.players, gw, history_top)
        histories = fetch_histories(client, data, hist_ids) if hist_ids else {}
        proj = project(data, histories=histories)
    ref = _ref(data)
    sheet = week_sheet(data, proj, team.players, gw)
    by_pos = {"GKP": [], "DEF": [], "MID": [], "FWD": []}
    cards = {}
    for pid in sheet.lineup:
        card = _player(data, proj, pid, gw, ref, roles)
        if pid == sheet.captain:
            card["armband"] = "C"
        elif pid == sheet.vice:
            card["armband"] = "V"
        else:
            card["armband"] = None
        cards[pid] = card
        by_pos[card["pos"]].append(card)
    bench = []
    for i, pid in enumerate(sheet.bench):
        card = _player(data, proj, pid, gw, ref, roles)
        card["slot"] = "GK" if i == 0 else str(i)
        bench.append(card)
        cards[pid] = card
    covers = []
    for starter, sub in sheet.covers.items():
        covers.append({
            "starter": data.name(starter),
            "sub": data.name(sub) if sub is not None else None,
        })
    injuries = []
    for pid in team.players:
        card = cards.get(pid) or _player(data, proj, pid, gw, ref, roles)
        if card["availability"]:
            injuries.append({"name": card["name"], "team": card["team"], "pos": card["pos"],
                             **card["availability"]})
    pp = PlannerParams(allow_chips=False)
    apply_plan_mode(pp, mode, len(data.remaining_gws))
    pp.time_limit = time_limit
    gws = list(data.remaining_gws)[:pp.horizon]
    try:
        ranked = rank_transfers(proj.ev[gws], data.players, team.players, team.bank,
                                team.free_transfers, team.selling_price, pp)
        in_ids = [int(m.in_id) for m in ranked]
        flags = minutes_flags(data, histories, list(team.players) + in_ids)
        games = timing.deadline_games(data, offline=bool(getattr(client, "offline_dir", None)))
        watch = _watch(data, proj, ranked, team, gw, horizon_gws(data, proj), flags, games)
    except Exception as exc:  # noqa: BLE001
        flags = minutes_flags(data, histories, team.players)
        watch = {"moves": [], "hits": 0,
                 "free_transfers": team.free_transfers, "bank": round(float(team.bank), 1),
                 "note": str(exc)}
    rating = _rating(data, proj, team)
    horizon = build_horizon(data, proj, team.players, sheet.lineup, sheet.bench, horizon_gws(data, proj),
                            rating=rating)
    target_ids = [int(t["id"]) for t in horizon.get("targets", [])]
    flags.update(minutes_flags(data, histories, target_ids))
    for card in cards.values():
        card["minutes_flag"] = flags.get(int(card["id"]))
    squad_ids = set(int(p) for p in team.players)
    minutes_watch = {
        "squad": [flags[pid] for pid in team.players if pid in flags],
        "targets": [flag for pid, flag in flags.items() if pid not in squad_ids],
    }
    deadline = data.deadline(gw)
    order = list(sheet.lineup) + list(sheet.bench)
    if keep is not None:
        keep.update(data=data, proj=proj, team=team, histories=histories)
    built_at = getattr(ctx, "built_at", "") if ctx is not None else ""
    return {
        "data": {"gw": gw, "picks_gw": team.gw, "built_at": built_at or None,
                 "checked_at": pd.Timestamp.now(tz="UTC").floor("s").isoformat()},
        "squad": squad_rows(data, proj, team),
        "team": {"id": int(team_id), "name": team.name, "bank": round(float(team.bank), 1),
                 "free_transfers": team.free_transfers, "chips": _chips(team, gw)},
        "gw": gw,
        "deadline": None if deadline is None or pd.isna(deadline) else deadline.isoformat(),
        "formation": sheet.formation,
        "xpts": round(float(sheet.xpts), 1),
        "rows": [by_pos["GKP"], by_pos["DEF"], by_pos["MID"], by_pos["FWD"]],
        "bench": bench,
        "covers": covers,
        "transfers": watch,
        "injuries": injuries,
        "rating": rating,
        "horizon": horizon,
        "matchups": _matchups(data, team.players, gw, proj.ratings, roles, shots),
        "channels": _channels(data, team.players, gw, shots),
        "shots": shotmaps.status(),
        "faces": _faces(data, histories, order, gw, roles),
        "minutes_watch": minutes_watch,
        "override": override_summary(team, public, override, data),
        "notes": list(team.notes),
    }
