"""Your corrections to the squad FPL shows publicly.

FPL publishes a manager's picks only after each deadline, so transfers made
during the week, the bank they leave and the free transfers still in hand don't
show until the next deadline. A correction fills that gap:

    {"gw": 14, "players": [15 ids], "bank": 0.4, "free_transfers": 1,
     "chips_used": ["wildcard"]}

Every key except ``gw`` is optional; a missing key keeps what FPL shows. ``gw``
is the gameweek the correction was made for. Once FPL moves past it, the public
data has caught up and the correction is dropped.

A player you add is priced as bought today: purchase and selling price are his
current price. A player you keep keeps his reconstructed selling price.
"""
from __future__ import annotations

import json
from dataclasses import replace

from .config import MAX_FREE_TRANSFERS
from .data import GameData
from .squad import ManagerTeam
from .transfer_plans import check_squad


class OverrideError(ValueError):
    """A correction that can't be applied, with a sentence saying why."""


def signature(override: dict | None) -> str:
    """A stable key for caching a team built with this correction."""
    return json.dumps(override or {}, sort_keys=True)


def is_current(override: dict | None, data: GameData) -> bool:
    return bool(override) and int(override.get("gw") or 0) == int(data.next_gw)


def apply_override(team: ManagerTeam, data: GameData, override: dict | None) -> ManagerTeam:
    """``team`` with your corrections applied. Raises OverrideError on an illegal squad."""
    if not override:
        return team
    if not is_current(override, data):
        return replace(team, notes=[*team.notes,
                                    f"Your squad correction was for GW{override.get('gw')}; FPL has moved on "
                                    f"to GW{data.next_gw}, so the public squad is used."])
    players = list(team.players)
    if override.get("players") is not None:
        try:
            players = [int(p) for p in override["players"]]
        except (TypeError, ValueError) as exc:
            raise OverrideError("Players must be FPL player IDs.") from exc
    bank = float(override["bank"]) if override.get("bank") is not None else float(team.bank)
    if bank < 0 or bank > 100:
        raise OverrideError("Money in the bank must be between £0.0m and £100.0m.")
    problems = check_squad(data, players, bank)
    if problems:
        raise OverrideError(" ".join(problems))
    ft = team.free_transfers
    if override.get("free_transfers") is not None:
        ft = int(override["free_transfers"])
        if not 0 <= ft <= MAX_FREE_TRANSFERS:
            raise OverrideError(f"Free transfers must be between 0 and {MAX_FREE_TRANSFERS}.")
    used = set(override.get("chips_used") or [])
    chips = [c for c in team.chips_available if c[0] not in used]
    kept = set(team.players)
    selling = {pid: team.selling_price[pid] for pid in players if pid in kept and pid in team.selling_price}
    paid = {pid: team.purchase_price[pid] for pid in players if pid in kept and pid in team.purchase_price}
    for pid in players:
        if pid not in kept:
            price = round(float(data.players.loc[pid, "price"]), 1)
            selling[pid] = price
            paid[pid] = price
    changes = len(set(players) - kept)
    bits = []
    if changes:
        bits.append(f"{changes} transfer{'s' if changes != 1 else ''} not yet on FPL")
    if round(bank, 1) != round(float(team.bank), 1):
        bits.append(f"bank £{bank:.1f}m")
    if ft != team.free_transfers:
        bits.append(f"{ft} free transfer{'s' if ft != 1 else ''}")
    if used & {c[0] for c in team.chips_available}:
        bits.append("chips marked used")
    note = f"Using your squad correction ({', '.join(bits)})." if bits else "Using your squad correction."
    return replace(team, players=players, bank=round(bank, 1), free_transfers=ft, chips_available=chips,
                   selling_price=selling, purchase_price=paid, notes=[*team.notes, note])


def override_summary(team: ManagerTeam, base: ManagerTeam, override: dict | None, data: GameData) -> dict:
    """What the page shows about the correction: on or off, and what it changed."""
    public = {"players": [int(p) for p in base.players], "bank": round(float(base.bank), 1),
              "free_transfers": int(base.free_transfers),
              "chips": [c[0] for c in base.chips_available]}
    if not override:
        return {"active": False, "stale": False, "public": public}
    if not is_current(override, data):
        return {"active": False, "stale": True, "gw": override.get("gw"), "public": public}
    return {
        "active": True, "stale": False, "gw": int(override["gw"]),
        "out": [data.name(pid) for pid in base.players if pid not in team.players],
        "in": [data.name(pid) for pid in team.players if pid not in base.players],
        "public": public,
    }
