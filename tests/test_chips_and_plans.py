import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from fpldevil.api import FPLClient
from fpldevil.chip_strategies import build_chip_strategies
from fpldevil.chips import assignment_value, rank_assignments
from fpldevil.data import _next_gw, bootstrap_is_stale, load_game_data
from fpldevil.projections import fetch_histories, project
from fpldevil.squad import load_manager_team
from fpldevil.transfer_plans import check_squad, market_rows, rate_plan, squad_rows
from fpldevil.web import TeamCache, data_signature
from tests.synthetic import ENTRY_ID, NEXT_GW, generate


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    d = generate(tmp_path_factory.mktemp("fpl"))
    client = FPLClient(cache_dir=None, offline_dir=d)
    data = load_game_data(client)
    team = load_manager_team(client, data, ENTRY_ID)
    proj = project(data, histories=fetch_histories(client, data, list(data.players.index)))
    return data, team, proj


# ------------------------------------------------------------ latest gameweek
def _events(deadlines, next_id):
    rows = [{"id": i + 1, "deadline": pd.Timestamp(dl), "is_next": i + 1 == next_id, "finished": False}
            for i, dl in enumerate(deadlines)]
    return pd.DataFrame(rows).set_index("id")


def test_stale_is_next_moves_to_the_next_open_deadline():
    now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
    ev = _events([now - timedelta(days=8), now - timedelta(hours=2), now + timedelta(days=5)], next_id=2)
    assert _next_gw(ev, now) == 3          # GW2's deadline has gone: plan GW3
    assert _next_gw(ev, None) == 2         # offline snapshots stay as recorded
    fresh = _events([now - timedelta(days=8), now + timedelta(days=1), now + timedelta(days=8)], next_id=2)
    assert _next_gw(fresh, now) == 2


def test_bootstrap_is_stale():
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    assert bootstrap_is_stale({"events": [{"id": 1, "is_next": True, "deadline_time": past}]})
    assert not bootstrap_is_stale({"events": [{"id": 1, "is_next": True, "deadline_time": future}]})


def test_invalidate_forgets_cached_responses(tmp_path):
    client = FPLClient(cache_dir=tmp_path)
    for name in ("bootstrap-static", "entry_999", "entry_999_history", "entry_9990", "fixtures"):
        (tmp_path / f"{name}.json").write_text("{}")
    client._mem = {"entry/999/": {}, "entry/9990/": {}, "fixtures/": []}
    client.invalidate("entry/999/", "bootstrap-static")
    left = sorted(f.stem for f in tmp_path.glob("*.json"))
    assert left == ["entry_9990", "fixtures"]
    assert set(client._mem) == {"entry/9990/", "fixtures/"}


def test_offline_client_ignores_invalidate(tmp_path):
    (tmp_path / "fixtures.json").write_text("[]")
    FPLClient(cache_dir=None, offline_dir=tmp_path).invalidate()
    assert (tmp_path / "fixtures.json").exists()


def test_data_signature_tracks_gameweek_and_prices(env):
    data, _, _ = env
    sig = data_signature(data)
    pid = data.players.index[0]
    old = data.players.at[pid, "now_cost"]
    data.players.at[pid, "now_cost"] = old + 1
    try:
        assert data_signature(data) != sig
    finally:
        data.players.at[pid, "now_cost"] = old
    assert data_signature(data) == sig


def test_team_cache_expires_on_a_new_gameweek(env):
    data, team, proj = env
    cache = TeamCache()
    cache.put(1, {"data": data, "proj": proj, "team": team})
    assert cache.get(1, data.next_gw) is not None
    assert cache.get(1, data.next_gw + 1) is None
    assert cache.get(2) is None


# ---------------------------------------------------------------- chips
def test_rank_assignments_is_best_first_and_one_chip_per_week():
    table = pd.DataFrame({
        "tc_gain": [5.0, 9.0, 6.0], "bb_gain": [4.0, 3.0, 8.0], "bb_gain_after_wc": [4.0, 3.0, 12.0],
        "fh_gain": [0.0, 0.0, 0.0], "wc_gain": [10.0, 0.0, 0.0], "doubles": [0, 0, 1], "blanks": [0, 0, 0],
    }, index=[14, 15, 16])
    ranked = rank_assignments(table, ["3xc", "bboost", "wildcard"], [[14, 15, 16]] * 3, top=5)
    vals = [v for v, _ in ranked]
    assert vals == sorted(vals, reverse=True)
    best = ranked[0][1]
    assert best == {"wildcard": 14, "3xc": 15, "bboost": 16}   # BB two weeks after the WC
    assert assignment_value(table, best) == pytest.approx(10 + 9 + 12)
    for _, a in ranked:
        assert len(set(a.values())) == len(a)


def test_three_distinct_chip_strategies(env):
    data, team, proj = env
    out = build_chip_strategies(data, proj, team)
    json.dumps(out)
    strategies = out["strategies"]
    assert [s["key"] for s in strategies] == ["max", "early", "late"]
    assert strategies[0]["recommended"] and strategies[0]["vs_best"] == 0
    keys = [tuple(sorted((p["chip"], p["gw"]) for p in s["picks"])) for s in strategies]
    assert len(set(keys)) == 3
    held = len(team.chips_available)
    for s in strategies:
        assert s["total"] <= strategies[0]["total"] + 1e-6
        assert len(s["picks"]) == held          # every chip held, in both halves of the season
        weeks = [p["gw"] for p in s["picks"]]
        assert len(set(weeks)) == len(weeks)    # one chip per gameweek
        for p in s["picks"]:
            lo, hi = p["window"]
            assert lo <= p["gw"] <= hi and p["gw"] >= NEXT_GW
            assert p["why"]
    assert {r["gw"] for r in out["table"]} >= {p["gw"] for s in strategies for p in s["picks"]}


def test_no_chips_left(env):
    data, team, proj = env
    from dataclasses import replace

    out = build_chip_strategies(data, proj, replace(team, chips_available=[]))
    assert out["strategies"] == [] and out["notes"]


# -------------------------------------------------------- transfer plans
def test_squad_rows_carry_selling_and_purchase_prices(env):
    data, team, proj = env
    rows = squad_rows(data, proj, team)
    assert len(rows["players"]) == 15
    assert rows["bank"] == round(team.bank, 1)
    for r in rows["players"]:
        assert r["selling_price"] <= r["price"] or r["purchase_price"] is not None
        assert len(r["xpts"]) == len(rows["gws"])
    m = market_rows(data, proj)
    assert len(m["players"]) == len(data.players)


def test_check_squad_flags_budget_and_club_limit(env):
    data, team, _ = env
    assert check_squad(data, team.players, team.bank) == []
    assert any("short" in p for p in check_squad(data, team.players, -0.5))
    owned_club = int(data.players.loc[team.players[2], "team"])
    pos = data.players.loc[team.players[2], "element_type"]
    same = [int(p) for p in data.players[(data.players["team"] == owned_club)
                                         & (data.players["element_type"] == pos)].index
            if p not in team.players]
    counts = data.players.loc[team.players, "team"].value_counts()
    if counts.get(owned_club, 0) < 3 or not same:
        pytest.skip("synthetic squad has no full club to test against")
    other = next(p for p in team.players if int(data.players.loc[p, "team"]) != owned_club
                 and data.players.loc[p, "element_type"] == pos)
    squad = [same[0] if p == other else p for p in team.players]
    assert any("limit" in p for p in check_squad(data, squad, 10.0))


def test_rate_plan_scores_the_draft_against_the_squad_you_own(env):
    data, team, proj = env
    same = rate_plan(data, proj, team, team.players, team.bank, time_limit=5)
    assert same["valid"] and same["transfers"] == 0 and same["gain"] == 0
    assert 0 <= same["rating"] <= 100
    bad = rate_plan(data, proj, team, team.players[:14], team.bank)
    assert not bad["valid"] and bad["problems"]
