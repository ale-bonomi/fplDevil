import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

from fpldevil.state import StateError, StateStore
from fpldevil.web import host_name, make_handler, render_page


def test_store_round_trip(tmp_path):
    s = StateStore(tmp_path)
    s.update({"fpldevil-team": "123", "fpldevil-plans-123": "[1,2]"})
    again = StateStore(tmp_path)
    assert again.snapshot() == {"fpldevil-team": "123", "fpldevil-plans-123": "[1,2]"}
    again.update({"fpldevil-plans-123": None})
    assert StateStore(tmp_path).snapshot() == {"fpldevil-team": "123"}


def test_store_rejects_foreign_keys_and_bad_values(tmp_path):
    s = StateStore(tmp_path)
    with pytest.raises(StateError):
        s.update({"other": "x"})
    with pytest.raises(StateError):
        s.update({"fpldevil-team": 5})
    assert not (tmp_path / "state.json").exists()


def test_unreadable_file_is_kept_aside(tmp_path):
    (tmp_path / "state.json").write_text("{not json")
    s = StateStore(tmp_path)
    assert s.snapshot() == {}
    assert (tmp_path / "state.broken.json").read_text() == "{not json"


def test_page_embeds_state_safely(tmp_path):
    s = StateStore(tmp_path)
    s.update({"fpldevil-plans-1": '[{"title":"</script><b>x"}]'})
    html = render_page(s).decode()
    seed = html.split('<script id="fpldevil-state" type="application/json">', 1)[1].split("</script>", 1)[0]
    assert json.loads(seed) == s.snapshot()
    assert "<!--fpldevil-state-->" not in html


def test_host_name():
    assert host_name("127.0.0.1:8765") == "127.0.0.1"
    assert host_name("[::1]:8765") == "[::1]"
    assert host_name("evil.example:8765") == "evil.example"


@pytest.fixture
def server(tmp_path):
    store = StateStore(tmp_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(None, 0, "short", 1.0, store=store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, store
    srv.shutdown()
    srv.server_close()


def _post(srv, body, host="127.0.0.1", ctype="application/json"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1])
    conn.request("POST", "/api/state", body=json.dumps(body),
                 headers={"Host": host, "Content-Type": ctype})
    res = conn.getresponse()
    res.read()
    return res.status


def test_state_route_saves_to_disk(server):
    srv, store = server
    assert _post(srv, {"changes": {"fpldevil-team": "42"}}) == 200
    assert StateStore(store.path.parent).get("fpldevil-team") == "42"
    assert _post(srv, {"changes": {"fpldevil-team": None}}) == 200
    assert store.get("fpldevil-team") is None


def test_state_route_refuses_other_sites(server):
    srv, store = server
    assert _post(srv, {"changes": {"fpldevil-team": "1"}}, host="evil.example") == 403
    assert _post(srv, {"changes": {"fpldevil-team": "1"}}, ctype="text/plain") == 403
    assert _post(srv, {"changes": {"nope": "1"}}) == 400
    assert store.snapshot() == {}
