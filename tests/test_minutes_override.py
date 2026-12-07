import pandas as pd
import pytest

from fpldevil.api import FPLClient
from fpldevil.data import load_game_data
from fpldevil.leagues import build_leagues, league_table
from fpldevil.minutes_watch import minutes_flag
from fpldevil.override import OverrideError, apply_override
from fpldevil.squad import load_manager_team
from fpldevil.week import build_week
from tests.synthetic import ENTRY_ID, NEXT_GW, generate


def _history(minutes, starts=None, days=7):
    """A match history: one row per match, ``days`` apart unless a list gives each gap."""
    gaps = days if isinstance(days, list) else [days] * len(minutes)
    rows, t = [], 0
    for i, mins in enumerate(minutes):
        t += gaps[i]
        started = starts[i] if starts else mins >= 60
        rows.append({"round": i + 1, "minutes": mins, "starts": int(started), "total_points": 6,
                     "kickoff_time": _day(t)})
    return {"history": rows}


def _day(t: int) -> str:
    return (pd.Timestamp("2026-08-01T15:00:00Z") + pd.Timedelta(days=t)).isoformat()


@pytest.fixture(scope="module")
def data(tmp_path_factory):
    client = FPLClient(offline_dir=generate(tmp_path_factory.mktemp("snap")))
    return load_game_data(client)


def _fit_player(data):
    pl = data.players
    return int(pl[(pl["status"] == "a") & (pl["pos"] == "DEF")].index[0])


def test_early_subs_after_normal_rest_is_a_risk(data):
    pid = _fit_player(data)
    flag = minutes_flag(data, pid, _history([90] * 8 + [90, 66, 67]))
    assert flag and flag["kind"] == "risk"
    assert flag["minutes"][-2:] == [66, 67] and flag["usual"] == 90
    assert "66'" in flag["text"] and "67'" in flag["text"]


def test_early_subs_after_midweek_games_look_like_rest(data):
    pid = _fit_player(data)
    gaps = [7] * 9 + [3, 3]
    flag = minutes_flag(data, pid, _history([90] * 8 + [90, 66, 67], days=gaps))
    assert flag and flag["kind"] == "rest"


def test_no_flag_for_normal_minutes_or_one_off(data):
    pid = _fit_player(data)
    assert minutes_flag(data, pid, _history([90] * 11)) is None
    assert minutes_flag(data, pid, _history([90] * 9 + [66, 90])) is None   # latest match was full
    assert minutes_flag(data, pid, _history([65] * 11)) is None             # always a 65-minute player


def test_benched_regular_is_flagged(data):
    pid = _fit_player(data)
    mins = [90] * 9 + [0, 0]
    flag = minutes_flag(data, pid, _history(mins, starts=[True] * 9 + [False, False]))
    assert flag and "Didn't start" in flag["text"]


def test_override_swaps_players_and_sets_bank(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    data = load_game_data(client)
    team = load_manager_team(client, data, ENTRY_ID)
    out = team.players[-1]
    pos, club = data.players.loc[out, "pos"], data.players.loc[out, "team"]
    pool = data.players[(data.players["pos"] == pos) & (~data.players.index.isin(team.players))
                        & (data.players["team"] != club)]
    inn = int(pool.sort_values("price").index[0])
    players = [p for p in team.players if p != out] + [inn]
    fixed = apply_override(team, data, {"gw": NEXT_GW, "players": players, "bank": 2.5, "free_transfers": 0,
                                        "chips_used": ["wildcard"]})
    assert inn in fixed.players and out not in fixed.players
    assert fixed.bank == 2.5 and fixed.free_transfers == 0
    assert fixed.selling_price[inn] == round(float(data.players.loc[inn, "price"]), 1)
    assert all(c[0] != "wildcard" for c in fixed.chips_available)
    assert "squad correction" in fixed.notes[-1]
    # a stale correction is ignored
    old = apply_override(team, data, {"gw": NEXT_GW - 1, "players": players})
    assert old.players == team.players
    with pytest.raises(OverrideError):
        apply_override(team, data, {"gw": NEXT_GW, "players": players[:-1]})


def test_week_and_leagues_use_the_correction(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    data = load_game_data(client)
    team = load_manager_team(client, data, ENTRY_ID)
    override = {"gw": NEXT_GW, "bank": 9.9, "free_transfers": 3}
    week = build_week(client, ENTRY_ID, history_top=0, mode="single", time_limit=10, override=override)
    assert week["team"]["bank"] == 9.9 and week["team"]["free_transfers"] == 3
    assert week["override"]["active"] and week["override"]["public"]["bank"] == round(team.bank, 1)
    assert {"squad", "targets"} <= set(week["minutes_watch"])
    leagues = build_leagues(client, ENTRY_ID, [501], history_top=0, override=override)
    assert leagues["team"]["bank"] == 9.9


def test_league_table_pages(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    table = league_table(client, 501, 1)
    assert table["rows"] and table["page"] == 1 and table["has_next"] is False
    assert any(row["id"] == ENTRY_ID for row in table["rows"])


def test_leagues_return_every_read_rival_and_nemesis_duel(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    out = build_leagues(client, ENTRY_ID, [501], history_top=0, nemesis=2005)
    assert len(out["rivals"]) == out["rival_count"]
    n = out["nemesis"]
    assert n and "squad_ids" not in n
    assert [w["gw"] for w in n["weeks"]] == [w["gw"] for w in out["your_weeks"]]
    assert n["lineups"] and all({"yours_mult", "theirs_mult"} <= set(r) for r in n["lineups"])
    assert isinstance(n["duel_weeks"], list)
