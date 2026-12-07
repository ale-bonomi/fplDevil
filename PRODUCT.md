# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

delegated: a local page served by the existing Python package. One command opens it in the browser. No new framework. The planner stays the engine. Logging (roles, concession sides, snapshots) stays on the command line.

## Users

The person who runs this planner for their own Fantasy Premier League team. They open it around the deadline to decide the team sheet, then close it.

## Product Purpose

Turn a team ID into this week's decisions: who starts, who is captain and vice-captain, which transfers are worth watching, who is injured or due back, and how the squad's matchups look this week. Success is setting the team sheet without reading a terminal dump.

## Positioning

The page reads the squad you already own. It does not assume recommended transfers have been made. Expected points, the legal XI, and captaincy come from this planner's model. Injury text, playing chance, and return dates come from the official FPL feed, parsed the same way the projections already parse them.

## Operating Context

Local machine. The team ID is the number in the Fantasy Premier League Points URL. The solve and history download can take a minute. Re-run when the team or the gameweek changes.

## Capabilities and Constraints

- Input is a team ID. Optional offline snapshot, the same as the CLI.
- Show this gameweek's starting XI, bench order, formation, captain, and vice-captain for the current 15.
- Transfers to watch are the three best single transfers, in rank order, on the squad you already own. They are not applied to the lineup.
- Show the squad rating, the chip calendar, and which bench players cover which starters.
- Show your matchups and the league matchups for the week, including attacker-vs-defense matchups by side of the pitch and role matchups.
- Show this week's best and worst shot channels. Defenders are scored on the attack they face; attackers are weighted by their share of chances.
- Injuries and return dates come from FPL `status`, `chance_of_playing_next_round`, and `news`. The return-date parser already in projections is the source.
- Do not rebuild the optimizer, projections, or a transfer market.
- Do not move concession logging, role entry, or snapshots into the page.

## Brand Commitments

fplDevil has its own look and does not borrow Premier League or Fantasy Premier League branding: no league colours, logos, or player photos. Its look is the "war room" theme: dark plum-black, ember red, acid green for gains (see DESIGN.md). The pitch and the player cards stay, because they are how any team sheet reads.

## Evidence on Hand

Live FPL bootstrap, fixtures, entry picks, and element summaries, via `fpldevil.api`. Synthetic snapshot under `tests/synthetic.py` for offline checks. No screenshots, logos, or brand assets.

## Product Principles

- This week is the decision, and the next six gameweeks are its context: every page leads with what the projections say about them.
- One page per decision, down a vertical menu in the top left (the opposite of the official site): Home, Leagues, Rivals, Schemes, Transfer plans, Chips, Captaincy, Horizon, Intel, Debrief. Each page's headline is its finding.
- Show the data in forms that drive a choice: the player-by-gameweek heatmap, the payback curve of a transfer, the captain quadrant (rivals' armbands vs expected points), the gap race against each rival.
- The lineup is the squad you own now.
- Show the FPL news the model used, including the date it parsed, and leave unknown returns labeled unknown.
- The command line remains the place to record data and to run research.
