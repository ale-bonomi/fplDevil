"""Shot maps from StrikerAPI, fetched with your own key and kept on your computer.

StrikerAPI's terms let you store its data and derive values from it, but not pass
the data on as a file or dataset. So fplDevil ships no shot data. Each user fetches
their own with a free StrikerAPI key (500 credits a month) and the shots are kept in
``~/.fpldevil/shots/``. The summary the channels code reads is rebuilt from them.

Cost: a shot map is 10 credits and a list of games is 2. The first fetch asks for
each club's season so far, one call per club (about 200 credits). After that only
matches finished since the last fetch are asked for, about 10 a gameweek.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

import requests

from . import state

API = "https://mcp.strikerapi.com/v1/"
KEY_ENV = "STRIKERAPI_API_KEY"
SIGNUP_URL = "https://strikerapi.com/signup"
SOURCE = "StrikerAPI shot maps"
SEASON = 2026                    # the year the season starts, as StrikerAPI counts it
SHOT_MAP_CREDITS = 10
LIST_GAMES_CREDITS = 2
PLAYER_MIN_XG = 0.8              # players below this many xG are left out of the summary
LEFT_MAX, RIGHT_MIN = 0.45, 0.55  # the posts, across the goal

# FPL short names that differ from StrikerAPI's club codes.
TO_SHOT_TEAM = {"MCI": "MNC", "MUN": "MAN"}

AXIS = {
    "x": "distance from the goal being attacked, penalty spot 0.23, both halves",
    "y": "across that goal, 0.5 is centre",
    "bins": "goal width: y<0.45 shooter left, y>0.55 shooter right, else in line with the goal "
            "(the posts sit near 0.45 and 0.55)",
    "conceded": "shooter left is the conceding right back; shooter right is the conceding left back",
}


def _root(home: Path | str | None) -> Path:
    return Path(home) if home else state.home()


class StrikerError(RuntimeError):
    """StrikerAPI refused or failed a call. The message never contains the key."""


def shot_team(short_name: str) -> str:
    return TO_SHOT_TEAM.get(short_name, short_name)


def season_label(season: int = SEASON) -> str:
    return f"{season}-{(season + 1) % 100:02d}"


# ---------------------------------------------------------------- the key

def key_path(home: Path | str | None = None) -> Path:
    return _root(home) / "strikerapi.key"


def read_key(home: Path | str | None = None) -> str | None:
    """The StrikerAPI key: STRIKERAPI_API_KEY if set, else the one saved by `fpldevil shots setup`."""
    env = (os.environ.get(KEY_ENV) or "").strip()
    if env:
        return env
    try:
        saved = key_path(home).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return saved or None


def save_key(key: str, home: Path | str | None = None) -> Path:
    """Save the key where only you can read it."""
    key = key.strip()
    if not key:
        raise ValueError("The key is empty.")
    path = key_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key + "\n")
    os.chmod(path, 0o600)
    return path


# ---------------------------------------------------------------- the API

class StrikerClient:
    """The two StrikerAPI calls fplDevil uses. Counts the credits it spends."""

    def __init__(self, key: str, *, session: requests.Session | None = None, timeout: float = 30.0,
                 retries: int = 3, sleep: Callable[[float], None] = time.sleep):
        self.key = key
        self.session = session or requests.Session()
        self.timeout = timeout
        self.retries = retries
        self.sleep = sleep
        self.credits = 0

    def call(self, method: str, cost: int, **body) -> dict:
        body = {k: v for k, v in body.items() if v is not None}
        for attempt in range(self.retries + 1):
            try:
                resp = self.session.post(API + method, json=body, timeout=self.timeout,
                                         headers={"x-api-key": self.key, "Content-Type": "application/json"})
            except requests.RequestException as exc:
                raise StrikerError(f"Could not reach StrikerAPI ({type(exc).__name__}).") from None
            if resp.status_code == 429 and attempt < self.retries:
                self.sleep(min(60.0, 5.0 * (attempt + 1)))
                continue
            if resp.status_code >= 400:
                raise StrikerError(_error_text(method, resp))
            self.credits += cost
            try:
                return resp.json()
            except ValueError:
                raise StrikerError(f"StrikerAPI sent an unreadable answer to {method}.") from None
        raise StrikerError("StrikerAPI is rate limiting this key. Wait a minute and try again.")

    def shot_map(self, *, team: str | None = None, game_id: str | None = None,
                 season: int = SEASON) -> list[dict]:
        out = self.call("get_shot_map", SHOT_MAP_CREDITS, team=team, game_id=game_id,
                        season=None if game_id else season)
        return list(out.get("shots") or [])

    def list_games(self, *, season: int = SEASON, since: str | None = None,
                   status: str = "final", limit: int = 50) -> list[dict]:
        games, offset = [], 0
        while True:
            out = self.call("list_games", LIST_GAMES_CREDITS, season=season, **{"from": since},
                            status=status, stage="league", limit=limit, offset=offset or None)
            games.extend(out.get("games") or out.get("results") or [])
            nxt = out.get("next_offset")
            if nxt is None or int(nxt) <= offset:
                return games
            offset = int(nxt)


def _error_text(method: str, resp) -> str:
    detail = ""
    try:
        body = resp.json()
        detail = str(body.get("error") or body.get("message") or body.get("detail") or "")
    except ValueError:
        pass
    if resp.status_code in (401, 403):
        return "StrikerAPI did not accept the key. Check it on your StrikerAPI dashboard."
    if resp.status_code == 402:
        return "Your StrikerAPI account is out of credits. Free credits refill each month."
    return f"StrikerAPI {method} failed ({resp.status_code}){': ' + detail[:200] if detail else ''}."


# ---------------------------------------------------------------- the cache

def shots_dir(home: Path | str | None = None) -> Path:
    return _root(home) / "shots"


def cache_path(home: Path | str | None = None, season: int = SEASON) -> Path:
    return shots_dir(home) / f"shots_{season}.json"


@dataclass
class ShotCache:
    season: int = SEASON
    shots: list[dict] = field(default_factory=list)   # open-play shots, one row each
    games: list[str] = field(default_factory=list)    # game ids already fetched
    fetched_at: str | None = None

    @classmethod
    def load(cls, home: Path | str | None = None, season: int = SEASON) -> "ShotCache":
        try:
            raw = json.loads(cache_path(home, season).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls(season=season)
        return cls(season=int(raw.get("season", season)), shots=list(raw.get("shots") or []),
                   games=[str(g) for g in raw.get("games") or []], fetched_at=raw.get("fetched_at"))

    def save(self, home: Path | str | None = None) -> Path:
        path = cache_path(home, self.season)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"season": self.season, "fetched_at": self.fetched_at,
                                   "games": sorted(set(self.games)), "shots": self.shots}),
                       encoding="utf-8")
        tmp.replace(path)
        return path

    @property
    def last_date(self) -> str | None:
        dates = [s["date"] for s in self.shots if s.get("date")]
        return max(dates) if dates else None


def normalise(shot: dict) -> dict | None:
    """One StrikerAPI shot as the row fplDevil keeps; None for penalties and unplaced shots."""
    if shot.get("penalty") or shot.get("y") is None or shot.get("xg") is None:
        return None
    outcome = str(shot.get("outcome") or "")
    return {
        "game_id": str(shot.get("game_id")),
        "event_id": shot.get("event_id"),
        "date": str(shot.get("date") or "")[:10],
        "minute": shot.get("minute"),
        "team": str(shot.get("team") or ""),
        "opponent": None,
        "player_id": str(shot.get("player_id") or ""),
        "player": str(shot.get("player") or ""),
        "outcome": outcome,
        "zone": shot.get("zone"),
        "xg": float(shot["xg"]),
        "goal": 1 if outcome == "goal" else 0,
        "y": float(shot["y"]),
        "x": None if shot.get("x") is None else float(shot["x"]),
    }


def _key(shot: dict) -> tuple:
    if shot.get("event_id") is not None:
        return (shot["game_id"], "e", shot["event_id"])
    return (shot["game_id"], "t", shot.get("team"), shot.get("player_id"), shot.get("minute"), shot.get("xg"))


def merge(cache: ShotCache, rows: Iterable[dict]) -> int:
    """Add new shots, skipping any already kept. Returns how many were new."""
    seen = {_key(s) for s in cache.shots}
    added = 0
    for raw in rows:
        row = normalise(raw)
        if row is None or _key(row) in seen:
            continue
        seen.add(_key(row))
        cache.shots.append(row)
        added += 1
    return added


def fill_opponents(cache: ShotCache, fixture_opponent: Callable[[str, str], str | None] | None = None) -> int:
    """Name each shot's opponent: the other club in the same game, else from the FPL fixture list.

    Returns how many shots are still without one (left out of the defensive totals).
    """
    clubs = defaultdict(set)
    for s in cache.shots:
        clubs[s["game_id"]].add(s["team"])
    missing = 0
    for s in cache.shots:
        others = clubs[s["game_id"]] - {s["team"]}
        if len(others) == 1:
            s["opponent"] = next(iter(others))
        elif fixture_opponent is not None:
            s["opponent"] = fixture_opponent(s["team"], s["date"])
        if not s.get("opponent"):
            missing += 1
    return missing


# ---------------------------------------------------------------- fetching

@dataclass
class UpdateResult:
    new_games: int = 0
    new_shots: int = 0
    credits: int = 0
    first_fetch: bool = False
    message: str = ""


def update(client: StrikerClient, teams: Iterable[str], *, home: Path | str | None = None,
           season: int = SEASON, fixture_opponent: Callable[[str, str], str | None] | None = None,
           now: datetime | None = None) -> UpdateResult:
    """Fetch shots you don't have yet and save them.

    ``teams`` are StrikerAPI club codes (see ``shot_team``). With nothing kept yet,
    each club's season is fetched; otherwise only games finished since the last shot.
    """
    cache = ShotCache.load(home, season)
    result = UpdateResult(first_fetch=not cache.shots)
    before = len(cache.shots)
    known = set(cache.games)
    try:
        if result.first_fetch:
            for code in teams:
                rows = client.shot_map(team=code, season=season)
                merge(cache, rows)
                known.update(str(r.get("game_id")) for r in rows if r.get("game_id") is not None)
        else:
            for game in client.list_games(season=season, since=cache.last_date):
                gid = str(game.get("game_id") or game.get("id") or "")
                if not gid or gid in known:
                    continue
                merge(cache, client.shot_map(game_id=gid))
                known.add(gid)
                result.new_games += 1
    finally:
        # Keep whatever arrived before a failure: those credits are spent.
        cache.games = sorted(known)
        if result.first_fetch:
            result.new_games = len(known)
        result.new_shots = len(cache.shots) - before
        result.credits = client.credits
        if result.new_shots or result.first_fetch or result.new_games:
            fill_opponents(cache, fixture_opponent)
            cache.fetched_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
            cache.save(home)
    return result


def fpl_opponent_lookup(data) -> Callable[[str, str], str | None]:
    """(StrikerAPI club, yyyy-mm-dd) -> the opponent's StrikerAPI code, from FPL's fixtures."""
    teams = data.teams
    code = {int(i): shot_team(str(r["short_name"])) for i, r in teams.iterrows()}
    table: dict[tuple[str, str], str] = {}
    for _, fx in data.fixtures.iterrows():
        kick = str(fx.get("kickoff_time") or "")[:10]
        if not kick:
            continue
        h, a = code.get(int(fx["team_h"])), code.get(int(fx["team_a"]))
        if h and a:
            table[(h, kick)] = a
            table[(a, kick)] = h
    return lambda team, day: table.get((team, day))


def team_codes(data) -> list[str]:
    return [shot_team(str(s)) for s in data.teams["short_name"]]


def team_names(data) -> dict[str, str]:
    return {shot_team(str(r["short_name"])): str(r["name"]) for _, r in data.teams.iterrows()}


# ---------------------------------------------------------------- the summary

def side(y: float) -> str:
    """Which side of the goal the shooter is on: left, center or right."""
    if y < LEFT_MAX:
        return "left"
    if y > RIGHT_MIN:
        return "right"
    return "center"


CONCEDED = {"left": "right", "right": "left", "center": "center"}


def _sides_row(name: str, code: str, shots: list[dict], which: Callable[[dict], str]) -> dict:
    xg = {"left": 0.0, "center": 0.0, "right": 0.0}
    goals = {"left": 0, "center": 0, "right": 0}
    for s in shots:
        k = which(s)
        xg[k] += float(s["xg"])
        goals[k] += int(s.get("goal") or 0)
    return {"team": name, "code": code, "xg": round(sum(float(s["xg"]) for s in shots), 2),
            "left": round(xg["left"], 2), "center": round(xg["center"], 2), "right": round(xg["right"], 2),
            "leftGoals": goals["left"], "centerGoals": goals["center"], "rightGoals": goals["right"]}


def build_summary(shots: list[dict], names: dict[str, str] | None = None, *,
                  season: int = SEASON) -> dict:
    """Per-club attack and defence by side, and each club's shooters, from kept shots."""
    names = dict(names or {})
    codes = sorted({s["team"] for s in shots} | {s["opponent"] for s in shots if s.get("opponent")})
    for c in codes:
        names.setdefault(c, c)
    by_team, against = defaultdict(list), defaultdict(list)
    for s in shots:
        by_team[s["team"]].append(s)
        if s.get("opponent"):
            against[s["opponent"]].append(s)
    attack = {c: _sides_row(names[c], c, by_team[c], lambda s: side(float(s["y"]))) for c in codes}
    defense = {c: _sides_row(names[c], c, against[c], lambda s: CONCEDED[side(float(s["y"]))]) for c in codes}
    players = {}
    for c in codes:
        rows = defaultdict(lambda: {"xg": 0.0, "goals": 0, "left": 0.0, "center": 0.0, "right": 0.0})
        for s in by_team[c]:
            r = rows[s["player"]]
            r["xg"] += float(s["xg"])
            r["goals"] += int(s.get("goal") or 0)
            r[side(float(s["y"]))] += float(s["xg"])
        kept = sorted(((p, r) for p, r in rows.items() if r["xg"] >= PLAYER_MIN_XG),
                      key=lambda pr: -round(pr[1]["xg"], 2))   # ties keep the order shots arrived in
        players[c] = [{"player": p, "xg": round(r["xg"], 2), "goals": r["goals"], "left": round(r["left"], 2),
                       "center": round(r["center"], 2), "right": round(r["right"], 2)} for p, r in kept]
    dates = [s["date"] for s in shots if s.get("date")]
    return {
        "season": season_label(season),
        "source": SOURCE,
        "from": min(dates) if dates else None,
        "to": max(dates) if dates else None,
        "matches": len({s["game_id"] for s in shots}),
        "open_play_shots": len(shots),
        "axis": AXIS,
        "teams": {c: names[c] for c in codes},
        "attack": attack,
        "defense": defense,
        "players": players,
    }


def load_summary(home: Path | str | None = None, season: int = SEASON,
                 names: dict[str, str] | None = None) -> dict | None:
    """The summary from the shots kept on this computer, or None if none have been fetched."""
    cache = ShotCache.load(home, season)
    if not cache.shots:
        return None
    summary = build_summary(cache.shots, names, season=season)
    summary["fetched_at"] = cache.fetched_at
    return summary


_last_error: str | None = None
_update_lock = threading.Lock()


def status(home: Path | str | None = None, season: int = SEASON) -> dict:
    """What the page says about shot data: whether there is a key, and how fresh the shots are."""
    cache = ShotCache.load(home, season)
    has_key = read_key(home) is not None
    if cache.shots:
        state = "ok"
    else:
        state = "no_data" if has_key else "no_key"
    return {"state": state, "has_key": has_key, "to": cache.last_date, "fetched_at": cache.fetched_at,
            "matches": len({s["game_id"] for s in cache.shots}), "error": _last_error}


def _finished_since(data, last: str | None) -> bool:
    """Whether FPL has a finished match after the day of the newest kept shot."""
    fx = data.fixtures
    if last is None or "kickoff_time" not in fx.columns:
        return True
    done = fx[fx["finished"].astype(bool)] if "finished" in fx.columns else fx
    days = done["kickoff_time"].dropna().astype(str).str[:10]
    return bool((days > last).any())


def maybe_update(data, home: Path | str | None = None, *, season: int = SEASON, min_hours: float = 6.0,
                 now: datetime | None = None, client_factory=StrikerClient) -> UpdateResult | None:
    """Fetch new matches if there is a key, shots are already kept, and FPL shows newer finished games.

    Spends nothing when nothing new has finished, and asks at most every ``min_hours``.
    The first, bigger fetch only runs from `fpldevil shots setup` or `fpldevil shots update`.
    """
    global _last_error
    key = read_key(home)
    cache = ShotCache.load(home, season)
    if not key or not cache.shots:
        return None
    now = now or datetime.now(timezone.utc)
    if cache.fetched_at:
        try:
            age = (now - datetime.fromisoformat(cache.fetched_at)).total_seconds() / 3600
        except ValueError:
            age = min_hours
        if age < min_hours:
            return None
    if not _finished_since(data, cache.last_date):
        return None
    if not _update_lock.acquire(blocking=False):
        return None
    try:
        result = update(client_factory(key), team_codes(data), home=home, season=season,
                        fixture_opponent=fpl_opponent_lookup(data), now=now)
        _last_error = None
        return result
    except StrikerError as exc:
        _last_error = str(exc)
        return None
    finally:
        _update_lock.release()


def current_summary(data, home: Path | str | None = None, *, refresh: bool = True) -> dict | None:
    """The shot summary for the page: fetch anything new first (if allowed), then summarise."""
    if refresh:
        maybe_update(data, home)
    return load_summary(home, names=team_names(data))


def days_old(summary: dict | None, today: date | None = None) -> int | None:
    if not summary or not summary.get("to"):
        return None
    last = date.fromisoformat(str(summary["to"])[:10])
    return ((today or date.today()) - last).days
