"""Local page for this week's team sheet.

    fpldevil ui
    fpldevil --offline snapshots/gw14 ui --team 1234567
    fpldevil ui --build builds/latest      # reuse a gameweek build (fpldevil build)

With a build, the server still checks the live FPL bootstrap every few minutes.
When the gameweek, prices or availability have moved on since the build, it
refits the projections on the live data (reusing the build's match histories),
so the page never plans a gameweek whose deadline has passed.
"""
from __future__ import annotations

import json
import threading
import time
import webbrowser
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd

from .analytics import build_analytics
from .api import FPLClient
from .brand import resolve_logo
from .chip_strategies import build_chip_strategies
from .context import GameContext, TeamClient, load_context
from .data import GameData, load_game_data
from .leagues import build_leagues, entry_leagues, league_table
from .override import OverrideError, signature
from .projections import project
from .state import StateError, StateStore
from .transfer_plans import market_rows, rate_plan
from .week import build_week

PAGE = Path(__file__).with_name("static") / "index.html"
STATE_MARKER = "<!--fpldevil-state-->"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "[::1]")
ROUTES = ("/api/week", "/api/leagues/list", "/api/leagues", "/api/leagues/table", "/api/analytics",
          "/api/chips", "/api/market", "/api/plan/rate")
LIVE_CHECK_S = 5 * 60       # how often a build is compared with the live bootstrap
TEAM_TTL_S = 20 * 60        # how long one manager's squad and projections are reused


def data_signature(data: GameData) -> tuple:
    """What has to match for projections to still be current: gameweek, prices, availability."""
    pl = data.players
    cols = [c for c in ("now_cost", "status", "chance_of_playing_next_round", "news") if c in pl.columns]
    digest = int(pd.util.hash_pandas_object(pl[cols].astype(str), index=True).sum()) if cols else 0
    return int(data.next_gw), digest


class LiveContext:
    """A build's context, refitted on live data once the FPL game has moved on."""

    def __init__(self, ctx: GameContext | None, offline_dir: str | None):
        self.ctx = ctx
        self.offline_dir = offline_dir
        self.checked = 0.0
        self.refitted_at: str | None = None
        self.lock = threading.Lock()

    def get(self, force: bool = False) -> GameContext | None:
        if self.ctx is None or self.offline_dir:
            return self.ctx
        with self.lock:
            if not force and time.time() - self.checked < LIVE_CHECK_S:
                return self.ctx
            self.checked = time.time()
            client = FPLClient()
            if force:
                client.invalidate("bootstrap-static", "fixtures")
            try:
                live = load_game_data(client)
            except Exception as exc:  # noqa: BLE001
                print(f"[ui] live check failed, keeping the GW{self.ctx.gw} build: {exc}")
                return self.ctx
            if data_signature(live) == data_signature(self.ctx.data):
                return self.ctx
            old = self.ctx.gw
            t0 = time.perf_counter()
            proj = project(live, histories=self.ctx.histories)
            self.refitted_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            self.ctx = replace(self.ctx, data=live, proj=proj, built_at=self.refitted_at,
                               timings={**self.ctx.timings, "refit": time.perf_counter() - t0})
            print(f"[ui] live data moved on (GW{old} -> GW{live.next_gw}); refitted in "
                  f"{time.perf_counter() - t0:.1f}s")
            return self.ctx


class TeamCache:
    """One manager's squad, projections and derived pages, reused between requests."""

    def __init__(self):
        self.items: dict[int, dict] = {}
        self.lock = threading.Lock()

    def get(self, team_id: int, gw: int | None = None, override: dict | None = None) -> dict | None:
        with self.lock:
            item = self.items.get(team_id)
        if item is None or time.time() - item["at"] > TEAM_TTL_S:
            return None
        if item.get("override", signature(None)) != signature(override):
            return None
        if gw is not None and int(item["data"].next_gw) != int(gw):
            return None
        return item

    def put(self, team_id: int, keep: dict) -> dict:
        keep["at"] = time.time()
        with self.lock:
            self.items[team_id] = keep
        return keep


def host_name(header: str) -> str:
    """``127.0.0.1:8765`` -> ``127.0.0.1``; ``[::1]:8765`` -> ``[::1]``."""
    header = header.strip().lower()
    if header.startswith("["):
        return header.split("]", 1)[0] + "]"
    return header.rsplit(":", 1)[0]


def render_page(store: StateStore | None) -> bytes:
    """The page, with the saved settings embedded so it can read them before it first draws."""
    html = PAGE.read_text(encoding="utf-8")
    if store is not None:
        seed = json.dumps(store.snapshot()).replace("</", "<\\/")
        html = html.replace(STATE_MARKER,
                            f'<script id="fpldevil-state" type="application/json">{seed}</script>', 1)
    return html.encode("utf-8")


def make_handler(offline_dir: str | None, history_top: int, mode: str, time_limit: float,
                 build_dir: str | None = None, ctx: GameContext | None = None, logo: str | None = None,
                 store: StateStore | None = None):
    live = LiveContext(ctx, offline_dir)
    logo_bytes = (logo or resolve_logo(build_dir, log=None)[0]).encode("utf-8")
    cache = TeamCache()

    def client_for(current: GameContext | None):
        if current is not None and build_dir:
            return TeamClient(Path(build_dir) / "snapshot", offline_dir=offline_dir)
        return FPLClient(offline_dir=offline_dir) if offline_dir else FPLClient()

    def week(team_id: int, refresh: bool = False, override: dict | None = None) -> tuple[dict, dict]:
        current = live.get(force=refresh)
        client = client_for(current)
        if refresh:
            client.invalidate(f"entry/{team_id}/", "bootstrap-static", "fixtures")
        keep: dict = {}
        payload = build_week(client, team_id, history_top=history_top, mode=mode,
                             time_limit=time_limit, ctx=current, keep=keep, override=override)
        if live.refitted_at:
            payload["data"]["refitted_at"] = live.refitted_at
        keep["week"] = payload
        keep["override"] = signature(override)
        return payload, cache.put(team_id, keep)

    def team_state(team_id: int, override: dict | None = None) -> dict:
        current = live.get()
        item = cache.get(team_id, current.gw if current is not None else None, override)
        if item is None:
            _, item = week(team_id, override=override)
        return item

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"[ui] {self.address_string()} {fmt % args}")

        def _send(self, code: int, body: bytes, content_type: str):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.split("?", 1)[0] in ("/logo.svg", "/favicon.svg"):
                self._send(200, logo_bytes, "image/svg+xml")
                return
            if self.path.split("?", 1)[0] not in ("/", "/index.html"):
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            self._send(200, render_page(store), "text/html; charset=utf-8")

        def _local_request(self) -> bool:
            """Only this computer's own page may change saved settings: the Host must be a
            loopback name (stops DNS rebinding) and the body JSON (a cross-site form cannot send
            that without a CORS preflight, which this server never answers)."""
            host = host_name(self.headers.get("Host") or "")
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            return host in LOCAL_HOSTS and ctype == "application/json"

        def _save_state(self):
            if store is None:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            if not self._local_request():
                self._send(403, json.dumps({"error": "Settings can only be saved from this computer."}).encode(),
                           "application/json")
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                raw = json.loads(self.rfile.read(length) or b"{}")
                changes = raw["changes"]
                if not isinstance(changes, dict):
                    raise TypeError
                store.update(changes)
            except (ValueError, KeyError, TypeError) as exc:
                msg = str(exc) if isinstance(exc, StateError) else "Send {\"changes\": {key: value}}."
                self._send(400, json.dumps({"error": msg}).encode(), "application/json")
                return
            except OSError as exc:
                self._send(500, json.dumps({"error": f"Could not write {store.path}: {exc}"}).encode(),
                           "application/json")
                return
            self._send(200, b'{"ok": true}', "application/json")

        def do_POST(self):
            route = self.path.split("?", 1)[0]
            if route == "/api/state":
                self._save_state()
                return
            if route not in ROUTES:
                self._send(404, b"Not found", "text/plain; charset=utf-8")
                return
            length = int(self.headers.get("Content-Length") or 0)
            try:
                raw = json.loads(self.rfile.read(length) or b"{}")
                team_id = int(raw["team_id"])
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                self._send(400, json.dumps({"error": "Enter a team ID, the number from your Points page."}).encode(),
                           "application/json")
                return
            override = raw.get("override") if isinstance(raw.get("override"), dict) else None
            try:
                current = live.get()
                if route == "/api/week":
                    payload, _ = week(team_id, refresh=bool(raw.get("refresh")), override=override)
                elif route == "/api/chips":
                    item = team_state(team_id, override)
                    if "chips" not in item:
                        item["chips"] = build_chip_strategies(item["data"], item["proj"], item["team"])
                    payload = item["chips"]
                elif route == "/api/market":
                    item = team_state(team_id, override)
                    if "market" not in item:
                        item["market"] = market_rows(item["data"], item["proj"])
                    payload = item["market"]
                elif route == "/api/plan/rate":
                    item = team_state(team_id, override)
                    squad = [int(x) for x in (raw.get("squad") or [])]
                    transfers = raw.get("transfers")
                    payload = rate_plan(item["data"], item["proj"], item["team"], squad,
                                        float(raw.get("bank") or 0.0),
                                        int(transfers) if transfers is not None else None)
                elif route == "/api/leagues/list":
                    payload = {"leagues": entry_leagues(client_for(current), team_id)}
                elif route == "/api/leagues/table":
                    payload = league_table(client_for(current), int(raw["league_id"]), int(raw.get("page") or 1))
                elif route == "/api/leagues":
                    ids = [int(x) for x in (raw.get("league_ids") or [])]
                    nemesis = raw.get("nemesis")
                    payload = build_leagues(client_for(current), team_id, ids,
                                            strategy=str(raw.get("strategy") or "medium"),
                                            horizon=int(raw.get("horizon") or 3), history_top=history_top,
                                            nemesis=int(nemesis) if nemesis else None, ctx=current,
                                            override=override)
                else:
                    payload = build_analytics(client_for(current), team_id, ctx=current)
            except OverrideError as exc:
                self._send(400, json.dumps({"error": f"Squad correction: {exc}", "override": True}).encode(),
                           "application/json")
                return
            except Exception as exc:  # noqa: BLE001
                self._send(400, json.dumps({"error": str(exc)}).encode(), "application/json")
                return
            self._send(200, json.dumps(payload).encode(), "application/json")

    return Handler


def serve(port: int = 8765, offline_dir: str | None = None, *, history_top: int = 150,
          mode: str = "short", time_limit: float = 45.0, open_browser: bool = True,
          team_id: int | None = None, build_dir: str | None = None,
          state_home: str | None = None) -> None:
    if not PAGE.exists():
        raise SystemExit(f"Missing {PAGE}")
    ctx = None
    if build_dir:
        ctx = load_context(build_dir)
        print(f"Loaded the GW{ctx.gw} build from {build_dir} ({len(ctx.histories)} player histories)")
    logo, logo_source = resolve_logo(build_dir)
    print(f"Logo: {logo_source} copy")
    store = StateStore(state_home)
    server = ThreadingHTTPServer(("127.0.0.1", port),
                                 make_handler(offline_dir, history_top, mode, time_limit, build_dir, ctx,
                                              logo=logo, store=store))
    url = f"http://127.0.0.1:{port}/"
    if team_id:
        url += f"?team={int(team_id)}"
    print(f"This week: {url}")
    print(f"Your team, plans and chip picks are saved in {store.path}")
    print("Ctrl-C to stop. Concession logs, roles and snapshots stay on the command line.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
