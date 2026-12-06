"""Thin client for the public Fantasy Premier League API.

Every endpoint is addressed by its path (e.g. ``bootstrap-static/``). Responses
are cached on disk with a TTL so repeated runs are fast and polite. If
``offline_dir`` is given, responses are read from JSON files in that directory
instead of the network (same file naming as the cache), which is how the test
suite and reproducible snapshots work.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

BASE_URL = "https://fantasy.premierleague.com/api/"
DEFAULT_CACHE = Path(os.environ.get("FPLDEVIL_CACHE", Path.home() / ".cache" / "fpldevil"))

# Seconds before a cached response is considered stale.
TTL = {
    "bootstrap-static": 10 * 60,
    "fixtures": 10 * 60,
    "element-summary": 6 * 3600,
    "entry": 10 * 60,
    "leagues-classic": 10 * 60,
    "event": 60 * 60,
}


def path_to_filename(path: str) -> str:
    return path.strip("/").replace("/", "_").replace("?", "").replace("=", "-") + ".json"


class FPLClient:
    def __init__(self, cache_dir: Path | str | None = DEFAULT_CACHE,
                 offline_dir: Path | str | None = None, delay: float = 0.15,
                 timeout: float = 20.0):
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.offline_dir = Path(offline_dir) if offline_dir else None
        self.delay = delay
        self.timeout = timeout
        self._session = None
        self._mem: dict[str, Any] = {}

    # ------------------------------------------------------------------ core
    def get(self, path: str) -> Any:
        if path in self._mem:
            return self._mem[path]
        fname = path_to_filename(path)
        if self.offline_dir is not None:
            f = self.offline_dir / fname
            if not f.exists():
                raise FileNotFoundError(f"offline data missing: {f}")
            data = json.loads(f.read_text())
        else:
            data = self._cached(path, fname)
        self._mem[path] = data
        return data

    def _cached(self, path: str, fname: str) -> Any:
        ttl = TTL.get(path.split("/")[0], 600)
        f = self.cache_dir / fname if self.cache_dir else None
        if f is not None and f.exists() and time.time() - f.stat().st_mtime < ttl:
            return json.loads(f.read_text())
        data = self._fetch(path)
        if f is not None:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(data))
        return data

    def _fetch(self, path: str) -> Any:
        import requests

        if self._session is None:
            self._session = requests.Session()
            self._session.headers["User-Agent"] = "fpldevil (+https://github.com/ale-bonomi/fplDevil)"
        last_err = None
        for attempt in range(3):
            try:
                r = self._session.get(BASE_URL + path, timeout=self.timeout)
                if r.status_code == 503:
                    raise RuntimeError("FPL API is updating (503). Try again in a few minutes.")
                r.raise_for_status()
                time.sleep(self.delay)
                return r.json()
            except Exception as e:  # noqa: BLE001
                last_err = e
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"Failed to fetch {path}: {last_err}")

    def invalidate(self, *prefixes: str) -> None:
        """Forget cached responses whose path starts with any prefix, so the next read is live.

        With no prefixes everything is forgotten. Offline snapshots are never touched.
        """
        if self.offline_dir is not None:
            return
        keep = {}
        for path, value in self._mem.items():
            if prefixes and not any(path.startswith(p.rstrip("/") + "/") or path == p for p in prefixes):
                keep[path] = value
        self._mem = keep
        if self.cache_dir is None or not self.cache_dir.exists():
            return
        names = [path_to_filename(p)[:-len(".json")] for p in prefixes]
        for f in self.cache_dir.glob("*.json"):
            if not names or any(f.stem == n or f.stem.startswith(n + "_") for n in names):
                try:
                    f.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------- endpoints
    def bootstrap(self) -> dict:
        return self.get("bootstrap-static/")

    def fixtures(self) -> list:
        return self.get("fixtures/")

    def element_summary(self, player_id: int) -> dict:
        return self.get(f"element-summary/{player_id}/")

    def entry(self, entry_id: int) -> dict:
        return self.get(f"entry/{entry_id}/")

    def entry_history(self, entry_id: int) -> dict:
        return self.get(f"entry/{entry_id}/history/")

    def picks(self, entry_id: int, gw: int) -> dict:
        return self.get(f"entry/{entry_id}/event/{gw}/picks/")

    def transfers(self, entry_id: int) -> list:
        return self.get(f"entry/{entry_id}/transfers/")

    def league_standings(self, league_id: int, page: int = 1) -> dict:
        return self.get(f"leagues-classic/{league_id}/standings/?page_standings={int(page)}")

    def event_live(self, gw: int) -> dict:
        return self.get(f"event/{gw}/live/")

    # -------------------------------------------------------------- snapshot
    def snapshot(self, out_dir: Path | str, paths: list[str]) -> None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for p in paths:
            (out / path_to_filename(p)).write_text(json.dumps(self.get(p)))
