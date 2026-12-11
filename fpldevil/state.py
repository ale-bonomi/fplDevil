"""What the site remembers between runs: your team ID, transfer plans, chip picks, nemesis.

It lives in one JSON file on your own computer (``~/.fpldevil/state.json`` unless
``FPLDEVIL_HOME`` says otherwise), so it survives clearing the browser, switching
browsers, and upgrading fplDevil. Keys and values are the strings the page stores;
the file is plain JSON, so it can be backed up or copied to another machine.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

DEFAULT_HOME = Path(os.environ.get("FPLDEVIL_HOME") or Path.home() / ".fpldevil")
_home: Path | None = None


def use_home(path: Path | str | None) -> None:
    """Keep everything fplDevil saves under this folder (``--data-dir``); None goes back to the default."""
    global _home
    _home = Path(path) if path else None


def home() -> Path:
    """The folder fplDevil saves to: ``--data-dir`` if given, else $FPLDEVIL_HOME, else ~/.fpldevil."""
    return _home or DEFAULT_HOME
KEY_PREFIX = "fpldevil-"
MAX_KEY = 200
MAX_VALUE = 1_000_000       # one key's value, in characters
MAX_KEYS = 2_000


class StateError(ValueError):
    """A write the store refuses: not one of the page's keys, or too big."""


class StateStore:
    """A small key/value store backed by one JSON file, written atomically."""

    def __init__(self, home_dir: Path | str | None = None):
        self.path = Path(home_dir or home()) / "state.json"
        self.lock = threading.Lock()
        self.items: dict[str, str] = self._read()

    def _read(self) -> dict[str, str]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            # Keep the unreadable file for the user to look at rather than overwriting it.
            backup = self.path.with_suffix(".broken.json")
            try:
                self.path.replace(backup)
                print(f"[state] {self.path} could not be read ({exc}); moved it to {backup}")
            except OSError:
                print(f"[state] {self.path} could not be read ({exc})")
            return {}
        items = raw.get("items") if isinstance(raw, dict) else None
        if not isinstance(items, dict):
            return {}
        return {str(k): str(v) for k, v in items.items() if isinstance(v, str)}

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "items": self.items}, indent=1, sort_keys=True),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def snapshot(self) -> dict[str, str]:
        with self.lock:
            return dict(self.items)

    def get(self, key: str) -> str | None:
        with self.lock:
            return self.items.get(key)

    def update(self, changes: dict) -> None:
        """Apply ``{key: value}`` changes in one write; a ``None`` value removes the key."""
        for key, value in changes.items():
            if not isinstance(key, str) or not key.startswith(KEY_PREFIX) or len(key) > MAX_KEY:
                raise StateError(f"Not a fplDevil setting: {key!r}")
            if value is not None and (not isinstance(value, str) or len(value) > MAX_VALUE):
                raise StateError(f"Value for {key} must be text under {MAX_VALUE} characters")
        with self.lock:
            merged = dict(self.items)
            for key, value in changes.items():
                if value is None:
                    merged.pop(key, None)
                else:
                    merged[key] = value
            if len(merged) > MAX_KEYS:
                raise StateError(f"Too many saved settings (limit {MAX_KEYS})")
            if merged == self.items:
                return
            previous, self.items = self.items, merged
            try:
                self._write()
            except OSError:
                self.items = previous
                raise
