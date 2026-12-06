"""Turn raw API JSON into tidy pandas tables."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from .api import FPLClient
from .config import DEFAULT_CHIP_WINDOWS, LAST_GW, POSITIONS

NUMERIC_FIELDS = [
    "now_cost", "minutes", "starts", "goals_scored", "assists", "clean_sheets",
    "goals_conceded", "saves", "bonus", "bps", "yellow_cards", "red_cards",
    "expected_goals", "expected_assists", "expected_goals_conceded",
    "defensive_contribution", "selected_by_percent", "total_points", "form",
    "penalties_order", "chance_of_playing_next_round",
]


@dataclass
class GameData:
    players: pd.DataFrame          # index: player id
    teams: pd.DataFrame            # index: team id
    fixtures: pd.DataFrame         # one row per fixture
    events: pd.DataFrame           # index: gameweek
    next_gw: int
    chip_windows: list = field(default_factory=list)  # [(chip, start, stop)]

    @property
    def remaining_gws(self) -> list[int]:
        return list(range(self.next_gw, LAST_GW + 1))

    def deadline(self, gw: int) -> datetime | None:
        if gw in self.events.index:
            return self.events.loc[gw, "deadline"]
        return None

    def name(self, pid: int) -> str:
        return str(self.players.loc[pid, "web_name"])


def _parse_time(s):
    if not s:
        return pd.NaT
    return pd.Timestamp(s).tz_convert("UTC") if pd.Timestamp(s).tzinfo else pd.Timestamp(s, tz="UTC")


def _next_gw(events: pd.DataFrame, now: datetime | None) -> int:
    """The gameweek whose deadline is next.

    FPL flags it ``is_next``. A cached bootstrap can still flag a gameweek whose
    deadline has already gone; with ``now`` the first deadline after ``now`` wins.
    """
    next_rows = events[events.get("is_next", False) == True]  # noqa: E712
    flagged = int(next_rows.index[0]) if len(next_rows) else None
    if now is not None and "deadline" in events.columns:
        ts = pd.Timestamp(now)
        future = events[events["deadline"].notna() & (events["deadline"] > ts)]
        if flagged is not None:
            dl = events.loc[flagged, "deadline"]
            if pd.notna(dl) and dl <= ts and len(future):
                return int(future.index[0])
            return flagged
        if len(future):
            return int(future.index[0])
    if flagged is not None:
        return flagged
    unfinished = events[events["finished"] == False]  # noqa: E712
    return int(unfinished.index[0]) if len(unfinished) else LAST_GW


def bootstrap_is_stale(bs: dict, now: datetime | None = None) -> bool:
    """True when the bootstrap's next gameweek deadline has already passed."""
    now = now or now_utc()
    for ev in bs.get("events", []) or []:
        if ev.get("is_next"):
            dl = _parse_time(ev.get("deadline_time"))
            return bool(pd.notna(dl) and dl <= pd.Timestamp(now))
    return False


def load_game_data(client: FPLClient) -> GameData:
    """League-wide tables. Against the live API, a bootstrap cached from before the
    last deadline is fetched again so the page always plans the coming gameweek."""
    live = getattr(client, "offline_dir", None) is None and hasattr(client, "invalidate")
    bs = client.bootstrap()
    if live and bootstrap_is_stale(bs):
        client.invalidate("bootstrap-static", "fixtures", "entry")
        bs = client.bootstrap()
    fx = client.fixtures()

    players = pd.DataFrame(bs["elements"]).set_index("id")
    for col in NUMERIC_FIELDS:
        if col not in players.columns:
            players[col] = 0 if col != "chance_of_playing_next_round" else None
        players[col] = pd.to_numeric(players[col], errors="coerce")
    players["defensive_contribution"] = players["defensive_contribution"].fillna(0)
    players["price"] = players["now_cost"] / 10.0
    players["pos"] = players["element_type"].map(POSITIONS)
    for col in ("news", "status", "web_name"):
        if col not in players.columns:
            players[col] = ""
        players[col] = players[col].fillna("")

    teams = pd.DataFrame(bs["teams"]).set_index("id")

    events = pd.DataFrame(bs["events"]).set_index("id")
    events["deadline"] = events["deadline_time"].map(_parse_time)

    fixtures = pd.DataFrame(fx)
    if fixtures.empty:
        fixtures = pd.DataFrame(columns=["id", "event", "team_h", "team_a",
                                         "team_h_score", "team_a_score", "finished"])
    fixtures["event"] = pd.to_numeric(fixtures["event"], errors="coerce")
    fixtures["finished"] = fixtures["finished"].fillna(False).astype(bool)

    next_gw = _next_gw(events, now_utc() if live else None)

    chip_windows = []
    for c in bs.get("chips", []) or []:
        name = c.get("name")
        if name in ("wildcard", "freehit", "bboost", "3xc"):
            chip_windows.append((name, int(c.get("start_event", 1)), int(c.get("stop_event", LAST_GW))))
    if not chip_windows:
        chip_windows = list(DEFAULT_CHIP_WINDOWS)

    return GameData(players=players, teams=teams, fixtures=fixtures, events=events,
                    next_gw=next_gw, chip_windows=chip_windows)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
