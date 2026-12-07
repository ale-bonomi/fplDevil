"""The fplDevil logo, kept in Figma and exported at build and server start.

The source of truth is a frame in a Figma file (``LOGO_FILE`` / ``LOGO_NODE``).
``fpldevil build`` and ``fpldevil ui`` export it as SVG through the Figma REST API
when ``FIGMA_TOKEN`` holds a personal access token (read access to file content
is enough), so a change in Figma reaches the app on the next build or restart.

Without a token, or when Figma can't be reached, the last export is used: the
copy in a build directory, then the local cache, then the copy bundled with the
package (``static/logo.svg``). ``fpldevil logo`` refreshes that bundled copy.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .api import DEFAULT_CACHE

LOGO_FILE = os.environ.get("FPLDEVIL_LOGO_FILE", "6MDln2lfuFt6gbnCJqbCY2")
LOGO_NODE = os.environ.get("FPLDEVIL_LOGO_NODE", "1:2")
BUNDLED = Path(__file__).with_name("static") / "logo.svg"
CACHED = Path(DEFAULT_CACHE) / "logo.svg"
FIGMA_API = "https://api.figma.com/v1"
MAX_BYTES = 512 * 1024

_SCRIPT = re.compile(r"<script\b.*?</script\s*>", re.I | re.S)
_FOREIGN = re.compile(r"<foreignObject\b.*?</foreignObject\s*>", re.I | re.S)
_HANDLER = re.compile(r"""\s+on[a-z]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.I)
_JS_HREF = re.compile(r"""\s+(?:xlink:)?href\s*=\s*(["'])\s*javascript:[^"']*\1""", re.I)
_SIZE = re.compile(r'<svg\b[^>]*\bwidth="([\d.]+)"[^>]*\bheight="([\d.]+)"', re.I)


def clean_svg(svg: str) -> str:
    """Make an exported SVG safe to serve and drop a full-frame background rectangle.

    Raises ``ValueError`` when the text is not an SVG document.
    """
    text = svg.strip()
    if text.startswith("<?xml"):
        text = text[text.index("?>") + 2:].lstrip()
    if not text.lower().startswith("<svg") or "</svg>" not in text.lower():
        raise ValueError("Figma did not return an SVG")
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ValueError("logo SVG is too large")
    text = _SCRIPT.sub("", text)
    text = _FOREIGN.sub("", text)
    text = _HANDLER.sub("", text)
    text = _JS_HREF.sub("", text)
    size = _SIZE.search(text)
    if size:
        w, h = size.groups()
        # A frame background exports as the first <rect> covering the whole frame.
        bg = re.compile(rf'\s*<rect width="{re.escape(w)}" height="{re.escape(h)}" fill="[^"]*"\s*/>', re.I)
        text = bg.sub("", text, count=1)
    return text + "\n"


def fetch_logo(token: str, file_key: str = LOGO_FILE, node_id: str = LOGO_NODE,
               timeout: float = 15.0, session=None) -> str:
    """Export the logo frame from Figma as SVG."""
    import requests

    http = session or requests
    r = http.get(f"{FIGMA_API}/images/{file_key}", params={"ids": node_id, "format": "svg"},
                 headers={"X-Figma-Token": token}, timeout=timeout)
    if r.status_code in (401, 403):
        raise RuntimeError("Figma refused the token. Check FIGMA_TOKEN can read the logo file.")
    r.raise_for_status()
    body = r.json()
    if body.get("err"):
        raise RuntimeError(f"Figma export failed: {body['err']}")
    url = (body.get("images") or {}).get(node_id)
    if not url:
        raise RuntimeError(f"Figma has no node {node_id} in file {file_key}")
    svg = http.get(url, timeout=timeout)
    svg.raise_for_status()
    return clean_svg(svg.text)


def _read(path: Path | None) -> str | None:
    if path is None or not path.exists():
        return None
    try:
        return clean_svg(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def resolve_logo(build_dir: str | Path | None = None, token: str | None = None,
                 cache: Path | None = CACHED, log=print) -> tuple[str, str]:
    """The logo SVG and where it came from: figma, build, cache or bundled."""
    token = token if token is not None else os.environ.get("FIGMA_TOKEN", "").strip()
    if token:
        try:
            svg = fetch_logo(token)
            if cache is not None:
                try:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    cache.write_text(svg, encoding="utf-8")
                except OSError:
                    pass
            return svg, "figma"
        except Exception as exc:  # noqa: BLE001
            if log:
                log(f"Logo: could not export from Figma ({exc}); using the last saved copy.")
    for source, path in (("build", Path(build_dir) / "public" / "logo.svg" if build_dir else None),
                         ("cache", cache), ("bundled", BUNDLED)):
        svg = _read(path)
        if svg:
            return svg, source
    raise FileNotFoundError(f"No logo found; expected {BUNDLED}")


def write_logo(out: Path | str, **kwargs) -> str:
    """Resolve the logo and write it to ``out``. Returns the source."""
    svg, source = resolve_logo(**kwargs)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(svg, encoding="utf-8")
    return source
