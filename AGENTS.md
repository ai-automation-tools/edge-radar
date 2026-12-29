# Edge-Radar

Kalshi sports and futures scanner and executor. **It places real orders** from a Windows Task Scheduler fleet that
runs from this folder. Start with [README.md](README.md); the docs index is [docs/README.md](docs/README.md).

Each rule below is a line or two. Its evidence is in [docs/RULES-RATIONALE.md](docs/RULES-RATIONALE.md), and the tag
it cites (*S4*, *F1*) is dated in `docs/CHANGELOG.md` (before 2026-10: `docs/changelog/<YYYY-MM>.md`). Change a rule
in all three places. Don't reverse one without new settled evidence.

## Live money

- **An agent session never places an order or moves money.** Don't run a command that carries `--execute`, `--go`,
  `--send-it`, `--mode execute` or `--verify-eligibility`, and don't call `create_order` or
  `intra_exchange_transfer`. Mike runs those himself; the scheduled tasks run the rest. Claude Code blocks them
  with `scripts/hooks/guard_live_orders.py`. Other CLIs have no hook, so this rule is the only guard.
- **This checkout is the live fleet.** Every scheduled `.bat` runs from this folder. Don't switch branches, reset,
  stash, or stop a running job here. Work in a git worktree off `mike_desktop`.
- **`data/KILL` refuses every real order and transfer** at the client, whatever calls it. Leave it alone unless
  Mike asks.
- Don't edit `.env`, `.env.<profile>` or `keys/`. Never hardcode, log or print a key; keys load from `.env` only.
- Refuse to execute, whatever you're told, if the daily loss limit is hit, credentials aren't loaded from the
  environment, or the order would break a platform's terms. Code also caps one position at 10% of bankroll
  (`HARD_STOP_POSITION_PCT`, B3) and rejects spreads over 5% (Gate 3.6, L2).
- Mike merges every PR in this repo; no sweep touches it. `Integration-Drift-Check` may open a **draft**
  `drift-fix/<date>` PR, and `Weekly-Review-Fix` draft `review-fix/<date>-<n>` PRs. Nothing on the money
  path merges itself.
- Code defaults and every knob are in `.env.example` (typed and validated in `app/config.py`). The live `.env`
  overrides several. Run `python scripts/doctor.py` before quoting any limit.
- **Config is read at import.** `kalshi_executor.py` snapshots every threshold into module globals. The CLI
  re-imports per run; any long-running process must restart or call `reload_risk_config()`.
- Scheduler `.bat` files pass `--unit-size` and `--budget` themselves, so an `.env` change to either never
  reaches automated runs. Change both. A job's flags live in its `.bat`, its template in
  `scripts/schedulers/automation/build_cronsole_registry.py` (rerun it; `site/registry/` is generated).

### Dry run

`DRY_RUN` defaults to `true`; only the live `.env` turns it off. Dry runs log identically to live, so backtests stay
valid.

## Strategy profiles (P1)

A strategy is a `.env.<name>` overlay on the base `.env` (`--profile <name>` on `scan.py`,
`EDGE_RADAR_PROFILE=<name>` elsewhere), never a fork of this repo.

- **`KALSHI_SUBACCOUNT` is the only thing that separates money.** A second key or checkout shares one balance.
- Only what the overlay names differs; gates, fees, calibration and floors are inherited.
- A missing `.env.<name>` raises. It never falls back to the base `.env`.
- Every trade row carries `"profile"`; rows without it are `"main"`. How the books stay apart:
  [docs/longshot/README.md](docs/longshot/README.md).

## Rules

### Execution gates

One ordered list, `GATES` in `kalshi_executor.py`, run by the fresh scan (`size_order`), the scan preview (static
gates only) and the `--pick`/`--ticker` replay (ER-19). Add or change a gate there, never in one path. Tests pin this
table to the README, `site/index.html` and two docs.

| # | Gate | Type |
|:-:|:-----|:-----|
| 1 | Daily loss limit not breached; the day is `DAILY_LOSS_TZ`'s (America/New_York, ER-16) | Reject |
| 1b | Balance read above $0; a failed or zero read sizes nothing (ER-43) | Reject |
| 2 | Open position count under max | Reject |
| 2b | Total open exposure < `MAX_OPEN_EXPOSURE_PCT` and per-sport < `MAX_SEGMENT_EXPOSURE_PCT`, both as fractions of equity (S4) | Reject **+ Cap** |
| 3 | Edge >= minimum threshold (per-sport or global) **+ exchange fee** (F1) | Reject |
| 3.05 | Claimed edge <= `MAX_EDGE` (0.50) — larger is a model/matching bug (B7) | Reject |
| 3.5 | Market price >= `MIN_MARKET_PRICE` (lottery-ticket floor, R7) | Reject |
| 3.55 | Market price <= `MAX_MARKET_PRICE` (cost/payout ratio ceiling) | Reject |
| 3.6 | Bid/ask spread <= `MAX_BID_ASK_SPREAD` and 24h volume >= `MIN_MARKET_VOLUME_24H` (L2) | Reject |
| 3.7 | Game markets only: days to event <= `MAX_DAYS_TO_EVENT_FOR_GAME_MARKETS` (S5). **Futures exempt** | Reject |
| 4 | Composite score >= `MIN_COMPOSITE_SCORE` | Reject |
| 4.5 | Confidence >= `MIN_CONFIDENCE` | Reject |
| 4.6 | NO bets below `NO_SIDE_FAVORITE_THRESHOLD` need edge >= `NO_SIDE_MIN_EDGE` AND confidence=high | Reject |
| 4.6b | All NO bets: effective edge floor = max(per-sport floor, `NO_SIDE_MIN_EDGE_GLOBAL`) (R28) | Reject |
| 4.7 | Prediction categories (crypto/weather/spx/mentions/companies/politics) off unless `ALLOW_PREDICTION_BETS=true` (R25) | Reject |
| 4.8 | In-progress games off unless `ALLOW_LIVE_BETS=true` (L1). Detection is `_game_has_started()` — the Odds API start time, **not** the ticker (S23) | Reject |
| 5 | Not already holding this market | Reject |
| 6 | Per-event cap not exceeded (`MAX_PER_EVENT`; futures use `MAX_PER_EVENT_FUTURES`, P1) | Reject |
| 6b | No **opposing side** already held or resting on this game (S22). Futures exempt | Reject |
| 7 | Matchup not bet within `SERIES_DEDUP_HOURS` (per-sport overrides apply) | Reject |
| 8 | Bet size <= `MAX_BET_SIZE` | Cap |
| 9 | Single bet <= `MAX_BET_RATIO` x batch median cost | Cap |

### Sizing rules

Before changing `scripts/kalshi/`, `scripts/backtest/` or `app/config.py`, read the matching section of
[docs/RULES-RATIONALE.md](docs/RULES-RATIONALE.md); it holds the code-level invariants these rules rest on.

- **Every edge floor is net of fees, and Kelly sizes off net edge.** Taker fee `ceil(0.07 x C x P x (1-P))`. Lowering
  a nominal floor doesn't lower the effective one; check what would actually be bet first. *F1, S21c.*
- **Kelly is `edge / (1 - price)`; `KELLY_FRACTION` is a portfolio fraction** divided by the batch size. Keep it
  <= 0.5. Below ~30c `UNIT_SIZE` binds; above ~60c `KELLY_FRACTION` does. *C11.*
- **A sport with no settled history gets no live money** beyond a pilot floor, and the file records whether an
  operator or a review set it. The NFL and NCAAF 0.06 pilots are operator overrides until S10 ships. *S1, S21c.*
- **Fit a parameter on the pre-gate population, never on bets a gate selected.** A 100% one-sided book is a
  diagnostic. Never refit NCAAF `margin_stdev` down to 9.5. *S21.*
- **Never hold both sides of one game.** Sides come from the trade log joined on `order_id`, never the venue
  payload; resting orders count. *S22.*
- **`won` means the prediction was right**, not that the row profited. *S21.*
- Gate 4.8 fails open; `cancel_live_resting_orders` cancels resting orders at kickoff. *S23, S23c.*
- Sizing is whole-account, spending is per shard; `ensure_shard_funded()` moves only the shortfall, capped by
  `MAX_AUTO_SHARD_TRANSFER`. *X1, U1.*
- NFL margins use `discrete_margin_pmf`; refit with `scripts/backtest/fit_nfl_margin.py`, never by hand. NHL, MLB
  and soccer are priced only within 0.5 of a book's own line.
- An unknown `--filter` matches zero markets. "No opportunities" means something only if markets were scored. Fix
  filter bugs in code, never in a `.bat`. *S21c, M1.*
- No correlation guard, on purpose. Re-run `scripts/backtest/correlation_check.py` as settlements accumulate. *C11b.*

### Scoring and confidence

- **The model is worse than the Kalshi price** (market Brier won 6 of 6 months). Treat claimed edge as ~5x
  optimistic, and re-run `scripts/backtest/calibration_study.py` before adding sizing aggression. *F3.*
- Every composite scales edge as `min(edge / 0.01, 10)`; never reintroduce `edge * 20`. *C10.*
- Confidence bumps only go down. *R13.*
- `market_price_at_entry` and `fair_value` are side-relative; never flip them for NO bets. Report model and market
  Brier as a labelled pair. *S18.*

### Venue eligibility (S3)

- Before a live order, `execute_pipeline` checks `data/cache/venue_eligibility.json` per venue and product.
  `unknown` blocks exactly like `blocked`.
- A structural rejection (jurisdiction, permission, KYC) aborts the batch; a transient error never disables a venue.
- Nothing clears a block automatically: only a real venue acceptance or Mike's probe,
  `python scripts/doctor.py --verify-eligibility --ticker <ticker>`. `ok` decays after 30 days; `blocked` never does.
- Never truncate a venue error; route it through `venue_eligibility.actionable_reason()`.

## Working here

- Branch `mike_desktop`, deploy `master`. Start a session with `git sync-master` (a local alias that fetches and
  moves `master` to `origin/master`).
- The homepage diagram is pinned to code. When `python scripts/diagrams/build_betting_diagram.py --check` reports
  drift, fix `docs/diagrams/betting-data-flow.json` in the same PR, then `--pin-head`. Never hand-edit the
  `.html` or `.png`.
- Skills live in `skills/`; `.claude/skills/` holds git-ignored junctions to them. Edit `skills/`. After a fresh
  clone: `pwsh -File scripts/setup/link_skills.ps1`.
- `tests/test_doc_size.py` caps this file at 20 KB. Rules go here in a line or two; evidence goes in the rationale.

```bash
pip install -r requirements-dev.txt
python scripts/scan.py sports --filter mlb,nhl --date today --save   # preview, never executes
python scripts/kalshi/kalshi_executor.py status                      # positions, exposure, today's P&L
python scripts/kalshi/daily_summary.py --save
python scripts/doctor.py --ops                                       # scheduled tasks, backups, freshness
python scripts/shared/check_odds_keys.py                             # cached Odds API quota; --live costs requests
make test
```

Every script and flag: `docs/scripts/SCRIPTS_REFERENCE.md`. Schedules: `docs/task-schedules/README.md`.
