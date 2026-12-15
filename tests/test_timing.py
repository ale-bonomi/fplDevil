import pandas as pd

from fpldevil import timing
from fpldevil.api import FPLClient
from fpldevil.data import load_game_data
from tests.synthetic import generate


def _data(tmp_path):
    return load_game_data(FPLClient(offline_dir=generate(tmp_path)))


def _set(data, pid, percent, ahead=(), locked=None):
    data.players.loc[pid, "price_change_percent"] = percent
    data.players["price_change_projections"] = data.players.get(
        "price_change_projections", pd.Series([[]] * len(data.players), index=data.players.index))
    data.players.at[pid, "price_change_projections"] = [{"offset": i, "projected_percent": str(v)}
                                                        for i, v in enumerate(ahead)]
    data.players.loc[pid, "price_change_locked_until"] = locked


def test_price_outlook_reads_fpl_progress(tmp_path):
    data = _data(tmp_path)
    a, b, c, d = list(data.players.index[:4])
    _set(data, a, 92, (96, 101))
    _set(data, b, 85, (80, 70))      # near a rise but draining: not rising
    _set(data, c, -90, (-95,))
    _set(data, d, 95, (99,), locked=(pd.Timestamp.now(tz="UTC") + pd.Timedelta(days=1)).isoformat())
    assert timing.price_outlook(data, a) == {"direction": "rise", "progress": 92, "soon": True}
    assert timing.price_outlook(data, b) is None
    assert timing.price_outlook(data, c)["direction"] == "fall"
    assert timing.price_outlook(data, d) is None


def test_midweek_game_beats_a_price_rise(tmp_path):
    data = _data(tmp_path)
    out_id, in_id, other = list(data.players.index[:3])
    for pid in (out_id, in_id, other):
        _set(data, pid, 0)
    _set(data, in_id, 95, (101,))
    club = int(data.players.loc[in_id, "team"])
    games = {club: [{"date": "2026-12-16T20:00:00+00:00", "competition": "League Cup", "opponent": "Bradford"}]}
    late = timing.transfer_timing(data, out_id, in_id, games)
    assert late["when"] == "late" and "League Cup" in late["text"] and "price" in late["text"]
    early = timing.transfer_timing(data, out_id, in_id, {})
    assert early["when"] == "early" and early["tag"] == "buy early"
    _set(data, in_id, 0)
    _set(data, out_id, -90, (-100,))
    assert timing.transfer_timing(data, out_id, in_id, {})["tag"] == "sell early"
    _set(data, out_id, 0)
    calm = timing.transfer_timing(data, out_id, in_id, None)
    assert calm["when"] == "any" and "couldn't be checked" in calm["text"]


def test_cup_games_match_espn_names_to_fpl_clubs(tmp_path, monkeypatch):
    data = _data(tmp_path)
    by_name = {name: int(tid) for tid, name in data.teams["name"].items()}
    first, second = by_name["Man City"], by_name["Nott'm Forest"]

    def fake(league, month):
        if league != "eng.league_cup":
            return []
        return [
            {"date": "2026-12-15T20:00Z", "league": league, "state": "pre",
             "teams": [["Manchester City", "Man City", "Manchester City"], ["Bradford City", "Bradford", "Bradford City"]]},
            {"date": "2026-12-16T20:00Z", "league": league, "state": "pre",
             "teams": [["Nottingham Forest", "Nottm Forest", "Nottingham Forest"], ["Wrexham", "Wrexham", "Wrexham"]]},
            {"date": "2026-12-30T20:00Z", "league": league, "state": "pre",  # after the deadline
             "teams": [["Manchester City", "Man City", "Manchester City"], ["Wrexham", "Wrexham", "Wrexham"]]},
        ]

    monkeypatch.setattr(timing, "_fetch_month", fake)
    timing._cache.clear()
    games = timing.cup_games(data, pd.Timestamp("2026-12-14", tz="UTC"), pd.Timestamp("2026-12-19", tz="UTC"))
    assert [g["opponent"] for g in games[first]] == ["Bradford"]
    assert games[second][0]["competition"] == "League Cup"
    assert len(games) == 2
