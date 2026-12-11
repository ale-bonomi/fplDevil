import os
import stat
from datetime import datetime, timezone

import pandas as pd
import pytest

from fpldevil import shotmaps
from fpldevil.shotmaps import ShotCache, StrikerError, build_summary, fill_opponents, merge, normalise


def shot(game, team, player, xg, y, outcome="missed", event=None, date="2026-11-01", penalty=False):
    return {"game_id": game, "event_id": event, "date": date, "minute": 10, "team": team, "player_id": player,
            "player": player, "outcome": outcome, "zone": "penalty_area", "xg": xg, "x": 0.1, "y": y,
            "penalty": penalty}


class FakeClient:
    """Stands in for StrikerClient: answers from tables, counts credits like the real one."""

    def __init__(self, by_team=None, by_game=None, games=None, fail_after=None):
        self.by_team, self.by_game, self.games = by_team or {}, by_game or {}, games or []
        self.calls, self.credits, self.fail_after = [], 0, fail_after

    def _spend(self, what, cost):
        if self.fail_after is not None and len(self.calls) >= self.fail_after:
            raise StrikerError("Your StrikerAPI account is out of credits.")
        self.calls.append(what)
        self.credits += cost

    def shot_map(self, *, team=None, game_id=None, season=shotmaps.SEASON):
        self._spend(("shot_map", team or game_id), shotmaps.SHOT_MAP_CREDITS)
        return list(self.by_team.get(team, [])) if team else list(self.by_game.get(game_id, []))

    def list_games(self, *, season=shotmaps.SEASON, since=None, status="final", limit=50):
        self._spend(("list_games", since), shotmaps.LIST_GAMES_CREDITS)
        return [{"game_id": g} for g in self.games]


def test_side_bins_and_conceded_mirror():
    assert shotmaps.side(0.30) == "left"
    assert shotmaps.side(0.50) == "center"
    assert shotmaps.side(0.70) == "right"
    rows = [dict(normalise(shot("g1", "ARS", "Saka", 0.4, 0.7)), opponent="CHE"),
            dict(normalise(shot("g1", "ARS", "Saka", 0.2, 0.3, outcome="goal")), opponent="CHE")]
    s = build_summary(rows, {"ARS": "Arsenal", "CHE": "Chelsea"})
    assert s["attack"]["ARS"]["right"] == 0.4 and s["attack"]["ARS"]["leftGoals"] == 1
    # a shot from the shooter's right comes down the defending left back's side
    assert s["defense"]["CHE"]["left"] == 0.4 and s["defense"]["CHE"]["right"] == 0.2
    assert s["teams"] == {"ARS": "Arsenal", "CHE": "Chelsea"}
    assert s["matches"] == 1 and s["open_play_shots"] == 2


def test_players_below_threshold_left_out_and_ties_keep_arrival_order():
    rows = [dict(normalise(shot("g", "ARS", p, xg, 0.5)), opponent="CHE")
            for p, xg in [("B", 1.0), ("A", 1.0), ("C", 0.79)]]
    players = build_summary(rows)["players"]["ARS"]
    assert [p["player"] for p in players] == ["B", "A"]


def test_normalise_drops_penalties_and_unplaced_shots():
    assert normalise(shot("g", "ARS", "Saka", 0.79, 0.5, penalty=True)) is None
    assert normalise({**shot("g", "ARS", "Saka", 0.1, 0.5), "y": None}) is None
    row = normalise(shot("g", "ARS", "Saka", 0.1, 0.5, outcome="goal"))
    assert row["goal"] == 1 and row["opponent"] is None


def test_merge_skips_shots_already_kept():
    cache = ShotCache()
    first = [shot("g1", "ARS", "Saka", 0.1, 0.5, event=1), shot("g1", "CHE", "Palmer", 0.2, 0.5, event=2)]
    assert merge(cache, first) == 2
    assert merge(cache, first + [shot("g1", "ARS", "Saka", 0.3, 0.5, event=3)]) == 1
    assert len(cache.shots) == 3


def test_opponents_from_the_same_game_else_from_fpl_fixtures():
    cache = ShotCache()
    merge(cache, [shot("g1", "ARS", "Saka", 0.1, 0.5, event=1), shot("g1", "CHE", "Palmer", 0.2, 0.5, event=2),
                  shot("g2", "LIV", "Salah", 0.3, 0.5, event=1, date="2026-11-08")])
    missing = fill_opponents(cache, lambda team, day: "EVE" if (team, day) == ("LIV", "2026-11-08") else None)
    assert missing == 0
    assert [s["opponent"] for s in cache.shots] == ["CHE", "ARS", "EVE"]


def test_first_fetch_is_one_call_per_club_and_saves(tmp_path):
    client = FakeClient(by_team={
        "ARS": [shot("g1", "ARS", "Saka", 0.5, 0.7, event=1)],
        "CHE": [shot("g1", "CHE", "Palmer", 0.9, 0.2, event=2)],
    })
    res = shotmaps.update(client, ["ARS", "CHE"], home=tmp_path)
    assert res.first_fetch and res.new_games == 1 and res.new_shots == 2 and res.credits == 20
    assert [c[0] for c in client.calls] == ["shot_map", "shot_map"]
    summary = shotmaps.load_summary(tmp_path, names={"ARS": "Arsenal", "CHE": "Chelsea"})
    assert summary["defense"]["CHE"]["left"] == 0.5
    assert summary["source"] == shotmaps.SOURCE and summary["fetched_at"]


def test_later_fetch_only_asks_for_new_games(tmp_path):
    shotmaps.update(FakeClient(by_team={"ARS": [shot("g1", "ARS", "Saka", 0.5, 0.7, event=1)],
                                        "CHE": [shot("g1", "CHE", "Palmer", 0.9, 0.2, event=2)]}),
                    ["ARS", "CHE"], home=tmp_path)
    client = FakeClient(games=["g1", "g2"], by_game={
        "g2": [shot("g2", "ARS", "Saka", 0.2, 0.5, event=1, date="2026-11-08"),
               shot("g2", "LIV", "Salah", 0.4, 0.5, event=2, date="2026-11-08")]})
    res = shotmaps.update(client, ["ARS", "CHE", "LIV"], home=tmp_path)
    assert not res.first_fetch and res.new_games == 1 and res.new_shots == 2
    assert client.calls == [("list_games", "2026-11-01"), ("shot_map", "g2")]
    assert res.credits == shotmaps.LIST_GAMES_CREDITS + shotmaps.SHOT_MAP_CREDITS
    cache = ShotCache.load(tmp_path)
    assert cache.games == ["g1", "g2"] and cache.last_date == "2026-11-08"


def test_shots_that_arrived_before_a_failure_are_kept(tmp_path):
    client = FakeClient(by_team={"ARS": [shot("g1", "ARS", "Saka", 0.5, 0.7, event=1)]}, fail_after=1)
    with pytest.raises(StrikerError):
        shotmaps.update(client, ["ARS", "CHE"], home=tmp_path)
    assert len(ShotCache.load(tmp_path).shots) == 1


def test_key_from_env_or_private_file(tmp_path, monkeypatch):
    assert shotmaps.read_key(tmp_path) is None
    path = shotmaps.save_key("  abc123 \n", tmp_path)
    assert shotmaps.read_key(tmp_path) == "abc123"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    monkeypatch.setenv(shotmaps.KEY_ENV, "from-env")
    assert shotmaps.read_key(tmp_path) == "from-env"


def test_status_says_what_is_missing(tmp_path):
    assert shotmaps.status(tmp_path)["state"] == "no_key"
    shotmaps.save_key("k", tmp_path)
    assert shotmaps.status(tmp_path)["state"] == "no_data"
    shotmaps.update(FakeClient(by_team={"ARS": [shot("g1", "ARS", "Saka", 0.5, 0.7, event=1)]}), ["ARS"],
                    home=tmp_path)
    st = shotmaps.status(tmp_path)
    assert st["state"] == "ok" and st["matches"] == 1 and st["to"] == "2026-11-01"


class _Data:
    def __init__(self, finished_days):
        self.teams = pd.DataFrame({"short_name": ["ARS", "MCI"], "name": ["Arsenal", "Man City"]}, index=[1, 2])
        self.fixtures = pd.DataFrame({
            "team_h": [1] * len(finished_days), "team_a": [2] * len(finished_days),
            "kickoff_time": [f"{d}T15:00:00Z" for d in finished_days], "finished": [True] * len(finished_days)})


def test_maybe_update_spends_nothing_without_new_finished_matches(tmp_path):
    shotmaps.save_key("k", tmp_path)
    shotmaps.update(FakeClient(by_team={"ARS": [shot("g1", "ARS", "Saka", 0.5, 0.7, event=1)]}), ["ARS"],
                    home=tmp_path, now=datetime(2026, 11, 2, tzinfo=timezone.utc))
    made = []

    def factory(key):
        made.append(key)
        return FakeClient(games=["g2"], by_game={"g2": [shot("g2", "MNC", "Haaland", 0.6, 0.5, event=1,
                                                             date="2026-11-08")]})

    later = datetime(2026, 11, 9, tzinfo=timezone.utc)
    assert shotmaps.maybe_update(_Data(["2026-11-01"]), tmp_path, now=later, client_factory=factory) is None
    assert made == []
    soon = datetime(2026, 11, 2, 1, tzinfo=timezone.utc)
    assert shotmaps.maybe_update(_Data(["2026-11-08"]), tmp_path, now=soon, client_factory=factory) is None
    res = shotmaps.maybe_update(_Data(["2026-11-08"]), tmp_path, now=later, client_factory=factory)
    assert made == ["k"] and res.new_games == 1
    assert ShotCache.load(tmp_path).shots[-1]["opponent"] == "ARS"   # from FPL's fixture list


def test_maybe_update_never_does_the_first_fetch(tmp_path):
    shotmaps.save_key("k", tmp_path)
    assert shotmaps.maybe_update(_Data(["2026-11-08"]), tmp_path,
                                 client_factory=lambda k: pytest.fail("should not fetch")) is None


def test_no_shot_data_is_shipped():
    from pathlib import Path
    import fpldevil
    resources = Path(fpldevil.__file__).parent / "resources"
    assert not list(resources.glob("*shot*")), "StrikerAPI data must not be bundled"
