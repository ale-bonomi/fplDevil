import json

import pandas as pd
import pytest

from fpldevil.roles import effective_role, format_roles, import_squad_positions, load_roles, set_role, sync_players


def _players():
    players = pd.DataFrame([
        {"web_name": "Salah", "first_name": "Mohamed", "second_name": "Salah", "team": 1, "pos": "MID", "element_type": 3},
        {"web_name": "Gabriel", "first_name": "Gabriel", "second_name": "dos Santos", "team": 2, "pos": "DEF", "element_type": 2},
        {"web_name": "Gabriel", "first_name": "Gabriel", "second_name": "Magalhaes", "team": 2, "pos": "DEF", "element_type": 2},
    ], index=[328, 10, 11])
    teams = pd.DataFrame({"short_name": ["LIV", "ARS"]}, index=[1, 2])
    return players, teams


def test_sync_keeps_a_role_already_set(tmp_path):
    path = tmp_path / "roles.json"
    players, teams = _players()
    sync_players(players, teams, path)
    set_role("Salah", "right winger", path)
    players.loc[328, "team"] = 2
    added, kept = sync_players(players, teams, path)
    book = load_roles(path)["players"]
    assert added == 0 and kept == 1
    assert book["328"]["role"] == "RW"
    assert book["328"]["team"] == "ARS"
    assert book["10"]["role"] is None


def test_set_role_accepts_a_specific_position(tmp_path):
    path = tmp_path / "roles.json"
    sync_players(*_players(), path)
    set_role("11", "left centerback", path)
    assert load_roles(path)["players"]["11"]["role"] == "LCB"


def test_ambiguous_name_asks_for_an_id(tmp_path):
    path = tmp_path / "roles.json"
    sync_players(*_players(), path)
    with pytest.raises(ValueError, match="more than one"):
        set_role("Gabriel", "center back", path)


def test_import_matches_within_the_club(tmp_path):
    path = tmp_path / "roles.json"
    sync_players(*_players(), path)
    source = tmp_path / "squad.json"
    source.write_text(json.dumps({"players": [
        {"name": "Mohamed Salah", "club": "Liverpool", "position": "RW"},
        {"name": "Martin Odegaard", "club": "Arsenal", "position": "AM"},
    ]}))
    applied, unmatched = import_squad_positions(source, path)
    assert applied == 1
    assert unmatched == ["Martin Odegaard (Arsenal) AM"]
    assert load_roles(path)["players"]["328"]["role"] == "RW"


def test_missing_role_uses_the_fpl_position():
    assert effective_role({"role": None, "fpl_pos": "DEF"}) == "DEF"
    assert effective_role({"role": "LCB", "fpl_pos": "DEF"}) == "LCB"
    text = format_roles({"players": {"1": {"web_name": "Stone", "team": "NFO", "fpl_pos": "DEF", "role": None}}})
    assert "Stone              NFO    DEF  DEF" in text


def test_unknown_role_is_rejected(tmp_path):
    path = tmp_path / "roles.json"
    sync_players(*_players(), path)
    with pytest.raises(ValueError, match="Unknown role"):
        set_role("Salah", "libero", path)
    assert "Salah" in format_roles(load_roles(path))


def test_changes_go_to_your_own_file_not_the_shipped_roster(tmp_path, monkeypatch):
    from fpldevil import roles

    shipped = tmp_path / "shipped.json"
    shipped.write_text(json.dumps({"players": {
        "328": {"name": "Mohamed Salah", "web_name": "Salah", "team": "LIV", "fpl_pos": "MID", "role": "RW"},
        "10": {"name": "Gabriel dos Santos", "web_name": "Gabriel", "team": "ARS", "fpl_pos": "DEF", "role": None},
    }}))
    before = shipped.read_text()
    monkeypatch.setattr(roles, "BUNDLED_PATH", shipped)

    set_role("10", "left centre back", None)
    assert shipped.read_text() == before
    mine = json.loads(roles.user_path().read_text())["players"]
    assert list(mine) == ["10"] and mine["10"]["role"] == "LCB"     # only what you changed

    book = load_roles()["players"]
    assert book["10"]["role"] == "LCB" and book["328"]["role"] == "RW"


def test_a_newer_shipped_role_reaches_players_you_never_set(tmp_path, monkeypatch):
    from fpldevil import roles

    shipped = tmp_path / "shipped.json"
    row = {"name": "Gabriel dos Santos", "web_name": "Gabriel", "team": "ARS", "fpl_pos": "DEF", "role": None}
    shipped.write_text(json.dumps({"players": {"10": row}}))
    monkeypatch.setattr(roles, "BUNDLED_PATH", shipped)
    # a sync moved him in your copy, but you never gave him a role
    roles.user_path().parent.mkdir(parents=True, exist_ok=True)
    roles.user_path().write_text(json.dumps({"players": {"10": {**row, "team": "CHE"}}}))
    shipped.write_text(json.dumps({"players": {"10": {**row, "role": "LCB"}}}))   # the next release
    got = load_roles()["players"]["10"]
    assert got["role"] == "LCB" and got["team"] == "CHE"
