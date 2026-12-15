# fplDevil

Expected-points model, transfer optimizer and chip planner for **Fantasy Premier League** (2026/27 rules).

![fplDevil Home: next six gameweeks for your team, this week's orders and differentials](docs/screenshots/home.png)

Type in your FPL team ID and it opens a site on your own computer that plans your transfers, captain and chips. **It never asks for your FPL password**: it only reads the public data anyone can see for your team ID, and everything it saves stays on your machine.

What it does:

1. **Project points** for every player in every remaining gameweek from live FPL data (xG, xA, minutes, defensive contributions, saves, bonus, fixture difficulty, injuries, blanks and doubles).
2. **Recommend this week's moves**: transfers (or roll), hits, captain/vice, starting XI and bench order.
3. **Plan the next N gameweeks** with an exact mixed-integer optimizer: free-transfer banking (max 5), −4 hits, selling prices, budget, 3-per-club, formations.
4. **Time your chips**, both short and long term: Wildcard, Free Hit, Bench Boost and Triple Captain, across both chip sets (first set expires at the GW19 deadline).

| Transfers with payback curves | Chip strategies | League gap race |
|---|---|---|
| ![Transfers page: payback curve for a ranked transfer](docs/screenshots/transfers.png) | ![Chips page: three chip strategies across the season](docs/screenshots/chips.png) | ![Leagues page: projected lead over each rival](docs/screenshots/leagues.png) |

<sub>Rival, manager and league names in the screenshots are replaced with placeholders.</sub>

Setup takes a couple of minutes: see Quick start below.

## Quick start (beta)

Install [uv](https://docs.astral.sh/uv/), a Python installer that brings its own Python, so you don't need Python set up first. Pick one:

- **Apple silicon Mac with Homebrew:** `brew install uv`
- **Windows:** `winget install --id=astral-sh.uv -e`
- **Intel Mac, Linux, or no Homebrew:** download uv's official installer, then run it. You can open `uv-install.sh` in a text editor first to see what it does.

  ```bash
  curl -LsSf https://astral.sh/uv/install.sh -o uv-install.sh
  ```

  ```bash
  sh uv-install.sh
  ```

  (Homebrew no longer supports Intel Macs, so `brew install uv` there builds it from source, which is slow and may fail.)

Close and reopen the terminal, then install fplDevil and start it:

```bash
uv tool install --python 3.12 git+https://github.com/ale-bonomi/fplDevil.git
```

```bash
fpldevil ui
```

If the terminal says `fpldevil: command not found`, run `uv tool update-shell`, then open a new terminal window.

Your browser opens the site. Type your team ID (the number in the URL of your FPL "Points" page, `fantasy.premierleague.com/entry/<ID>/event/14`) and press Go. The first load takes a minute while it downloads the season's data; after that it's quick.

Run `fpldevil ui` whenever you want it, and press Ctrl-C in the terminal to stop it. To get the latest version:

```bash
uv tool upgrade fpldevil
```

To install a specific release instead of the latest code, add `@<tag>` to the URL, for example `git+https://github.com/ale-bonomi/fplDevil.git@v0.1.0`. `fpldevil --version` says which one you have. Already use [pipx](https://pipx.pypa.io)? `pipx install git+https://github.com/ale-bonomi/fplDevil.git` works too, with Python 3.10 or newer.

### Optional: shot sides (free StrikerAPI key)

The Intel page can show which side each attacker shoots from and which side each defense leaks. That comes from [StrikerAPI](https://strikerapi.com/data/premier-league-shot-data) shot maps, which fplDevil can't ship, so it fetches them with your own key. Everything else works without one.

1. Make a free account at [strikerapi.com](https://strikerapi.com/signup) (no card) and create an API key on its dashboard.
2. Run this and paste the key when it asks:

   ```bash
   fpldevil shots setup
   ```

The free plan gives 500 credits a month. The first fetch costs about 200 (one call for each club's season so far). After that the site fetches only matches that have finished since, about 100 credits a gameweek, and spends nothing when there's nothing new. `fpldevil shots status` says what you have, and `fpldevil shots update` fetches by hand.

Found a bug or have an idea? [Open an issue](https://github.com/ale-bonomi/fplDevil/issues).

### Where your data lives

Everything stays on your own computer:

- `~/.fpldevil/state.json` holds what the site remembers: your team ID, saved transfer plans, chip picks, the leagues you read, your archnemesis, and any squad correction you made on Home (transfers, bank or free transfers FPL does not show until the deadline). It's plain JSON, so you can back it up or copy it to another computer. Use `fpldevil ui --data-dir <folder>` or set `FPLDEVIL_HOME` to keep it somewhere else.
- `~/.fpldevil/roles.json` holds any specific roles you set with `fpldevil roles`. Only your changes are saved there; the rest comes with fplDevil.
- `~/.fpldevil/strikerapi.key` and `~/.fpldevil/shots/` hold your StrikerAPI key (readable only by you) and the shot maps fetched with it, if you set that up. The `STRIKERAPI_API_KEY` environment variable works instead of the key file.
- `~/.cache/fpldevil` caches responses from the FPL site. It's safe to delete.

Plans saved by an older version in your browser are copied into `state.json` the first time you open the new version.

## Install for development

```bash
git clone https://github.com/ale-bonomi/fplDevil.git && cd fplDevil
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Python 3.10+. Dependencies are only `numpy`, `pandas`, `scipy` (its bundled HiGHS solver does the optimisation) and `requests`.

## Usage

Everything the site does is also available from the command line. A sample run:

```
$ fpldevil plan 1234567

Team: Example FC  |  bank £0.4m  |  FT 2  |  chips: wildcard(GW14-19), freehit(GW14-19), ...

=== GW14: what to do now ===
  OUT Player A (ABC MID £7.5)  ->  IN Player B (XYZ MID £8.0)   (+1.4 xPts this week, +5.4 later)  XYZ(H) 2
  Captain: ...   Vice: ...
  Starting XI: ...
  Bench (order): ...

=== Rolling plan (re-run every week; later weeks are provisional) ===
  GW14: FT 2, Player A -> Player B | C: ... | xPts 58.1
  GW15: FT 2, roll | ...
  GW16 [Free Hit]: ...

=== Season chip calendar (long-term) ===
      doubles blanks tc_player tc_gain bb_gain bb_gain_after_wc fh_gain wc_gain
GW14 ...
Suggested chip timing:
  Free Hit        GW16   (window GW14-19)
  Triple Captain  GW25   (window GW20-38)
  ...
```

Your team ID is the number in the URL of your FPL "Points" page: `fantasy.premierleague.com/entry/<ID>/event/14`.

```bash
# Transfer + chip plan. Default is short term (6 gameweeks).
fpldevil plan 1234567
fpldevil plan 1234567 --mode single              # this gameweek only
fpldevil plan 1234567 --mode 3                   # next 3 gameweeks (also 2 or 4)
fpldevil plan 1234567 --mode medium              # 12 gameweeks
fpldevil plan 1234567 --mode long                # every remaining gameweek
fpldevil plan 1234567 --horizon 8 --ft 2          # override the mode's length
fpldevil plan 1234567 --chip fh:16 --chip bb:25   # force chips (wc / fh / bb / tc)
fpldevil plan 1234567 --ban Haaland --lock Salah  # by web name or player id
fpldevil plan 1234567 --no-chips --json plan.json

# Season-long chip calendar only
fpldevil chips 1234567

# The site in the browser, starting on Home: next-six-GW horizon, transfers with payback curves,
# transfer plans at your real selling prices (saved, rated, archived when you pick one),
# three chip strategies with a next-chip reminder, captaincy quadrant, league tables and gap race, archnemesis head to head,
# matchups and a debrief of past calls. Plans and chip picks are saved in ~/.fpldevil/state.json.
fpldevil ui
fpldevil ui --team 1234567

# Who to start, and the bench order if someone does not play
fpldevil lineup 1234567
fpldevil lineup 1234567 --horizon 6

# Squad rating out of 100. 100 is the best 15 your squad value can buy.
fpldevil rate 1234567
fpldevil rate 1234567 --horizon 5

# Where your players shoot, and targets with two or more open flanks in the next 3 weeks.
# Needs shot maps from your own StrikerAPI key (see "Optional: shot sides" above).
fpldevil shots setup      # save the key and fetch this season's shots
fpldevil shots update     # fetch matches finished since
fpldevil channels 1234567

# Which side of the goal a team conceded. Left is the conceding team's left.
fpldevil concede "Hull City 2-0 Brighton" --side left --side center
fpldevil concede --show

# Specific roles. Names come from FPL; the role is one you set. Changes are saved in ~/.fpldevil/roles.json.
fpldevil roles sync
fpldevil roles import squad_positions.json
fpldevil roles set Salah "right winger"
fpldevil roles show --unset

# Starters from each club's previous match, and who they face
fpldevil matchups

# Projections table / CSV
fpldevil project --pos MID --max-price 8 --top 20
fpldevil project --csv projections.csv

# Save a snapshot of the API, then run against it offline (reproducible)
fpldevil snapshot snapshots/gw14 --team 1234567
fpldevil --offline snapshots/gw14 plan 1234567
```

No team ID? Use a squad file:

```json
{"players": ["Raya", "Gabriel", "Salah", "..."], "bank": 0.5, "free_transfers": 2,
 "chips_available": [["freehit", 14, 19], ["wildcard", 20, 38]],
 "selling_price": {"328": 14.6}}
```
`fpldevil plan --squad-file my_team.json`

Try it without network access on synthetic data:
```bash
python -m tests.synthetic /tmp/fpl-demo
fpldevil --offline /tmp/fpl-demo plan 999
```

## Gameweek build (for the website)

Most of the work is the same for every manager: the league-wide data, team strength, and projections for every player. `fpldevil build` does that once and writes it to a directory, so a page for one team only fetches that manager's few endpoints and reuses the rest.

```bash
fpldevil build builds/latest          # snapshot/, context.pkl, public/*.json
fpldevil ui --build builds/latest     # the local page, served from that build
python scripts/time_team.py builds/latest 1234567   # how long one team takes
```

`public/meta.json` and `public/projections.json` are the files the website reads. The [Gameweek build](.github/workflows/gameweek-build.yml) workflow runs this every morning on GitHub Actions and keeps the output as an artifact.

### Logo from Figma

The logo lives in a Figma file (`fpldevil/brand.py` names the file and frame). With `FIGMA_TOKEN` set to a Figma personal access token that can read that file, `fpldevil build` and `fpldevil ui` export it as SVG, so an edit in Figma shows up on the next build or server restart. Without a token, or offline, they use the copy in `fpldevil/static/logo.svg`. Run `fpldevil logo` to refresh that copy, and add the token as the `FIGMA_TOKEN` repository secret for the Gameweek build.

## How it works

### 1. Points model (`projections.py`, `team_strength.py`)

**Team strength.** A Poisson goals model (`goals ~ exp(mu + home + attack_i + defence_j)`) is fitted to this season's results with recency weighting and ridge shrinkage, then blended with an xG-based rating built from FPL's own player expected-goals data, which is much less noisy than goals early on. For any fixture this gives each side's expected goals for and against.

**Per-90 rates.** For each player: xG, xA, bonus, saves, defensive contributions and cards per 90. Each is shrunk toward a prior fitted by position *and price* (a £12m forward with 200 minutes isn't treated like a £4.5m one). Rates are scaled per fixture by `team expected goals in this fixture / team average`, so a striker's xG rises at home to a weak defence.

**Minutes.** Start probability, P(60+ | start), sub-appearance probability and minutes per start. These come from recency-weighted match histories (downloaded for the top ~150 players plus your squad) and fall back to season totals. FPL injury flags and `chance_of_playing_next_round` are applied. Return dates in the news text ("Expected back 19 Dec", "Suspended until ...") zero the player until then. Unknown-return injuries ramp back gradually. The second game of a double gets a small rotation discount.

**Scoring** (2026/27): appearance 1/2, goals 10/6/5/4 (GK/DEF/MID/FWD), assist 3, clean sheet 4/4/1/0 (only with 60+ mins), −1 per 2 conceded (GK/DEF), 1 per 3 saves, defensive contribution +2 at 10 CBIT (DEF) / 12 CBIRT (MID/FWD), cards. Count stats use Poisson expectations (e.g. `E[floor(saves/3)]`, `P(no goals while on pitch)`). Defensive contributions use a negative binomial because they're overdispersed. Blanks score 0 and doubles sum both fixtures. All rules live in `config.py`.

### 2. Transfer optimizer (`optimizer.py`)

A mixed-integer program solved with HiGHS. `--mode` chooses how far it looks:

| mode | gameweeks | later weeks |
|---|---|---|
| `single` | this one | ignored. This is also how a Free Hit squad is chosen |
| `2`, `3`, `4` | that many | discounted by 0.95 per week |
| `short` | 6 (default) | discounted by 0.88 per week |
| `medium` | 12 | discounted by 0.94 per week |
| `long` | the rest of the season | discounted by 0.97 per week |

`--horizon` overrides the length. In every mode the solver has:

- variables per player/GW: in squad, in XI, captain, transferred in/out, plus Triple Captain and Bench Boost variables in eligible weeks
- exact rules: 15-man squad 2/5/5/3, valid formation, max 3 per club, budget using your real **selling prices** (half of any rise, rounded down), free transfers +1/week capped at 5, −4 per extra transfer, Wildcard makes the week's transfers free, one chip per week, chip windows
- objective: discounted xPts for the XI and captain, plus chip effects and a small weight on bench players (auto-subs), minus hits, plus a value for free transfers still banked at the end. Single-gameweek mode does not pay you for banking a transfer

**Free Hit** is a one-week squad. The players are chosen to maximise that gameweek only: a goalkeeper who scores later, or who looks good on FPL's published `ep_next`, is not brought in for this week. The real squad is frozen and restored the week after. FPL's `ep_next` is stored and not used, because it barely moves from this week's published number and does not follow the fixture.

Re-run every week. Only this week's moves are firm, and the later weeks show where the plan is heading.

### 3. Long-term chip calendar (`chips.py`)

A 6-week horizon is too short to place chips, so every remaining gameweek is scored for each chip:

| chip | score for a gameweek |
|---|---|
| Triple Captain | xPts of the best captain option (the extra 1×) |
| Bench Boost | xPts of your bench, or of a wildcard-built bench if a Wildcard comes 1–3 GWs before |
| Free Hit | best one-week squad within your budget minus the best XI your squad can field (big on blanks) |
| Wildcard | gap between your squad and the best squad over the next 6 GWs, minus what ~1 FT/week would recover |

Each chip you still hold is then assigned to a week by exhaustive search within its window, with one chip per week and WC→BB synergy. Each week is scored against the squad the short-term plan will own then. Chips the optimizer plays inside its horizon are pinned. The calendar flags blank/double gameweeks, unscheduled (postponed) fixtures that will create future doubles, and first-half chips about to expire.

## Data sources

- **FPL API** (`fantasy.premierleague.com/api`): players, prices, fixtures, your squad and transfer history, live gameweek data. Fetched at run time and cached.
- **Shot maps**: [StrikerAPI](https://strikerapi.com/data/premier-league-shot-data), fetched by each user with their own key and kept on their own computer. StrikerAPI's [terms](https://strikerapi.com/terms) don't allow passing its data on as a file, so none is included here.
- **Cup and European fixtures**: ESPN's public scoreboard (`site.api.espn.com`), read for the League Cup, FA Cup, Champions League, Europa League and Conference League between now and the deadline, so transfer advice can say to wait until after a midweek game. If it can't be read, the advice says so.
- **Squad positions**: `data/premier_league_senior_squad_positions_2026_27.json` lists players from the Premier League's registered 2026/27 squad lists. The tactical role for each player is an editorial call, not an official position.
- **Backtests** (`scripts/backtest_*.py`, not part of the app): past seasons' gameweek data from [vaastav/Fantasy-Premier-League](https://github.com/vaastav/Fantasy-Premier-League) and results from [football-data.co.uk](https://www.football-data.co.uk). Downloaded when the scripts run; nothing is stored in this repository.

## Assumptions and limitations

- **Selling prices and free transfers** aren't in the public API, so they're reconstructed from your transfer log and gameweek history. Check them against the FPL site and pass `--ft` / `--bank` if they differ. Transfers you've already made for the upcoming GW are not visible until its deadline.
- A Wildcard or Free Hit keeps the free transfers you already had. It does not grant the usual extra one (`PlannerParams.ft_accrue_on_chip` turns that bonus back on).
- One-off FPL top-ups (e.g. extra FTs granted mid-season) aren't detected: use `--ft`.
- Second-half Bench Boost / Triple Captain picks are provisional until cup rounds fix the double gameweeks.
- Price changes are not modelled in the budget. Transfer timing reads FPL's own progress-to-next-price-change fields (`price_change_percent`, `price_change_projections`) to say "buy early" or "sell early"; those fields are undocumented, so treat the advice as a hint.
- No ownership/rank (effective ownership) considerations, no set-piece/penalty-taker overrides yet.
- Projections are expectations, not certainties. Treat the output as a strong second opinion.

## Ideas / roadmap

- Backtest the projection model against past gameweeks (`element-summary` histories) and tune the shrinkage constants
- Penalty/set-piece taker adjustments and manual player overrides (`--override "Salah:0.9"` minutes)
- Effective-ownership mode for rank chasing
- Price-change predictions feeding the budget
- Public website: static pages on the gameweek build plus a small team API (in progress)

## Development

```bash
pytest -q            # runs fully offline on synthetic API data
```

Layout:

```
fpldevil/
  api.py            FPL API client, disk cache, offline snapshots
  state.py          what the site remembers (team, plans, chip picks), saved to ~/.fpldevil
  shotmaps.py       StrikerAPI shot maps with your own key: fetch, keep locally, summarise by side
  context.py        gameweek build: league-wide data and projections, computed once
  data.py           raw JSON -> pandas tables
  team_strength.py  Poisson + xG team ratings
  projections.py    minutes, per-90 rates, fixture-adjusted expected points
  squad.py          load a manager's squad, selling prices, FTs, chips
  timing.py         when to make a transfer: price rises and falls, cup or European games before the deadline
  optimizer.py      multi-GW MILP (transfers, captaincy, WC/BB/TC, Free Hit scenarios)
  chips.py          season-long chip calendar
  report.py, cli.py output and command line
tests/
  synthetic.py      generates a realistic fake API snapshot
  test_pipeline.py
```

Not affiliated with the Premier League or Fantasy Premier League. Uses the public FPL API; please be gentle with it (responses are cached).

MIT licensed.
