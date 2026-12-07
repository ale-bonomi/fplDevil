import pandas as pd

from fpldevil.api import FPLClient
from fpldevil.data import load_game_data
from fpldevil.squad import load_manager_team
from fpldevil.web import PAGE
from fpldevil.week import build_week, injury_record
from tests.synthetic import ENTRY_ID, generate


def test_injury_record_parses_fpl_news():
    ref = pd.Timestamp("2026-11-20", tz="UTC")
    back = injury_record("Hamstring injury - Expected back 19 Dec", "i", 0, ref)
    assert back["return"] == "Expected back 19 Dec"
    assert back["chance"] == 0
    unknown = injury_record("Knee injury - Unknown return date", "i", 0, ref)
    assert unknown["return"] == "Unknown return date"
    knock = injury_record("Knock - 50% chance of playing", "d", 50, ref)
    assert knock["label"] == "Doubtful"
    assert knock["chance"] == 50
    assert injury_record("", "a", None, ref) is None
    suspended = injury_record("Suspended until 2 Jan", "s", 0, ref)
    assert suspended["return"] == "Suspended until 2 Jan"


def test_build_week_keeps_the_current_squad(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    payload = build_week(client, ENTRY_ID, history_top=0, mode="single", time_limit=20)
    starters = [p for row in payload["rows"] for p in row]
    assert len(starters) == 11
    assert [p["armband"] for p in starters].count("C") == 1
    assert [p["armband"] for p in starters].count("V") == 1
    data = load_game_data(client)
    team = load_manager_team(client, data, ENTRY_ID)
    owned = {data.name(p) for p in team.players}
    assert {p["name"] for p in starters} <= owned
    moves = payload["transfers"]["moves"]
    assert [move["rank"] for move in moves] == list(range(1, len(moves) + 1))
    assert len(moves) <= 3
    assert [move["net"] for move in moves] == sorted((move["net"] for move in moves), reverse=True)
    for move in moves:
        assert move["out"] in owned
        assert move["in"] not in owned
    flagged = data.players.loc[list(team.players)]
    flagged = flagged[(flagged["status"] != "a") | (flagged["news"].fillna("").str.strip() != "")]
    assert {row["name"] for row in payload["injuries"]} == set(flagged["web_name"])
    board = payload["matchups"]
    assert set(board) >= {"owned", "league", "typical"}
    assert set(board["owned"]) == {"attack", "defense"}
    assert set(board["league"]) == {"attack", "defense"}
    assert set(board["owned"]["attack"]) == {"best", "worst"}
    assert set(board["owned"]["defense"]) == {"best", "worst"}
    assert payload["covers"]
    assert all("starter" in row and "sub" in row for row in payload["covers"])
    assert isinstance(payload["notes"], list)
    chips = payload["team"]["chips"]
    assert chips and {chip["name"] for chip in chips} >= {"Wildcard", "Free Hit", "Bench Boost"}
    assert all(chip["from"] <= chip["to"] for chip in chips)
    rating = payload["rating"]
    assert 0 <= rating["rating"] <= 100
    assert rating["weeks"] and rating["from"] == rating["weeks"][0]["gw"]
    channels = payload["channels"]
    assert channels is None or {"squad", "targets", "from_gw", "to_gw"} <= set(channels)
    assert payload["faces"]
    assert all(row["role"] not in ("GK", "GKP") for row in payload["faces"])


def test_page_names_the_jobs():
    page = PAGE.read_text(encoding="utf-8")
    slugs = ("home", "leagues", "rivals", "schemes", "transfer-plans", "chips", "captaincy", "horizon", "intel",
             "debrief")
    for slug in slugs:
        assert f'data-page="{slug}"' in page
        assert f'data-view="{slug}"' in page
    nav = [page.index(f'data-page="{slug}"') for slug in slugs]
    assert nav == sorted(nav), "menu order"
    for text in ("Team ID", "Your orders", "Starting XI", "Differentials", "Injuries and returns",
                 "Fixture swing", "Payback curve", "Ranked moves", "Where points leak",
                 "Moves for your strategy", "Captain quadrant", "Captain ladder", "Gap race",
                 "Rival watch", "Threats you don't own", "League template", "Attacker vs defense",
                 "Full league table", "Projected table", "League pulse", "Squads side by side",
                 "Correct your squad", "Early subs",
                 "Your matchups", "League matchups", "Best three", "Worst three", "Defenders",
                 "Midfielders and forwards", "Who they face", "Transfers in hindsight", "Captain misses"):
        assert text in page, text


def test_week_horizon_covers_six_gameweeks(tmp_path):
    client = FPLClient(offline_dir=generate(tmp_path))
    payload = build_week(client, ENTRY_ID, history_top=0, mode="single", time_limit=20)
    hz = payload["horizon"]
    assert 1 <= len(hz["gws"]) <= 6 and hz["gws"][0] == payload["gw"]
    assert len(hz["players"]) == 15
    assert sum(p["starter"] for p in hz["players"]) == 11
    owned = {p["id"] for p in hz["players"]}
    for row in hz["players"] + hz["targets"]:
        assert [c["gw"] for c in row["cells"]] == hz["gws"]
        assert abs(row["total"] - sum(c["xpts"] for c in row["cells"])) < 0.2
        for cell in row["cells"]:
            assert all(1 <= f["fdr"] <= 5 and f["venue"] in ("H", "A") for f in cell["fixtures"])
    assert hz["targets"] and not owned & {t["id"] for t in hz["targets"]}
    assert [w["gw"] for w in hz["weeks"]] == hz["gws"]
    assert abs(hz["weeks"][0]["xpts"] - payload["xpts"]) < 0.2
    assert hz["clubs"]
    for move in payload["transfers"]["moves"]:
        assert [w["gw"] for w in move["weeks"]] == hz["gws"]
        assert abs(move["weeks"][0]["gain"] - move["this"]) < 0.2
