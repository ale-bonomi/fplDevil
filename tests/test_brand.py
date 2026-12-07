import json

import pytest

from fpldevil import brand
from fpldevil.brand import BUNDLED, clean_svg, fetch_logo, resolve_logo

SVG = '<svg width="256" height="256" viewBox="0 0 256 256" xmlns="http://www.w3.org/2000/svg">' \
      '<path d="M0 0h10v10z" fill="#FF5A3C"/></svg>'


class Resp:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def test_bundled_logo_is_a_clean_svg():
    text = BUNDLED.read_text()
    assert clean_svg(text).strip() == text.strip()
    assert "#E5E5E5" not in text


def test_clean_svg_strips_scripts_handlers_and_frame_background():
    dirty = ('<?xml version="1.0"?><svg width="256" height="256" onload="alert(1)">'
             '<rect width="256" height="256" fill="#E5E5E5"/><script>alert(2)</script>'
             '<a href="javascript:alert(3)"><path d="M0 0" onclick="x()"/></a></svg>')
    out = clean_svg(dirty)
    for bad in ("<?xml", "onload", "<script", "javascript:", "onclick", "#E5E5E5"):
        assert bad not in out
    assert out.startswith("<svg") and "<path" in out
    with pytest.raises(ValueError):
        clean_svg("<html>not an svg</html>")


def test_fetch_logo_exports_the_node_as_svg():
    s = Session(Resp(body={"err": None, "images": {"1:2": "https://cdn.example/logo.svg"}}), Resp(text=SVG))
    out = fetch_logo("tok", "FILEKEY", "1:2", session=s)
    assert out.strip() == SVG
    url, kw = s.calls[0]
    assert url.endswith("/images/FILEKEY")
    assert kw["params"] == {"ids": "1:2", "format": "svg"}
    assert kw["headers"] == {"X-Figma-Token": "tok"}


def test_fetch_logo_explains_a_refused_token():
    with pytest.raises(RuntimeError, match="refused the token"):
        fetch_logo("bad", session=Session(Resp(status=403, body={})))


def test_resolve_logo_without_a_token_uses_the_saved_copies(tmp_path):
    svg, source = resolve_logo(token="", cache=tmp_path / "none.svg", log=None)
    assert source == "bundled" and svg.startswith("<svg")
    (tmp_path / "public").mkdir()
    (tmp_path / "public" / "logo.svg").write_text(SVG)
    svg, source = resolve_logo(build_dir=tmp_path, token="", cache=None, log=None)
    assert source == "build" and svg.strip() == SVG


def test_resolve_logo_prefers_figma_and_caches_it(tmp_path, monkeypatch):
    monkeypatch.setattr(brand, "fetch_logo", lambda token: clean_svg(SVG))
    cache = tmp_path / "logo.svg"
    svg, source = resolve_logo(token="tok", cache=cache, log=None)
    assert source == "figma" and cache.read_text() == svg


def test_resolve_logo_falls_back_when_figma_fails(tmp_path, monkeypatch):
    def boom(token):
        raise RuntimeError("offline")

    monkeypatch.setattr(brand, "fetch_logo", boom)
    notes = []
    svg, source = resolve_logo(token="tok", cache=tmp_path / "none.svg", log=notes.append)
    assert source == "bundled" and notes and "offline" in notes[0]


def test_build_writes_the_logo(tmp_path, monkeypatch):
    from fpldevil.api import FPLClient
    from fpldevil.context import build_context, save_context
    from tests.synthetic import generate

    monkeypatch.delenv("FIGMA_TOKEN", raising=False)
    monkeypatch.setattr(brand, "CACHED", tmp_path / "no-cache.svg")
    snap = generate(tmp_path / "api")
    client = FPLClient(cache_dir=None, offline_dir=snap)
    out = save_context(build_context(client, ids=[]), client, tmp_path / "build")
    assert (out / "public" / "logo.svg").read_text().startswith("<svg")
    assert json.loads((out / "public" / "meta.json").read_text())["logo"] in ("bundled", "cache")
