"""Command line interface.

    fpldevil project  [--pos MID] [--top 30] [--max-price 7.5]
    fpldevil plan     <team_id> [--mode 2|3|4|short|medium|long|single] [--horizon N]
    fpldevil lineup   <team_id> [--horizon 6]
    fpldevil rate     <team_id> [--horizon 5]
    fpldevil channels <team_id> [--horizon 3]
    fpldevil shots    setup | update | status   (shot data from your own StrikerAPI key)
    fpldevil chips    <team_id>
    fpldevil concede  "Hull City 2-0 Brighton" --side left --side center
    fpldevil roles sync
    fpldevil roles set Salah "right winger"
    fpldevil fixtures [--horizon 6]
    fpldevil matchups [--gw 15]
    fpldevil snapshot <out_dir> [--team <team_id>]
    fpldevil ui       [--port 8765] [--team <team_id>] [--build <dir>]
    fpldevil build    <out_dir>   (league-wide gameweek build for the website)

Global: --offline <dir> to read a saved snapshot instead of the live API.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .api import DEFAULT_CACHE, FPLClient
from . import shotmaps
from .state import use_home
from .channels import build_outlooks, format_outlooks, load_summary
from .concessions import format_summary, goal_rows, load_log, normalise_side, parse_scoreline, record_match
from .chips import chip_calendar
from .config import MODE_LABELS, PlannerParams, apply_plan_mode
from .data import load_game_data
from .matchups import format_matchups
from .optimizer import best_xi_points, plan_with_chips, rank_transfers
from .rating import rate_team
from .projections import fetch_histories, project, quick_candidates
from .report import (
    chip_report, fixture_difficulty_table, format_sheet, plan_report, plan_to_dict,
    projections_table, team_rating_report, week_sheet,
)
from .roles import user_path as roles_user_path, format_roles, import_squad_positions, load_roles, set_role, sync_players
from .squad import load_manager_team, load_squad_file
from .web import serve
from .team_strength import fit_team_ratings


def _client(args) -> FPLClient:
    return FPLClient(offline_dir=args.offline) if args.offline else FPLClient()


def _resolve(data, names):
    out = []
    for n in names or []:
        if str(n).isdigit():
            out.append(int(n)); continue
        m = data.players[data.players["web_name"].str.lower() == n.lower()]
        if m.empty:
            sys.exit(f"Unknown player: {n}")
        out.append(int(m.index[0]))
    return out


def _projections(client, data, extra_ids=(), history_top=150, gws=None):
    hist_ids = set(quick_candidates(data, history_top)) | set(extra_ids) if history_top else set(extra_ids)
    histories = fetch_histories(client, data, sorted(hist_ids)) if hist_ids else {}
    return project(data, gws=gws, histories=histories)


def _team(client, data, args):
    if args.squad_file:
        team = load_squad_file(args.squad_file, data)
    else:
        team = load_manager_team(client, data, int(args.team_id))
    if args.ft is not None:
        team.free_transfers = args.ft
    if args.bank is not None:
        team.bank = args.bank
    return team


def cmd_project(args):
    client = _client(args)
    data = load_game_data(client)
    proj = _projections(client, data, history_top=args.history_top)
    print(f"Projected points from GW{data.next_gw}")
    print(projections_table(data, proj, top=args.top, pos=args.pos, max_price=args.max_price,
                            horizon=args.horizon))
    if args.csv:
        proj.ev.join(proj.detail).to_csv(args.csv)
        print(f"\nFull projections written to {args.csv}")


def cmd_plan(args):
    client = _client(args)
    data = load_game_data(client)
    team = _team(client, data, args)
    proj = _projections(client, data, extra_ids=team.players, history_top=args.history_top)
    pp = PlannerParams(allow_chips=not args.no_chips)
    apply_plan_mode(pp, args.mode, len(data.remaining_gws))
    if args.horizon is not None:
        pp.horizon = min(args.horizon, len(data.remaining_gws))
    pp.time_limit = args.time_limit if args.time_limit is not None else (120.0 if args.mode == "long" else 60.0)
    if args.hit_cost is not None:
        pp.hit_cost = args.hit_cost
    gws = [g for g in data.remaining_gws][:pp.horizon]
    ev = proj.ev[gws]
    force = {}
    for spec in args.chip or []:
        name, gw = spec.split(":")
        force[int(gw)] = {"wc": "wildcard", "fh": "freehit", "bb": "bboost", "tc": "3xc"}.get(name, name)
    print(f"Team: {team.name}  |  bank £{team.bank:.1f}m  |  FT {team.free_transfers}  |  chips: "
          + (", ".join(f"{c}(GW{s}-{e})" for c, s, e in team.chips_available) or "none"))
    print(f"Mode: {MODE_LABELS[pp.mode]}, {len(gws)} gameweek{'s' if len(gws) != 1 else ''}")
    for n in team.notes:
        print(f"  note: {n}")
    print("Optimising...", flush=True)
    plan = plan_with_chips(ev, data.players, team.players, team.bank, team.free_transfers,
                           team.chips_available, team.selling_price, pp, force_chips=force,
                           banned=_resolve(data, args.ban), locked=_resolve(data, args.lock),
                           log=print if args.verbose else None)
    plan.baseline_xpts = round(sum(best_xi_points(ev[g], data.players, team.players)[0] for g in gws), 1)
    ranked = rank_transfers(ev, data.players, team.players, team.bank, team.free_transfers,
                            team.selling_price, pp, banned=_resolve(data, args.ban),
                            locked=_resolve(data, args.lock))
    print()
    print(plan_report(data, plan, proj, team.players, ranked))
    if not args.skip_chip_calendar and team.chips_available:
        print()
        cal = chip_calendar(data, proj.ev, team.players,
                            team.bank + sum(team.selling_price.get(p, data.players.loc[p, "price"]) for p in team.players),
                            team.chips_available, pp,
                            fixed={g.chip: g.gw for g in plan.gws if g.chip}, horizon_gws=gws,
                            squads_by_gw={g.gw: (g.squad if g.chip != "freehit" else
                                                 plan.gws[i - 1].squad if i else team.players)
                                          for i, g in enumerate(plan.gws)})
        print(chip_report(cal))
    if args.json:
        with open(args.json, "w") as f:
            json.dump({"team": team.to_json(), "plan": plan_to_dict(data, plan, proj, ranked)}, f, indent=2)
        print(f"\nPlan written to {args.json}")


def cmd_lineup(args):
    client = _client(args)
    data = load_game_data(client)
    team = _team(client, data, args)
    proj = _projections(client, data, extra_ids=team.players, history_top=args.history_top)
    gws = [g for g in data.remaining_gws][:args.horizon]
    print(f"Team: {team.name}  |  starting XI by expected points")
    for n in team.notes:
        print(f"  note: {n}")
    for gw in gws:
        sheet = week_sheet(data, proj, team.players, gw)
        print(f"\nGW{gw}  ({sheet.xpts:.1f} xPts with captain)")
        print("\n".join(format_sheet(data, sheet)))


def cmd_rate(args):
    client = _client(args)
    data = load_game_data(client)
    team = _team(client, data, args)
    gws = data.remaining_gws[:args.horizon]
    proj = _projections(client, data, extra_ids=team.players, history_top=args.history_top, gws=gws)
    print(f"Team: {team.name}  |  bank £{team.bank:.1f}m")
    for n in team.notes:
        print(f"  note: {n}")
    print(f"Rating GW{gws[0]}–GW{gws[-1]} against the best squad this budget can buy...", flush=True)
    rating = rate_team(proj.ev[gws], data.players, team.players, team.bank, team.selling_price)
    print()
    print(team_rating_report(data, rating))


def cmd_chips(args):
    client = _client(args)
    data = load_game_data(client)
    team = _team(client, data, args)
    proj = _projections(client, data, extra_ids=team.players, history_top=args.history_top)
    budget = team.bank + sum(team.selling_price.get(p, data.players.loc[p, "price"]) for p in team.players)
    cal = chip_calendar(data, proj.ev, team.players, budget, team.chips_available)
    print(chip_report(cal))


def _ask_sides(home, hs, away, aws) -> list[str]:
    sides = []
    for row in goal_rows(home, hs, aws, away):
        while True:
            raw = input(f"{row['conceded_by']} conceded ({row['scorer_team']} scored). "
                        f"Side of {row['conceded_by']}'s goal [l/m/r]: ")
            try:
                sides.append(normalise_side(raw))
                break
            except ValueError as e:
                print(e)
    return sides


def cmd_fixtures(args):
    client = _client(args)
    data = load_game_data(client)
    ratings = fit_team_ratings(data.players, data.teams, data.fixtures)
    gws = data.remaining_gws[:args.horizon]
    print(fixture_difficulty_table(data, ratings, gws))


def cmd_concede(args):
    path = args.file or (DEFAULT_CACHE / "concessions.json")
    if args.show or not args.scoreline:
        print(format_summary(load_log(path)))
        print(f"\n{path}")
        return
    home, hs, aws, away = parse_scoreline(args.scoreline)
    sides = list(args.side or [])
    if not sides:
        if hs + aws == 0:
            sides = []
        else:
            sides = _ask_sides(home, hs, aws, away)
    match = record_match(path, args.scoreline, sides)
    print(f"Saved {match['home']} {match['home_goals']}-{match['away_goals']} {match['away']}")
    for goal in match["goals"]:
        print(f"  {goal['conceded_by']} conceded from the {goal['side']}")
    print(path)


def cmd_roles(args):
    path = args.file or None
    shown = args.file or roles_user_path()
    if args.action == "sync":
        client = _client(args)
        data = load_game_data(client)
        added, kept = sync_players(data.players, data.teams, path)
        book = load_roles(path)
        print(f"Added {added} players, kept {kept} roles. {len(book['players'])} players; changes saved in {shown}")
        return
    if args.action == "set":
        pid, row = set_role(args.player, args.role, path)
        print(f"{row['name']} ({row['team']}) {row['fpl_pos']} -> {row['role']}  [id {pid}]")
        return
    if args.action == "import":
        applied, unmatched = import_squad_positions(args.player, path)
        print(f"Set {applied} roles; saved in {shown}")
        if unmatched:
            print(f"{len(unmatched)} names were not in the FPL list:")
            for line in unmatched:
                print(f"  {line}")
        return
    print(format_roles(load_roles(path), only_unset=args.unset, role=args.role_filter))


def cmd_channels(args):
    client = _client(args)
    data = load_game_data(client)
    team = _team(client, data, args)
    summary = load_summary(args.file) if args.file else shotmaps.current_summary(data, refresh=not args.offline)
    if summary is None:
        raise SystemExit(NO_SHOTS)
    gws = data.remaining_gws[:args.horizon]
    squad, targets, typical = build_outlooks(data, summary, team.players, gws)
    print(format_outlooks(summary, squad, targets, gws, typical))


NO_SHOTS = ("No shot data on this computer yet. Shot sides come from StrikerAPI, which fplDevil can't ship.\n"
            f"Get a free key at {shotmaps.SIGNUP_URL}, then run: fpldevil shots setup")


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    try:
        return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _fetch_shots(args, key: str) -> None:
    client = _client(args)
    data = load_game_data(client)
    first = not shotmaps.ShotCache.load().shots
    if first:
        clubs = len(shotmaps.team_codes(data))
        cost = clubs * shotmaps.SHOT_MAP_CREDITS
        print(f"First fetch: this season's shots for {clubs} clubs, one call each, about {cost} StrikerAPI credits.")
        if not _confirm("Go ahead?", args.yes):
            print("Nothing fetched.")
            return
    print("Fetching shot maps...", flush=True)
    try:
        res = shotmaps.update(shotmaps.StrikerClient(key), shotmaps.team_codes(data),
                              fixture_opponent=shotmaps.fpl_opponent_lookup(data))
    except shotmaps.StrikerError as exc:
        raise SystemExit(str(exc))
    cache = shotmaps.ShotCache.load()
    if res.first_fetch or res.new_games:
        print(f"Saved {res.new_shots} new shots from {res.new_games} matches ({res.credits} credits).")
    else:
        print(f"No new finished matches ({res.credits} credits to check).")
    print(f"Shots now run to {cache.last_date}, {len({s['game_id'] for s in cache.shots})} matches, "
          f"in {shotmaps.cache_path()}")


def cmd_shots(args):
    use_home(args.data_dir)
    if args.action == "status":
        st = shotmaps.status()
        key = "set" if st["has_key"] else f"not set (get one free at {shotmaps.SIGNUP_URL})"
        print(f"StrikerAPI key: {key}")
        if st["matches"]:
            print(f"Shots: {st['matches']} matches, up to {st['to']}, last fetched {st['fetched_at']}")
        else:
            print("Shots: none fetched yet")
        return
    if args.action == "setup":
        import getpass
        print(f"fplDevil reads shot sides from StrikerAPI. A free account ({shotmaps.SIGNUP_URL}) gives "
              "500 credits a month,\nenough for the first fetch (about 200) and every gameweek after (about 100).")
        key = getpass.getpass("Paste your StrikerAPI key (it won't show): ").strip()
        if not key:
            raise SystemExit("No key given.")
        path = shotmaps.save_key(key)
        print(f"Saved the key to {path} (readable only by you).")
    key = shotmaps.read_key()
    if not key:
        raise SystemExit(NO_SHOTS)
    _fetch_shots(args, key)


def cmd_matchups(args):
    client = _client(args)
    data = load_game_data(client)
    gw = args.gw or data.next_gw
    fx = data.fixtures[data.fixtures["event"] == gw]
    teams = set(fx["team_h"]).union(fx["team_a"])
    ids = list(data.players.index[data.players["team"].isin(teams)])
    print(f"Checking who started the previous match for {len(ids)} players...", flush=True)
    histories = fetch_histories(client, data, ids)
    print(format_matchups(data, load_roles(args.file), histories, gw))


def cmd_ui(args):
    use_home(args.data_dir)
    serve(port=args.port, offline_dir=args.offline, history_top=args.history_top,
          mode=args.mode, time_limit=args.time_limit if args.time_limit is not None else 45.0,
          open_browser=not args.no_browser, team_id=args.team, build_dir=args.build,
          state_home=args.data_dir)


def cmd_build(args):
    from .context import build_context, save_context

    client = _client(args)
    ctx = build_context(client)
    out = save_context(ctx, client, args.out_dir)
    t = ", ".join(f"{k} {v:.1f}s" for k, v in ctx.timings.items())
    print(f"GW{ctx.gw} build: {len(ctx.data.players)} players, {len(ctx.histories)} histories -> {out}")
    print(f"Timings: {t}")
    logo = json.loads((Path(out) / "public" / "meta.json").read_text()).get("logo")
    print(f"Logo: {logo} copy -> {Path(out) / 'public' / 'logo.svg'}")


def cmd_logo(args):
    """Export the logo from Figma into the copy bundled with the package."""
    import os

    from .brand import BUNDLED, LOGO_FILE, LOGO_NODE, clean_svg, fetch_logo

    token = os.environ.get("FIGMA_TOKEN", "").strip()
    if not token:
        raise SystemExit("Set FIGMA_TOKEN to a Figma personal access token that can read the logo file.")
    svg = fetch_logo(token)
    out = Path(args.out) if args.out else BUNDLED
    old = clean_svg(out.read_text()) if out.exists() else None
    out.write_text(svg, encoding="utf-8")
    state = "unchanged" if old == svg else "updated"
    print(f"Logo {state} from Figma file {LOGO_FILE} node {LOGO_NODE} -> {out}")


def cmd_snapshot(args):
    client = FPLClient()
    data = load_game_data(client)
    paths = ["bootstrap-static/", "fixtures/"]
    ids = quick_candidates(data, args.history_top)
    if args.team:
        e = client.entry(args.team)
        cur = e.get("current_event") or data.next_gw - 1
        paths += [f"entry/{args.team}/", f"entry/{args.team}/history/", f"entry/{args.team}/transfers/",
                  f"entry/{args.team}/event/{cur}/picks/"]
        if cur > 1:
            try:
                client.picks(args.team, cur - 1)
                paths.append(f"entry/{args.team}/event/{cur - 1}/picks/")
            except Exception:  # noqa: BLE001
                pass
        ids += [p["element"] for p in client.picks(args.team, cur)["picks"]]
    paths += [f"element-summary/{i}/" for i in sorted(set(ids))]
    client.snapshot(args.out_dir, paths)
    print(f"Saved {len(paths)} responses to {args.out_dir}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fpldevil", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", help="read API responses from a snapshot directory")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def team_args(p):
        p.add_argument("team_id", nargs="?", help="your FPL team ID (in the URL of your Points page)")
        p.add_argument("--squad-file", help="JSON squad file instead of a team ID")
        p.add_argument("--ft", type=int, help="override free transfers available")
        p.add_argument("--bank", type=float, help="override money in the bank (£m)")
        p.add_argument("--history-top", type=int, default=150,
                       help="download match histories for the top-N players (0 = off)")

    p = sub.add_parser("project", help="projected points table")
    p.add_argument("--pos", choices=["GKP", "DEF", "MID", "FWD", "gkp", "def", "mid", "fwd"])
    p.add_argument("--top", type=int, default=30)
    p.add_argument("--max-price", type=float)
    p.add_argument("--horizon", type=int, default=6)
    p.add_argument("--csv", help="write all projections to CSV")
    p.add_argument("--history-top", type=int, default=150)
    p.set_defaults(func=cmd_project)

    p = sub.add_parser("plan", help="transfer + chip plan for your team")
    team_args(p)
    p.add_argument("--mode", choices=["single", "2", "3", "4", "short", "medium", "long"], default="short",
                   help="single = this gameweek; 2, 3, or 4 = that many gameweeks; short = 6; medium = 12; long = the rest of the season")
    p.add_argument("--horizon", type=int, help="override how many gameweeks the mode looks ahead")
    p.add_argument("--time-limit", type=float, help="solver seconds (60, or 120 for long)")
    p.add_argument("--hit-cost", type=float)
    p.add_argument("--no-chips", action="store_true", help="never play chips in the horizon")
    p.add_argument("--chip", action="append", help="force a chip, e.g. wc:15, fh:18, bb:24, tc:24")
    p.add_argument("--ban", nargs="*", help="players never to own (name or id)")
    p.add_argument("--lock", nargs="*", help="players to keep (name or id)")
    p.add_argument("--json", help="write the plan to a JSON file")
    p.add_argument("--skip-chip-calendar", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("lineup", help="who to start each week, and the bench order")
    team_args(p)
    p.add_argument("--horizon", type=int, default=6)
    p.set_defaults(func=cmd_lineup)

    p = sub.add_parser("rate", help="score your squad out of 100 against the best squad your money can buy")
    team_args(p)
    p.add_argument("--horizon", type=int, default=5, help="gameweeks in the team rating (default 5)")
    p.set_defaults(func=cmd_rate)

    p = sub.add_parser("channels", help="shot-side matchups for your squad and transfer targets")
    team_args(p)
    p.add_argument("--horizon", type=int, default=3, help="gameweeks ahead (default 3)")
    p.add_argument("--file", help="shot summary JSON (default: built from the shots you fetched)")
    p.set_defaults(func=cmd_channels)

    p = sub.add_parser("shots", help="fetch shot maps with your own StrikerAPI key (for shot sides)")
    p.add_argument("action", choices=["setup", "update", "status"],
                   help="setup: save your key and fetch; update: fetch new matches; status: what is saved")
    p.add_argument("--yes", action="store_true", help="don't ask before the first, larger fetch")
    p.add_argument("--data-dir", help="where the key and shots are kept (default: ~/.fpldevil, or $FPLDEVIL_HOME)")
    p.set_defaults(func=cmd_shots)

    p = sub.add_parser("chips", help="season-long chip calendar")
    team_args(p)
    p.set_defaults(func=cmd_chips)

    p = sub.add_parser("concede", help="record which side of the goal a team conceded")
    p.add_argument("scoreline", nargs="?", help='e.g. "Hull City 2-0 Brighton"')
    p.add_argument("--side", action="append", help="left, center, or right, once per goal, home goals first")
    p.add_argument("--file", help="JSON file (default: the fpldevil cache)")
    p.add_argument("--show", action="store_true", help="print the totals and exit")
    p.set_defaults(func=cmd_concede)

    p = sub.add_parser("roles", help="player names and specific positions (right back, defensive midfielder)")
    p.add_argument("action", nargs="?", choices=["sync", "set", "show", "import"], default="show")
    p.add_argument("player", nargs="?", help="name or id for set, or a JSON path for import")
    p.add_argument("role", nargs="?", help='specific role, e.g. "right back" or RW')
    p.add_argument("--unset", action="store_true", help="only players who still have no specific role")
    p.add_argument("--role-filter", help="only players with this role")
    p.add_argument("--file", help="roles JSON to use instead (default: the shipped roster plus your changes in ~/.fpldevil/roles.json)")
    p.set_defaults(func=cmd_roles)

    p = sub.add_parser("fixtures", help="form-based fixture difficulty for the coming weeks")
    p.add_argument("--horizon", type=int, default=6)
    p.set_defaults(func=cmd_fixtures)

    p = sub.add_parser("matchups", help="who last week's starters face, by role")
    p.add_argument("--gw", type=int, help="gameweek (default: the next one)")
    p.add_argument("--file", help="roles JSON (default: the shipped roster plus your changes in ~/.fpldevil/roles.json)")
    p.set_defaults(func=cmd_matchups)

    p = sub.add_parser("ui", help="open this week's team sheet in the browser")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--team", type=int, help="team ID to load when the page opens")
    p.add_argument("--mode", choices=["single", "2", "3", "4", "short", "medium", "long"], default="short",
                   help="how far the transfer watchlist looks (the lineup is always this week)")
    p.add_argument("--time-limit", type=float, help="kept so older commands still parse; ranking does not use it")
    p.add_argument("--history-top", type=int, default=150)
    p.add_argument("--no-browser", action="store_true", help="do not open a browser tab")
    p.add_argument("--build", help="reuse a gameweek build directory from 'fpldevil build'")
    p.add_argument("--data-dir", help="where your team, plans and chip picks are saved "
                                      "(default: ~/.fpldevil, or $FPLDEVIL_HOME)")
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("build", help="league-wide gameweek build: snapshot, projections, public JSON")
    p.add_argument("out_dir")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("logo", help="export the logo from Figma into the bundled copy (needs FIGMA_TOKEN)")
    p.add_argument("--out", help="write here instead of fpldevil/static/logo.svg")
    p.set_defaults(func=cmd_logo)

    p = sub.add_parser("snapshot", help="save API data for offline / reproducible runs")
    p.add_argument("out_dir")
    p.add_argument("--team", type=int)
    p.add_argument("--history-top", type=int, default=150)
    p.set_defaults(func=cmd_snapshot)

    args = ap.parse_args(argv)
    if args.cmd == "roles" and args.action == "set" and not (args.player and args.role):
        ap.error("roles set needs a player and a role")
    if args.cmd == "roles" and args.action == "import" and not args.player:
        ap.error("roles import needs the path of the squad JSON")
    if args.cmd in ("plan", "chips", "lineup", "rate", "channels") and not (args.team_id or args.squad_file):
        ap.error("give a team ID or --squad-file")
    args.func(args)


if __name__ == "__main__":
    main()
