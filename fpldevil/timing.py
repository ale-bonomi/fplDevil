"""When to make a transfer: early, before a price rise, or late, after a midweek game.

Two signals decide it:

* **Price.** FPL's own data carries each player's progress toward his next
  price change (``price_change_percent``: +100 is a £0.1m rise, −100 a fall)
  and where that progress is heading over the next few updates
  (``price_change_projections``). A player close to a rise and still climbing
  is worth buying early; a player you are selling who is close to a fall is
  worth selling early.
* **Midweek games.** FPL's fixtures only hold league games. Cup and European
  games before the deadline come from ESPN's public scoreboard. A player whose
  club plays one can get injured or rested in it, so buying him after that
  game is safer, even if it costs a price rise.

A midweek game outranks a price rise: £0.1m matters less than buying a player
who then misses the gameweek.
"""
from __future__ import annotations

import re
import time

import pandas as pd

from .data import GameData

RISE_AT = 70.0       # progress (%) from which a climbing player counts as rising soon
FALL_AT = -70.0
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard"
COMPETITIONS = {
    "uefa.champions": "Champions League",
    "uefa.europa": "Europa League",
    "uefa.europa.conf": "Conference League",
    "eng.fa": "FA Cup",
    "eng.league_cup": "League Cup",
}
CACHE_SECONDS = 3 * 3600
# FPL club names that ESPN spells differently.
ALIASES = {
    "man city": "manchester city",
    "man utd": "manchester united",
    "spurs": "tottenham hotspur",
    "nottm forest": "nottingham forest",
    "newcastle": "newcastle united",
    "leeds": "leeds united",
    "brighton": "brighton hove albion",
    "west ham": "west ham united",
    "wolves": "wolverhampton wanderers",
    "sheffield utd": "sheffield united",
    "luton": "luton town",
    "ipswich": "ipswich town",
    "leicester": "leicester city",
    "norwich": "norwich city",
    "hull": "hull city",
    "coventry": "coventry city",
    "stoke": "stoke city",
    "cardiff": "cardiff city",
    "swansea": "swansea city",
    "west brom": "west bromwich albion",
    "qpr": "queens park rangers",
}

_cache: dict[tuple, tuple[float, list[dict]]] = {}


def _norm(name: str) -> str:
    s = re.sub(r"[^a-z ]", "", str(name).lower().replace("&", " ").replace("'", ""))
    s = re.sub(r"\b(afc|fc)\b", "", s)
    return " ".join(s.split())


def _club_ids(data: GameData) -> dict[str, int]:
    ids = {}
    for tid, row in data.teams.iterrows():
        name = _norm(row.get("name", ""))
        ids[name] = int(tid)
        ids[ALIASES.get(name, name)] = int(tid)
    return ids


def _fetch_month(league: str, month: str) -> list[dict]:
    import requests

    r = requests.get(ESPN.format(league=league), params={"dates": month}, timeout=10,
                     headers={"User-Agent": "fpldevil"})
    r.raise_for_status()
    out = []
    for event in r.json().get("events") or []:
        comp = (event.get("competitions") or [{}])[0]
        teams = [c.get("team") or {} for c in comp.get("competitors") or []]
        out.append({"date": event.get("date"), "league": league,
                    "state": ((event.get("status") or {}).get("type") or {}).get("state"),
                    "teams": [[t.get("displayName"), t.get("shortDisplayName"), t.get("location")]
                              for t in teams]})
    return out


def cup_games(data: GameData, start: pd.Timestamp, end: pd.Timestamp) -> dict | None:
    """Cup and European games between ``start`` and ``end``, by FPL club id.

    Returns ``{club_id: [{"date", "competition", "opponent"}]}``, or ``None``
    when the scoreboard could not be read (so callers can say they don't know).
    """
    if end <= start:
        return {}
    months = sorted({ts.strftime("%Y%m") for ts in (start, end)})
    clubs = _club_ids(data)
    games: dict[int, list[dict]] = {}
    try:
        events = []
        for league in COMPETITIONS:
            for month in months:
                key = (league, month)
                hit = _cache.get(key)
                if hit is None or time.time() - hit[0] > CACHE_SECONDS:
                    hit = (time.time(), _fetch_month(league, month))
                    _cache[key] = hit
                events.extend(hit[1])
    except Exception:  # noqa: BLE001
        return None
    for ev in events:
        when = pd.to_datetime(ev["date"], utc=True, errors="coerce")
        if when is None or pd.isna(when) or not (start <= when < end) or ev.get("state") == "post":
            continue
        ids = []
        for names in ev["teams"]:
            ids.append(next((clubs[_norm(n)] for n in names if n and _norm(n) in clubs), None))
        for i, club in enumerate(ids):
            if club is None:
                continue
            other = ev["teams"][1 - i] if len(ev["teams"]) == 2 else [None]
            games.setdefault(club, []).append({
                "date": when.isoformat(), "competition": COMPETITIONS[ev["league"]],
                "opponent": other[1] or other[0] or "",
            })
    for rows in games.values():
        rows.sort(key=lambda g: g["date"])
    return games


def price_outlook(data: GameData, pid: int) -> dict | None:
    """``{"direction": "rise"|"fall", "progress": %, "soon": bool}`` or None when steady."""
    row = data.players.loc[pid]
    try:
        progress = float(row.get("price_change_percent"))
    except (TypeError, ValueError):
        return None
    if pd.isna(progress):
        return None
    ahead = []
    for step in row.get("price_change_projections") or []:
        try:
            ahead.append(float(step.get("projected_percent")))
        except (TypeError, ValueError, AttributeError):
            pass
    latest = ahead[-1] if ahead else progress
    locked = row.get("price_change_locked_until")
    if isinstance(locked, str) and locked:
        until = pd.to_datetime(locked, utc=True, errors="coerce")
        if until is not None and not pd.isna(until) and until > pd.Timestamp.now(tz="UTC"):
            return None
    if progress >= RISE_AT and latest >= progress - 1:
        return {"direction": "rise", "progress": round(progress), "soon": max([progress, *ahead]) >= 100}
    if progress <= FALL_AT and latest <= progress + 1:
        return {"direction": "fall", "progress": round(progress), "soon": min([progress, *ahead]) <= -100}
    return None


def _day(iso: str) -> str:
    return pd.to_datetime(iso, utc=True).strftime("%a %d %b").replace(" 0", " ")


def transfer_timing(data: GameData, out_id: int, in_id: int, games: dict | None) -> dict:
    """Advice for one move: ``{"when": "early"|"late"|"any", "tag", "text"}``."""
    in_name, out_name = data.name(in_id), data.name(out_id)
    rise = price_outlook(data, in_id)
    rise = rise if rise and rise["direction"] == "rise" else None
    fall = price_outlook(data, out_id)
    fall = fall if fall and fall["direction"] == "fall" else None
    club = int(data.players.loc[in_id, "team"])
    midweek = (games or {}).get(club) or []
    if midweek:
        g = midweek[-1]
        club_name = str(data.teams.loc[club, "name"]) if "name" in data.teams.columns else "His club"
        text = (f"Wait: {club_name} play {g['opponent']} in the {g['competition']} on {_day(g['date'])}. "
                f"Buy {in_name} after that game, once you know he came through it fit.")
        if rise:
            text += f" His price is {rise['progress']}% of the way to a rise, so you may pay £0.1m more."
        return {"when": "late", "tag": "wait for midweek", "text": text}
    if rise:
        text = (f"Move early: {in_name} is {rise['progress']}% of the way to a £0.1m price rise"
                f"{' and likely to get there before the deadline' if rise['soon'] else ''}.")
        return {"when": "early", "tag": "buy early", "text": text}
    if fall:
        text = (f"Move early: {out_name} is {-fall['progress']}% of the way to a £0.1m price drop, "
                f"so selling now keeps his value.")
        return {"when": "early", "tag": "sell early", "text": text}
    text = "No rush: no price change due, so wait for the team news before the deadline."
    if games is None:
        text += " Cup and European fixtures couldn't be checked."
    return {"when": "any", "tag": "no rush", "text": text}


def deadline_games(data: GameData, offline: bool = False) -> dict | None:
    """Cup and European games from now until this gameweek's deadline."""
    if offline:
        return None
    deadline = data.deadline(data.next_gw)
    if deadline is None or pd.isna(deadline):
        return None
    deadline = pd.Timestamp(deadline)
    deadline = deadline.tz_convert("UTC") if deadline.tzinfo else deadline.tz_localize("UTC")
    return cup_games(data, pd.Timestamp.now(tz="UTC"), deadline)
