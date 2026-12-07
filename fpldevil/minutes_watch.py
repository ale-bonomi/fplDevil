"""Early-subs warning: regular starters whose minutes have just been cut.

A player who usually plays the full match and has been subbed off early (or
left on the bench) in recent games may be losing his place. Or he may be
rested after a busy week. This module tells the two apart as well as FPL's own
data allows.

For each player with a match history:

* ``usual`` is his median minutes in the starts before his last three matches.
  Only players who usually start (``START_RATE``) and usually play close to
  the full match (``FULL_MATCH``) are judged, since cutting a 65-minute player
  at 65 minutes is nothing new.
* A recent match counts against him when he started and came off before
  ``EARLY`` minutes (and at least ``DROP`` minutes before his usual), or when
  he did not start at all while fit.
* He is flagged when his latest match counts and at least one more of the last
  three does.

Each flagged match is then checked for a short turnaround: another Premier
League game within ``SHORT_REST_DAYS`` before or after it. When every flagged
match had one, the flag is ``rest`` (likely managed through a congested week).
Otherwise it is ``risk`` (his minutes may be getting cut). Cup and European
games are not in FPL's data, so a ``risk`` flag can still be rest; the text
says so.
"""
from __future__ import annotations

from statistics import median

import pandas as pd

from .data import GameData

EARLY = 75              # a start that ends before this minute counts as an early sub
DROP = 12               # ...and only when it is this many minutes below his usual
FULL_MATCH = 80         # judge only players whose usual start lasts at least this long
START_RATE = 0.6        # ...and who started at least this share of earlier matches
MIN_BASE_STARTS = 3
SHORT_REST_DAYS = 4.0
RECENT = 3
UNAVAILABLE = {"i", "s", "u", "n"}


def _started(row: dict) -> bool:
    if "starts" in row and row["starts"] is not None:
        return int(row["starts"]) > 0
    return int(row.get("minutes", 0) or 0) >= 60


def _time(value) -> pd.Timestamp | None:
    if not value:
        return None
    ts = pd.to_datetime(value, utc=True, errors="coerce")
    return None if ts is None or pd.isna(ts) else ts


def _next_kickoff(data: GameData, team: int, after: pd.Timestamp) -> pd.Timestamp | None:
    fx = data.fixtures
    if "kickoff_time" not in fx.columns:
        return None
    mine = fx[(fx["team_h"] == team) | (fx["team_a"] == team)]
    times = pd.to_datetime(mine["kickoff_time"], utc=True, errors="coerce").dropna()
    later = times[times > after + pd.Timedelta(hours=6)]
    return later.min() if len(later) else None


def _days(a: pd.Timestamp | None, b: pd.Timestamp | None) -> float | None:
    if a is None or b is None:
        return None
    return abs((b - a).total_seconds()) / 86400.0


def minutes_flag(data: GameData, pid: int, history: dict) -> dict | None:
    """The early-subs warning for one player, or None when his minutes look normal."""
    if pid not in data.players.index:
        return None
    if str(data.players.loc[pid, "status"] or "a") in UNAVAILABLE:
        return None  # the injury or suspension already says why he isn't playing
    rows = [h for h in (history or {}).get("history", []) or [] if h.get("round") is not None]
    if len(rows) < RECENT + MIN_BASE_STARTS:
        return None
    rows = sorted(rows, key=lambda h: (h.get("kickoff_time") or "", h["round"]))
    base, recent = rows[:-RECENT], rows[-RECENT:]
    base_starts = [h for h in base if _started(h)]
    if len(base_starts) < MIN_BASE_STARTS or len(base_starts) / len(base) < START_RATE:
        return None
    usual = float(median(int(h.get("minutes", 0) or 0) for h in base_starts))
    if usual < FULL_MATCH:
        return None
    cutoff = min(EARLY, usual - DROP)

    def kind(h: dict) -> str | None:
        mins = int(h.get("minutes", 0) or 0)
        if _started(h):
            return "early" if mins < cutoff else None
        return "bench"

    marks = [kind(h) for h in recent]
    if marks[-1] is None or sum(m is not None for m in marks) < 2:
        return None

    team = int(data.players.loc[pid, "team"])
    times = [_time(h.get("kickoff_time")) for h in rows]
    offset = len(rows) - RECENT
    short = []
    for i, mark in enumerate(marks):
        if mark is None:
            continue
        k = offset + i
        before = _days(times[k - 1], times[k]) if k > 0 else None
        after_t = times[k + 1] if k + 1 < len(rows) else (
            _next_kickoff(data, team, times[k]) if times[k] is not None else None)
        after = _days(times[k], after_t)
        short.append(any(d is not None and d <= SHORT_REST_DAYS for d in (before, after)))

    flagged = [(h, m) for h, m in zip(recent, marks) if m is not None]
    early = [int(h.get("minutes", 0) or 0) for h, m in flagged if m == "early"]
    benched = [int(h["round"]) for h, m in flagged if m == "bench"]
    bits = []
    if early:
        mins = " and ".join(f"{m}'" for m in early)
        bits.append(f"Subbed off at {mins} in {'his last start' if len(early) == 1 else f'{len(early)} of his last {RECENT} matches'}")
    if benched:
        weeks = ", ".join(f"GW{g}" for g in benched)
        bits.append(f"didn't start in {weeks}" if bits else f"Didn't start in {weeks}")
    lead = "; ".join(bits)
    lead += f". He usually plays {int(round(usual))}'."
    rest = all(short)
    if rest:
        why = ("Each came within four days of another league game, so this looks like rest "
               "after a busy week rather than a lost place.")
    elif any(short):
        why = ("Only some came after a short turnaround, so he may be losing minutes. "
               "Check the team news before buying.")
    else:
        why = ("None came after a short league turnaround, so his minutes may be getting cut. "
               "Cup or European games don't show in FPL data, so check the team news.")
    recent_points = sum(int(h.get("total_points", 0) or 0) for h in rows[-5:])
    return {
        "id": int(pid),
        "name": data.name(pid),
        "kind": "rest" if rest else "risk",
        "label": "rested after a busy week?" if rest else "subbed early lately",
        "minutes": [int(h.get("minutes", 0) or 0) for h in recent],
        "rounds": [int(h["round"]) for h in recent],
        "usual": int(round(usual)),
        "points_last5": recent_points,
        "text": f"{lead} {why}",
    }


def minutes_flags(data: GameData, histories: dict | None, ids) -> dict[int, dict]:
    """Warnings for the given players, keyed by player id. Players without a history are skipped."""
    out = {}
    for pid in dict.fromkeys(int(p) for p in ids):
        hist = (histories or {}).get(pid)
        if not hist:
            continue
        flag = minutes_flag(data, pid, hist)
        if flag:
            out[pid] = flag
    return out
