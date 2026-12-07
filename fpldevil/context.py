"""The gameweek build: everything that is the same for every visitor, computed once.

A build fetches the league-wide FPL data (players, fixtures, and every match
history for players who have played), fits team strength and projections for
all players, and writes three things to one directory:

    snapshot/        raw API responses, named like the offline snapshots
    context.pkl      the fitted projections, for the team API to load at start
    public/          small JSON files the website reads directly

Per-team work (lineup, transfers, leagues) then loads this context once and
only fetches the few endpoints that belong to one manager.
"""
from __future__ import annotations

import json
import pickle
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from . import __version__
from .api import FPLClient
from .data import GameData, load_game_data
from .projections import Projections, fetch_histories, project

FORMAT = 1
PUBLIC_WEEKS = 6
_GLOBAL_PREFIXES = ("bootstrap-static", "fixtures", "element-summary")


@dataclass
class GameContext:
    data: GameData
    histories: dict[int, dict]
    proj: Projections
    built_at: str
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def gw(self) -> int:
        return self.data.next_gw


def history_ids(data: GameData) -> list[int]:
    """Players whose match histories feed the minutes model: anyone who has played."""
    pl = data.players
    played = pl[(pl["minutes"].fillna(0) > 0) | (pl["starts"].fillna(0) > 0)]
    return sorted(int(pid) for pid in played.index)


def build_context(client: FPLClient, ids: list[int] | None = None) -> GameContext:
    timings: dict[str, float] = {}
    t0 = time.perf_counter()
    data = load_game_data(client)
    timings["load_game_data"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    ids = history_ids(data) if ids is None else ids
    histories = fetch_histories(client, data, ids)
    timings["fetch_histories"] = time.perf_counter() - t0

    t0 = time.perf_counter()
    proj = project(data, histories=histories)
    timings["project"] = time.perf_counter() - t0

    built = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    return GameContext(data=data, histories=histories, proj=proj, built_at=built, timings=timings)


# ------------------------------------------------------------------ writing
def save_context(ctx: GameContext, client: FPLClient, out_dir: Path | str) -> Path:
    out = Path(out_dir)
    paths = ["bootstrap-static/", "fixtures/"] + [f"element-summary/{pid}/" for pid in sorted(ctx.histories)]
    client.snapshot(out / "snapshot", paths)
    with open(out / "context.pkl", "wb") as fh:
        pickle.dump({"format": FORMAT, "version": __version__, "pandas": pd.__version__,
                     "built_at": ctx.built_at, "proj": ctx.proj}, fh)
    write_public(ctx, out / "public")
    from .brand import write_logo

    source = write_logo(out / "public" / "logo.svg")
    meta_path = out / "public" / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["logo"] = source
    meta_path.write_text(json.dumps(meta, indent=1))
    return out


def _num(x, digits: int = 2):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(v) else round(v, digits)


def public_projections(ctx: GameContext, weeks: int = PUBLIC_WEEKS) -> dict:
    data, proj = ctx.data, ctx.proj
    gws = [g for g in proj.ev.columns if g >= ctx.gw][:weeks]
    short = data.teams["short_name"] if "short_name" in data.teams.columns else None
    players = []
    for pid, row in data.players.iterrows():
        players.append({
            "id": int(pid),
            "name": str(row["web_name"]),
            "team": str(short.get(row["team"], row["team"])) if short is not None else str(row["team"]),
            "pos": str(row["pos"]),
            "price": _num(row["price"], 1),
            "status": str(row.get("status") or "a"),
            "news": str(row.get("news") or ""),
            "xmins": _num(proj.xmins.at[pid, gws[0]], 0) if gws else None,
            "xpts": [_num(proj.ev.at[pid, g]) for g in gws],
        })
    players.sort(key=lambda p: -(p["xpts"][0] or 0) if p["xpts"] else 0)
    return {"gw": ctx.gw, "gameweeks": [int(g) for g in gws], "built_at": ctx.built_at, "players": players}


def public_meta(ctx: GameContext) -> dict:
    fx = ctx.data.fixtures
    finished = int(fx["finished"].sum()) if "finished" in fx.columns else 0
    deadline = ctx.data.deadline(ctx.gw)
    return {
        "gw": ctx.gw,
        "deadline": None if deadline is None or pd.isna(deadline) else deadline.isoformat(),
        "built_at": ctx.built_at,
        "version": __version__,
        "players": int(len(ctx.data.players)),
        "histories": int(len(ctx.histories)),
        "matches_played": finished,
        "timings_s": {k: round(v, 1) for k, v in ctx.timings.items()},
    }


def write_public(ctx: GameContext, out_dir: Path | str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "meta.json").write_text(json.dumps(public_meta(ctx), indent=1))
    (out / f"projections-gw{ctx.gw}.json").write_text(json.dumps(public_projections(ctx), separators=(",", ":")))
    (out / "projections.json").write_text(json.dumps(public_projections(ctx), separators=(",", ":")))


# ------------------------------------------------------------------ reading
def load_context(build_dir: Path | str) -> GameContext:
    """Load a build. Projections come from the pickle when it matches this code, else are refitted."""
    root = Path(build_dir)
    snap = root / "snapshot"
    client = FPLClient(cache_dir=None, offline_dir=snap)
    data = load_game_data(client)
    histories = {}
    for f in snap.glob("element-summary_*.json"):
        pid = int(f.stem.split("_", 1)[1])
        histories[pid] = json.loads(f.read_text())
    proj = None
    built_at = ""
    pkl = root / "context.pkl"
    if pkl.exists():
        try:
            with open(pkl, "rb") as fh:
                saved = pickle.load(fh)
            if (saved.get("format") == FORMAT and saved.get("version") == __version__
                    and saved.get("pandas") == pd.__version__):
                proj = saved["proj"]
                built_at = saved.get("built_at", "")
        except Exception:  # noqa: BLE001
            proj = None
    if proj is None:
        proj = project(data, histories=histories)
    return GameContext(data=data, histories=histories, proj=proj, built_at=built_at)


class TeamClient(FPLClient):
    """Reads league-wide endpoints from a build's snapshot, and one manager's endpoints live.

    The FPL API sees a few small requests per team instead of a full rebuild.
    """

    def __init__(self, snapshot_dir: Path | str, **kwargs):
        super().__init__(**kwargs)
        self.snapshot_dir = Path(snapshot_dir)

    def get(self, path: str):
        if path.split("/")[0] in _GLOBAL_PREFIXES:
            from .api import path_to_filename

            f = self.snapshot_dir / path_to_filename(path)
            if f.exists():
                if path not in self._mem:
                    self._mem[path] = json.loads(f.read_text())
                return self._mem[path]
        return super().get(path)
