"""Load a manager's current FPL squad, bank, free transfers and remaining chips.

Everything here uses public endpoints (no login). Two values FPL only shows
you when logged in are reconstructed:
  * selling prices: purchase price from the transfer log (or the player's
    price at the manager's start GW), then FPL's rule: you keep half of any
    rise, rounded down to 0.1m;
  * free transfers: replayed from the gameweek history (+1 per GW, cap 5).
    A Wildcard or Free Hit keeps the number already banked and adds none.
Both can be overridden from the CLI or with a JSON squad file.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from .api import FPLClient
from .config import MAX_FREE_TRANSFERS
from .data import GameData


@dataclass
class ManagerTeam:
    players: list[int]
    bank: float                       # £m
    free_transfers: int
    chips_available: list[tuple[str, int, int]]  # (chip, start_gw, stop_gw)
    selling_price: dict[int, float] = field(default_factory=dict)
    entry_id: int | None = None
    purchase_price: dict[int, float] = field(default_factory=dict)
    gw: int | None = None             # the gameweek whose picks this squad comes from
    name: str = ""
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {"entry_id": self.entry_id, "name": self.name, "players": self.players,
                "bank": self.bank, "free_transfers": self.free_transfers,
                "chips_available": [list(c) for c in self.chips_available],
                "selling_price": {str(k): v for k, v in self.selling_price.items()}}


def selling_price(purchase: float, now: float) -> float:
    if now <= purchase:
        return now
    gain_tenths = int(round((now - purchase) * 10))
    return round(purchase + math.floor(gain_tenths / 2) / 10, 1)


def derive_free_transfers(history: dict, started_event: int, upto_gw: int,
                          accrue_on_chip: bool = False) -> int:
    """Free transfers available for gameweek ``upto_gw + 1``.

    A Wildcard or Free Hit keeps the free transfers already banked and does
    not add another. ``accrue_on_chip`` turns that weekly +1 back on.
    """
    chips = {c["event"]: c["name"] for c in history.get("chips", [])}
    per_gw = {h["event"]: h.get("event_transfers", 0) for h in history.get("current", [])}
    ft = None
    for gw in range(started_event, upto_gw + 1):
        if ft is None:          # first GW: unlimited transfers, then 1 FT next week
            ft = 1
            continue
        if chips.get(gw) in ("wildcard", "freehit"):
            if accrue_on_chip:
                ft = min(MAX_FREE_TRANSFERS, ft + 1)
            continue
        used = per_gw.get(gw, 0)
        ft = min(MAX_FREE_TRANSFERS, max(ft - used, 0) + 1)
    return ft if ft is not None else 1


def remaining_chips(windows, history: dict, next_gw: int) -> list[tuple[str, int, int]]:
    used = [(c["name"], c["event"]) for c in history.get("chips", [])]
    out = []
    for chip, start, stop in windows:
        if stop < next_gw:
            continue
        if any(n == chip and start <= e <= stop for n, e in used):
            continue
        out.append((chip, max(start, next_gw), stop))
    return out


def load_manager_team(client: FPLClient, data: GameData, entry_id: int) -> ManagerTeam:
    entry = client.entry(entry_id)
    if (entry.get("current_event") or 0) < data.next_gw - 1 and hasattr(client, "invalidate"):
        # Cached from before the last deadline: read the manager again.
        client.invalidate(f"entry/{int(entry_id)}/")
        entry = client.entry(entry_id)
    hist = client.entry_history(entry_id)
    notes = []
    current = entry.get("current_event") or (data.next_gw - 1)
    started = entry.get("started_event") or 1
    picks = client.picks(entry_id, current)
    if picks.get("active_chip") == "freehit" and current > started:
        notes.append(f"GW{current} was a Free Hit, so the squad reverts to the GW{current - 1} team.")
        squad_picks = client.picks(entry_id, current - 1)
    else:
        squad_picks = picks
    ids = [p["element"] for p in squad_picks["picks"]]
    bank = picks.get("entry_history", {}).get("bank", entry.get("last_deadline_bank", 0)) / 10.0

    # --- selling prices
    sp: dict[int, float] = {}
    paid: dict[int, float] = {}
    try:
        transfers = client.transfers(entry_id)
    except Exception:  # noqa: BLE001
        transfers = []
    fh_events = {c["event"] for c in hist.get("chips", []) if c["name"] == "freehit"}
    bought = {}
    for t in sorted(transfers, key=lambda t: (t["event"], t.get("time", ""))):
        if t["event"] in fh_events:
            continue
        bought[t["element_in"]] = t["element_in_cost"] / 10.0
    approx = 0
    for pid in ids:
        now = float(data.players.loc[pid, "price"])
        if pid in bought:
            purchase = bought[pid]
        else:
            purchase = None
            try:
                summ = client.element_summary(pid)
                rows = [h for h in summ.get("history", []) if h.get("round") == started]
                if rows:
                    purchase = rows[0]["value"] / 10.0
            except Exception:  # noqa: BLE001
                pass
            if purchase is None:
                purchase, approx = now, approx + 1
        paid[pid] = round(float(purchase), 1)
        sp[pid] = selling_price(purchase, now)
    if approx:
        notes.append(f"{approx} selling price(s) approximated by current price.")

    ft = derive_free_transfers(hist, started, current)
    chips = remaining_chips(data.chip_windows, hist, data.next_gw)
    name = f"{entry.get('name', '')} ({entry.get('player_first_name', '')} {entry.get('player_last_name', '')})".strip()
    return ManagerTeam(players=ids, bank=bank, free_transfers=ft, chips_available=chips,
                       selling_price=sp, entry_id=entry_id, name=name, notes=notes,
                       purchase_price=paid, gw=int(current))


def load_squad_file(path: str | Path, data: GameData) -> ManagerTeam:
    """JSON: {"players": [ids or web_names], "bank": 0.5, "free_transfers": 2,
    "chips_available": [["wildcard", 14, 19], ...], "selling_price": {id: price}}"""
    raw = json.loads(Path(path).read_text())
    ids = []
    for p in raw["players"]:
        if isinstance(p, int) or str(p).isdigit():
            ids.append(int(p))
        else:
            m = data.players[data.players["web_name"].str.lower() == str(p).lower()]
            if m.empty:
                raise ValueError(f"Unknown player name in squad file: {p}")
            ids.append(int(m.index[0]))
    sp = {int(k): float(v) for k, v in raw.get("selling_price", {}).items()}
    for pid in ids:
        sp.setdefault(pid, float(data.players.loc[pid, "price"]))
    chips = raw.get("chips_available")
    chips = [tuple(c) for c in chips] if chips is not None else [
        (c, max(s, data.next_gw), e) for c, s, e in data.chip_windows if e >= data.next_gw]
    return ManagerTeam(players=ids, bank=float(raw.get("bank", 0.0)),
                       free_transfers=int(raw.get("free_transfers", 1)),
                       chips_available=chips, selling_price=sp, name=raw.get("name", "squad file"))
