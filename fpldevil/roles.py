"""Every FPL player, with a specific role you can set.

The FPL feed only knows goalkeeper, defender, midfielder and forward. The role
is the more specific job: right back, left centre-back, defensive midfielder,
right mid, and so on. Names and clubs are refreshed from FPL. A role you have
already set is kept.

fplDevil ships a roster in ``resources/player_roles.json``. Your own changes
(``roles set``, ``roles sync``, ``roles import``) are saved to
``~/.fpldevil/roles.json``, only the rows that differ from the shipped roster,
so upgrading fplDevil keeps them and still brings in its newer roster.
"""
from __future__ import annotations

import json
import unicodedata
from collections import defaultdict
from pathlib import Path

import pandas as pd

from .config import POSITIONS
from . import state

BUNDLED_PATH = Path(__file__).resolve().parent / "resources" / "player_roles.json"
DEFAULT_PATH = BUNDLED_PATH   # kept for older imports; the bundled roster is read-only


def user_path() -> Path:
    """Where your own role changes are saved."""
    return state.home() / "roles.json"

ROLES = {
    "gk": "GK", "goalkeeper": "GK",
    "rb": "RB", "right back": "RB",
    "rcb": "RCB", "right center back": "RCB", "right centre back": "RCB", "right centerback": "RCB",
    "cb": "CB", "center back": "CB", "centre back": "CB", "centerback": "CB",
    "lcb": "LCB", "left center back": "LCB", "left centre back": "LCB", "left centerback": "LCB",
    "lb": "LB", "left back": "LB",
    "rwb": "RWB", "right wing back": "RWB", "right wingback": "RWB",
    "lwb": "LWB", "left wing back": "LWB", "left wingback": "LWB",
    "dm": "DM", "defensive midfielder": "DM", "defensive mid": "DM",
    "cm": "CM", "central midfielder": "CM", "center mid": "CM", "centre mid": "CM",
    "am": "AM", "attacking midfielder": "AM", "attacking mid": "AM",
    "rm": "RM", "right mid": "RM", "right midfielder": "RM",
    "lm": "LM", "left mid": "LM", "left midfielder": "LM",
    "rw": "RW", "right winger": "RW", "right wing": "RW",
    "lw": "LW", "left winger": "LW", "left wing": "LW",
    "st": "ST", "striker": "ST",
    "cf": "CF", "center forward": "CF", "centre forward": "CF",
}


def effective_role(row: dict) -> str:
    """Specific role, or the FPL position when none has been set."""
    return row.get("role") or row.get("fpl_pos") or ""


def normalise_role(text: str) -> str:
    key = " ".join(text.strip().lower().split())
    if key not in ROLES:
        known = ", ".join(sorted(set(ROLES.values())))
        raise ValueError(f"Unknown role {text!r}. Use one of: {known}.")
    return ROLES[key]


def _read(path: Path) -> dict:
    if not path.exists():
        return {"players": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("players", {})
    return data


def load_roles(path: Path | str | None = None) -> dict:
    """The roster. With no path: the shipped roster with your saved changes on top."""
    if path is not None:
        return _read(Path(path))
    data = _read(BUNDLED_PATH)
    mine = _read(user_path())["players"]
    for pid, row in mine.items():
        base = data["players"].get(pid, {})
        merged = {**base, **row}
        if not row.get("role"):
            merged["role"] = base.get("role")
        data["players"][pid] = merged
    return data


def save_roles(data: dict, path: Path | str | None = None) -> None:
    """Write the roster. With no path, only rows that differ from the shipped roster are saved."""
    if path is None:
        bundled = _read(BUNDLED_PATH)["players"]
        changed = {pid: row for pid, row in data["players"].items() if bundled.get(pid) != row}
        data = {"players": changed}
        path = user_path()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def sync_players(players: pd.DataFrame, teams: pd.DataFrame, path: Path | str | None = None) -> tuple[int, int]:
    """Refresh names and clubs from FPL. Returns (added, kept_roles)."""
    data = load_roles(path)
    book = data["players"]
    short = teams["short_name"] if "short_name" in teams.columns else None
    added = kept = 0
    for pid, row in players.iterrows():
        key = str(int(pid))
        team_id = row["team"]
        if short is not None and team_id in short.index:
            club = str(short.loc[team_id])
        else:
            club = str(team_id)
        first = str(row["first_name"]) if "first_name" in players.columns and pd.notna(row["first_name"]) else ""
        second = str(row["second_name"]) if "second_name" in players.columns and pd.notna(row["second_name"]) else ""
        name = f"{first} {second}".strip() or str(row["web_name"])
        prev = book.get(key, {})
        if key not in book:
            added += 1
        if prev.get("role"):
            kept += 1
        book[key] = {
            "name": name,
            "web_name": str(row["web_name"]),
            "team": club,
            "fpl_pos": str(row["pos"]) if "pos" in players.columns else POSITIONS.get(int(row["element_type"]), ""),
            "role": prev.get("role"),
        }
    save_roles(data, path)
    return added, kept


CLUB_TO_FPL = {
    "AFC Bournemouth": "BOU", "Arsenal": "ARS", "Aston Villa": "AVL", "Brentford": "BRE",
    "Brighton & Hove Albion": "BHA", "Chelsea": "CHE", "Coventry City": "COV",
    "Crystal Palace": "CRY", "Everton": "EVE", "Fulham": "FUL", "Hull City": "HUL",
    "Ipswich Town": "IPS", "Leeds United": "LEE", "Liverpool": "LIV", "Manchester City": "MCI",
    "Manchester United": "MUN", "Newcastle United": "NEW", "Nottingham Forest": "NFO",
    "Sunderland": "SUN", "Tottenham Hotspur": "TOT",
}


def _fold(text: str) -> str:
    text = text.replace("ı", "i").replace("İ", "i").replace("ø", "o").replace("Ø", "o")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    for ch in "-'’.`":
        text = text.replace(ch, " ")
    return " ".join(text.lower().split())


def _match_one(name: str, club: str, by_team: dict) -> tuple[str, dict] | None:
    folded = _fold(name)
    tokens = folded.split()
    last = tokens[-1]
    cands = by_team.get(CLUB_TO_FPL.get(club, club), [])
    exact = [c for c in cands if c[2] == folded or c[3] == folded]
    if len({c[0] for c in exact}) == 1:
        return exact[0][0], exact[0][1]
    subset = [c for c in cands if all(t in c[2].split() for t in tokens)]
    if len({c[0] for c in subset}) == 1:
        return subset[0][0], subset[0][1]
    last_hits = [c for c in cands if c[2].split()[-1] == last or c[3].replace(".", "").split()[-1] == last]
    ids = {c[0]: c for c in last_hits}
    if len(ids) == 1:
        only = next(iter(ids.values()))
        return only[0], only[1]
    return None


def import_squad_positions(source: Path | str, path: Path | str | None = None) -> tuple[int, list[str]]:
    """Copy specific roles from a squad list onto the FPL roster. Unmatched names are returned."""
    incoming = json.loads(Path(source).read_text())
    data = load_roles(path)
    by_team = defaultdict(list)
    for pid, row in data["players"].items():
        by_team[row["team"]].append((pid, row, _fold(row["name"]), _fold(row["web_name"])))
    unmatched = []
    applied = 0
    for player in incoming["players"]:
        role = normalise_role(player["position"])
        hit = _match_one(player["name"], player["club"], by_team)
        if hit is None:
            unmatched.append(f"{player['name']} ({player['club']}) {role}")
            continue
        pid, row = hit
        row["role"] = role
        data["players"][pid] = row
        applied += 1
    save_roles(data, path)
    return applied, unmatched


def find_players(data: dict, query: str) -> list[tuple[str, dict]]:
    if str(query).isdigit() and str(query) in data["players"]:
        return [(str(query), data["players"][str(query)])]
    q = query.strip().lower()
    hits = []
    for pid, row in data["players"].items():
        names = {row["web_name"].lower(), row["name"].lower()}
        if q in names:
            hits.append((pid, row))
    return hits


def set_role(query: str, role: str, path: Path | str | None = None) -> tuple[str, dict]:
    data = load_roles(path)
    hits = find_players(data, query)
    if not hits:
        raise ValueError(f"No player named {query!r}. Run 'fpldevil roles sync' if the list is empty.")
    if len(hits) > 1:
        listed = ", ".join(f"{row['name']} ({row['team']}, id {pid})" for pid, row in hits)
        raise ValueError(f"{query!r} matches more than one player: {listed}. Use the id.")
    pid, row = hits[0]
    row["role"] = normalise_role(role)
    data["players"][pid] = row
    save_roles(data, path)
    return pid, row


def format_roles(data: dict, only_unset: bool = False, role: str | None = None) -> str:
    rows = []
    for pid, row in data["players"].items():
        if only_unset and row.get("role"):
            continue
        if role and row.get("role") != normalise_role(role):
            continue
        rows.append(row)
    rows.sort(key=lambda r: (r["team"], r["fpl_pos"], r["web_name"]))
    if not rows:
        return "No players."
    lines = [f"{r['web_name']:<18} {r['team']:<6} {r['fpl_pos']:<4} {effective_role(r)}" for r in rows]
    unset = sum(1 for r in data["players"].values() if not r.get("role"))
    lines.append(f"{len(data['players'])} players, {unset} without a specific role")
    return "\n".join(lines)
