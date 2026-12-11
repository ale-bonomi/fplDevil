import pytest

from fpldevil import shotmaps, state


@pytest.fixture(autouse=True)
def _no_real_shots(tmp_path, monkeypatch):
    """Keep tests away from the developer's own ~/.fpldevil: StrikerAPI key, shots and roles."""
    monkeypatch.delenv(shotmaps.KEY_ENV, raising=False)
    state.use_home(tmp_path / "fpldevil-home")
    yield
    state.use_home(None)
