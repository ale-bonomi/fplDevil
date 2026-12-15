import json

from fpldevil.analytics import build_analytics
from fpldevil.api import FPLClient
from fpldevil.leagues import build_leagues, entry_leagues, rival_weight, tilted
from tests.synthetic import ENTRY_ID, NEXT_GW, generate


def test_tilt_and_weight():
    assert tilted(10, 0.9, "medium") == 10
    assert tilted(10, 0.9, "safe") > tilted(10, 0.1, "safe")
    assert tilted(10, 0.1, "aggressive") > tilted(10, 0.9, "aggressive")
    assert rival_weight(0) == 1
    assert rival_weight(10) > rival_weight(40) > rival_weight(80)
    assert rival_weight(-20) == rival_weight(20)


def test_entry_leagues_put_private_first(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    rows = entry_leagues(client, ENTRY_ID)
    assert rows[0]["id"] == 501 and rows[0]["private"]
    assert not rows[-1]["private"]


def test_build_leagues_reads_rivals_and_suggests_moves(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    safe = build_leagues(client, ENTRY_ID, [501], strategy="safe", history_top=0)
    assert safe["rival_count"] == 11
    assert safe["used"][0]["name"] == "Synthetic League"
    assert sum(1 for row in safe["template"] if row["pos"] == "GKP") <= 2
    assert all(0 <= row["share"] <= 1 for row in safe["template"])
    gaps = [abs(r["gap"]) for r in safe["rivals"]]
    assert gaps == sorted(gaps) and len(gaps) == safe["rival_count"]
    assert all(not row["owned"] for row in safe["threats"])
    for move in safe["moves"]:
        assert move["out"]["owned"] and not move["in"]["owned"]
        assert move["in"]["pos"] == move["out"]["pos"]
        assert move["gain"] > 0 and move["points"] > 0
        assert move["in"]["fixtures"] and move["in"]["run"] and move["out"]["run"]
        assert move["timing"]["when"] in {"early", "late", "any"}
    bold = build_leagues(client, ENTRY_ID, [501], strategy="aggressive", history_top=0)
    if safe["moves"] and bold["moves"]:
        assert (sum(m["in"]["share"] for m in safe["moves"]) / len(safe["moves"])
                >= sum(m["in"]["share"] for m in bold["moves"]) / len(bold["moves"]))
    n = len(safe["your_weeks"])
    assert n == safe["to_gw"] - safe["from_gw"] + 1
    assert all(len(r["weeks"]) == n for r in safe["rivals"])
    assert all(0 <= c["cap_share"] <= 1 and c["edge"] <= c["next"] + 1e-9 for c in safe["captaincy"])
    assert len(safe["differentials"]) == 15
    assert all(0 <= d["owners"] <= safe["rival_count"] for d in safe["differentials"])
    json.dumps(safe)


def test_build_analytics_scores_transfers_and_captains(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    out = build_analytics(client, ENTRY_ID)
    transfers = out["transfers"]
    assert transfers["count"] == 3 and transfers["judged"] == 3
    first = min(transfers["rows"], key=lambda r: r["gw"])
    assert first["gw"] == 3 and first["from"] == 3 and first["to"] == NEXT_GW - 1
    assert first["delta"] == first["in_points"] - first["out_points"]
    assert transfers["delta"] == sum(r["delta"] for r in transfers["rows"])
    assert transfers["net"] == transfers["delta"] - transfers["hits"]
    caps = out["captains"]
    assert caps["weeks"] >= 1
    for row in caps["rows"]:
        assert row["lost"] >= 0
        assert row["lost"] == (row["best_points"] - row["points"]) * (row["multiplier"] - 1)
    assert any(row["multiplier"] == 3 for row in caps["rows"] if row["gw"] == 8)
    assert [w["gw"] for w in out["season"]] == list(range(1, NEXT_GW))
    json.dumps(out)


def test_nemesis_chance_follows_the_table():
    from fpldevil.nemesis import Duel, chance
    x = {1: 10.0, 2: 10.0, 3: 10.0}
    # You start 1, they start 2. Swapping 1 for their 2 cuts variance.
    ahead = Duel(x, {1: 1}, {2: 1}, gap=-20)
    behind = Duel(x, {1: 1}, {2: 1}, gap=20)
    assert ahead.z() > 0 > behind.z()
    assert 0.5 < chance(ahead.z()) < 1 and 0 < chance(behind.z()) < 0.5
    cover_ahead = ahead.z(*ahead.swap(1, 2))
    cover_behind = behind.z(*behind.swap(1, 2))
    diff_behind = behind.z(*behind.swap(1, 3))
    assert cover_ahead > ahead.z()          # ahead: copy them
    assert diff_behind > cover_behind       # behind: back a differential
    # The rest of the season keeps a trailing team alive.
    season = Duel(x, {1: 1}, {2: 1}, gap=20, rest_var=400)
    assert behind.z() < season.z() < 0


def test_build_leagues_with_far_nemesis(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    out = build_leagues(client, ENTRY_ID, [501], history_top=0, nemesis=2011)
    nem = out["nemesis"]
    assert nem["id"] == 2011 and nem["name"] == "Rival 11"
    assert nem["gap"] == 80 and nem["mode"] == "hunt"
    assert 0.001 < nem["chance"] < 0.5
    assert nem["final_gw"] == 38
    rec = nem["record"]
    assert rec["won"] + rec["lost"] + rec["drawn"] == NEXT_GW - 1
    for move in nem["moves"]:
        assert move["out"]["owned"] and not move["in"]["owned"]
        assert move["in"]["pos"] == move["out"]["pos"]
        assert move["lift"] > 0
    assert sum(1 for c in nem["captains"] if c["current"]) <= 1
    assert all(w["edge"] < 0 for w in nem["their_weapons"])
    assert all(w["edge"] > 0 for w in nem["your_weapons"])
    json.dumps(out)
    near = build_leagues(client, ENTRY_ID, [501], history_top=0, nemesis=2005)
    assert near["nemesis"]["gap"] == -3
    mine = build_leagues(client, ENTRY_ID, [501], history_top=0, nemesis=ENTRY_ID)
    assert mine["nemesis"] is None and any("own team" in n for n in mine["notes"])


def test_medium_strategy_ranks_like_schemes(tmp_path):
    from fpldevil.week import build_week

    client = FPLClient(offline_dir=generate(tmp_path))
    league = build_leagues(client, ENTRY_ID, [501], strategy="medium", horizon=6, history_top=0)
    week = build_week(client, ENTRY_ID, history_top=0)
    schemes = week["transfers"]["moves"]
    if schemes:
        top = league["moves"][0]
        assert (top["out"]["id"], top["in"]["id"]) == (schemes[0]["out_id"], schemes[0]["in_id"])
    for move in schemes:
        assert move["timing"]["tag"]
        assert len(move["in_fixtures"]) == len(move["weeks"])
