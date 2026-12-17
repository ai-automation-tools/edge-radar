---
name: betting-logic-review
description: Audit Edge-Radar's betting math, risk gates, sizing, sport-specific models, and market-data handling for errors that can lose money, then save a dated findings report to docs/my-documents/repo-reviews/. Verifies every claim against the live trade log and cached odds rather than trusting docs or comments. Use for "review the betting logic", "check for betting errors", "audit the edge model", "is the sizing right", "check the sport/API data", or a periodic quant health check. Complements /repo-review, which covers structure, docs, and cruft.
argument-hint: '[focus area] — e.g. "spreads", "sizing", "fees", "mlb", "futures", or empty for full'
user-invocable: true
model: opus
allowed-tools: Read, Bash, Glob, Grep, Write
---

# Betting-Logic Review

You are auditing **money-moving logic**, not code style. Every finding must be a
thing that mis-prices a market, mis-sizes a bet, bypasses a gate, or corrupts the
P&L record that calibration decisions are made from.

`$ARGUMENTS` may name a focus area (`spreads`, `sizing`, `fees`, `mlb`,
`futures`, `settlement`). Emphasise it, but still run the
**Verification Battery** in full — it is cheap and it is where the real findings
come from.

## The deliverable

**Every run ends by writing a report to
`docs/my-documents/repo-reviews/YYYY-MM-DD-betting-logic-review.md`** (today's
date). This is not optional and it is not "if the user asks" — a review that
exists only in terminal scrollback is lost the moment the session ends, and the
whole point of the folder is that successive reviews can be diffed against each
other. Findings summarised in chat but never written to that file do not count
as delivered.

That folder is the running audit history; `2026-07-14-repo-review.md` (structural,
from `/edge-radar-repo-review`) and `2026-08-25-betting-logic-review.md` (the first pass of
this skill) are already there. **Read the most recent betting-logic report before
starting** — it tells you what was already found, what has since been fixed, and
what was explicitly ruled not-broken, so you spend the pass on new ground.

The full report format is at the bottom of this file. Write it with the Write
tool; do not commit or push.

Background on the math, if a finding needs it: [Kelly sizing](references/kelly-criterion.md),
[scoring rules](references/scoring-rules.md) and [betting theory](references/betting-theory.md).

## Ground rules

1. **Verify numerically. Never report a suspicion.** This repo's comments are
   unusually detailed and mostly accurate; the bugs that survive are the ones the
   comments are confident about. Every claim needs a number computed from
   `data/history/kalshi_trades.json`, `data/cache/odds/*.json`, or `logs/*.log`.
2. **Distinguish live from latent.** A wrong constant behind a code path nothing
   currently reaches is a *latent* finding — say so, and say what would activate it.
   Do not inflate it to Critical.
3. **Read `docs/RULES-RATIONALE.md` (and the dated `docs/CHANGELOG.md` entry, or
   `docs/changelog/<YYYY-MM>.md` before 2026-10) before flagging a design choice.** Most of the
   surprising decisions (no correlation guard, `high` capped to `medium`, soccer
   stdev 1.8) were measured and deliberate. Re-litigating them wastes the review.
   If you disagree, cite new evidence.
4. **Cite `path:line`.** Every finding.
5. **Do not fix anything unless the user asked you to.** By default this is a
   read-and-report skill and the user decides. If the request says "resolve" or
   "fix", fix the verified findings, pin each one with a test that fails on the old
   code, and mark them `FIXED` in the report.
6. **Cover every sport, not only the ones with recent bets.** A sport with no bets
   may be quiet, or it may never have been scored. The 2026-10-27 pass found six
   European leagues fetched at zero markets all season.

## Verification Battery

**Start with the weekly audit.** `Weekly-Analysis` (Sun 11:45 PM) already runs the
mechanical half of this battery across every sport, and since 2026-12-17 a read-only
pass of this whole skill (`betting_audit.py --analyze deep`) that saves a dated report
here every Sunday. A hand run reads that report first. Run the audit fresh and read its
flags before anything else:

```bash
python scripts/backtest/betting_audit.py            # add --save to keep it
```

It covers B9-B11 below plus per-series model-vs-market z-scores, order health and
never-fitted stdevs. Spend the manual pass on what it flags and on what it can't see.

Then run these. They take about two minutes and historically surface more than
reading does.

### B1 — Fee reality check

Kalshi taker fee is `ceil(0.07 × C × P × (1−P))`, rounded up **per order**. Compute
it over the settled book and compare to reported P&L and to the edge floors.

```bash
python - <<'EOF'
import json, math
d = json.load(open('data/history/kalshi_trades.json'))
s = [t for t in d if t.get('closed_at') and t.get('settlement_result') is not None]
cost = pnl = fee = 0
for t in s:
    c = int(t.get('filled_contracts') or 0); p = float(t.get('market_price_at_entry') or 0)
    if c <= 0: continue
    fee += math.ceil(0.07*c*p*(1-p)*100)/100
    cost += c*p; pnl += float(t.get('net_pnl') or 0)
print(f'settled={len(s)} stake=${cost:.2f} pnl=${pnl:.2f} ({100*pnl/cost:.1f}%)')
print(f'fees=${fee:.2f} ({100*fee/cost:.1f}% of stake)  net=${pnl-fee:.2f} ({100*(pnl-fee)/cost:.1f}%)')
EOF
```

Then check whether the fee is subtracted anywhere before a bet:
`grep -rn "fee" scripts/kalshi/kalshi_executor.py scripts/shared/`.
A fee percentage at or above `MIN_EDGE_THRESHOLD` is a **Critical** finding.

### B2 — Order health / silent failures

```bash
python - <<'EOF'
import json, collections
d = json.load(open('data/history/kalshi_trades.json'))
print(collections.Counter(t.get('status') for t in d))
print(collections.Counter(t.get('fill_status') for t in d))
for t in d[-12:]:
    print(t.get('timestamp','')[:10], t.get('status'), (t.get('error') or '')[:70])
EOF
```

Look for: `error` runs (venue rejecting orders), `unknown` status (response-shape
drift — fields the logger expects that the API stopped sending), `resting` /
`partial` clusters (limit price not reaching the book). Then confirm whether
`daily_summary.py` **reports** error rows or merely filters them — a filtered
failure is an invisible failure.

### B3 — Which books actually arrive

```bash
python - <<'EOF'
import json, glob, collections
c = collections.Counter()
for f in glob.glob('data/cache/odds/*.json'):
    try: d = json.load(open(f))
    except Exception: continue
    evs = d.get('events', d) if isinstance(d, dict) else d
    for e in (evs if isinstance(evs, list) else []):
        for b in (e.get('bookmakers') or []): c[b.get('key')] += 1
print(c.most_common(30))
EOF
```

Cross-check against `BOOK_WEIGHTS` in `edge_detector.py`. Any book with a weight
above 1.0 that never appears means the weighting scheme is inert — check the
`regions=` parameter on the Odds API call.

### B4 — Price → cents round-trip

```bash
python -c "print([c for c in range(1,100) if int(round(c/100,4)*100)!=c])"
```

Non-empty means `int(price*100)` posts limit orders below the ask at those cents.
Confirm the truncation site is the one feeding the exchange body.

### B5 — Sport coverage vs model coverage

Compare `KALSHI_TO_ODDS_SPORT` (which sports the scanner fetches) against
`_PREFIX_TO_SPORT` + `SPORT_MARGIN_STDEV` + `SPORT_TOTAL_STDEV` (which sports have
a calibrated model). Any sport in the first and not the rest silently gets the
hardcoded fallback stdev.

For each gap, check `CATEGORY_MAP` to see whether it routes to `spread`/`total`
(live risk) or only `game` (latent). Then quantify:

```bash
python - <<'EOF'
from scipy.stats import norm
for stdev, label in ((1.8,'correct'), (12.0,'fallback')):
    mean = 0.5 - stdev*norm.ppf(1-0.55)
    print(label, [round(1-norm.cdf(k, mean, stdev), 3) for k in (0.5,1.5,2.5)])
EOF
```

Also check `CATEGORY_MAP` for **prefix shadowing**: a bare series prefix that
`startswith`-matches a longer `*SPREAD` / `*TOTAL` ticker will price a spread with
moneyline fair value.

### B6 — P&L by category

```bash
python - <<'EOF'
import json, collections
d = json.load(open('data/history/kalshi_trades.json'))
agg = collections.defaultdict(lambda: [0,0.0,0.0])
for t in d:
    if t.get('settlement_result') is None: continue
    a = agg[t.get('category')]
    a[0]+=1; a[1]+=float(t.get('cost_dollars') or 0); a[2]+=float(t.get('net_pnl') or 0)
for k,(n,c,p) in sorted(agg.items()):
    print(f'{k:10s} n={n:3d} stake=${c:7.2f} pnl=${p:7.2f} roi={100*p/c if c else 0:6.1f}%')
EOF
```

A category that loses badly while others win points at *its* model, not at sizing.
Follow the losing category into its detector and price a real book by hand.

### B7 — Log signal-to-noise

```bash
grep -rho "find_market_event: [0-9]* candidate" logs/*.log | sort | uniq -c | sort -rn | head
grep -rc "WARNING" logs/*.log | sort -t: -k2 -rn | head -5
```

Thousands of benign warnings hide the real ones. Report the ratio.

### B8 — Documented rules with no code

For each **Hard Stop** and each **Gate** in `AGENTS.md`, grep for its enforcement.
Two have historically been documentation-only (`spread > 5%`, fixed in L2 2026-08-18;
`single position > 10% of bankroll`, still open). Confirm each one actually has a
branch that can reject, and that the gate's *coverage* matches its description —
a gate that only fires on one ticker format is not the gate the table describes.

### B9 — Every mapped series actually returns markets

For each prefix in `KALSHI_TO_ODDS_SPORT`, `GET /markets?series_ticker=<prefix>&status=open`.
An exact series name that returns zero while the sport is in season is a dead prefix:
the scan reports a quiet slate forever. Compare against Kalshi's real series names
(`KX<LEAGUE>GAME/SPREAD/TOTAL`). `integration_drift.py` now flags a sport whose every
series is empty while its odds feed has games ("dark"). Check its latest report, and
for each new prefix also confirm `_PREFIX_TO_SPORT` (stdevs, the discrete-margin guard)
and `ticker_display._SPORT_PREFIXES` (per-sport floors). Without them it falls back
to the 12.0 basketball stdev and the global floor.

### B10 — Context inputs stay in their own sport and date

Every per-team input (rest days, sharp money, pitchers, weather) must be keyed by
`(sport, date, team)`. Team codes repeat across leagues. Check the logs:

```bash
grep -ho "Rest day signal for KX[A-Z]*" logs/edge_detector_*.log | sort | uniq -c
```

Anything other than NBA/NHL is a leak (fixed 2026-10-27). Do the same for any new
`details[...]` input: look for it on a ticker from the wrong sport in the shadow book (`shadow_book.load_shadow()`).

### B11 — One-directional candidates, before money is placed

From the shadow book (`data/history/shadow_book/*.jsonl`, pre-gate; `shadow_book.load_shadow()`), compute per series the share of
edge >= 0.03 rows pointing one way (Over/Under, cover/no-cover). At >= 90% one way, the
model is disagreeing with the market on a single parameter (S21), usually a stdev.
Compare the shadow Brier pair, then fit the parameter on the shadow rows, never on
filled bets (S21c). Series not in the shadow book can't be checked this way, so add
them to `shadow_book.bat`.

## Reading pass

After the battery, read these in order. Trace one real market end to end rather
than skimming all of them.

| Path | Look for |
|:-----|:---------|
| `scripts/kalshi/edge_detector.py` `consensus_*` | de-vig correctness; whether medians of *different quantities* come from the same book; clamps on stdev after adjustment; stale-book exclusion |
| `edge_detector.py` `detect_edge_*` | side selection before vs after adjustments; composite `min(edge/0.01, 10)` (never `edge * 20`); confidence one-way-down |
| `edge_detector.py` `find_market_event` | opponent validation, date/timezone matching, refusal on ambiguity |
| `kalshi_executor.py` `size_order` | gate order and short-circuiting; Kelly `edge/(1-price)`; `max(flat, kelly)`; caps that can still exceed their own limit via `max(1, ...)` |
| `kalshi_executor.py` `log_trade` | fields read from the API response that the response may no longer contain |
| `kalshi_settler.py` `calculate_pnl` | revenue derived per-trade not per-position; fees actually populated |
| `futures_edge.py` `devig_nway` | proportional vs power/Shin devig on N-way books; incomplete outcome lists |
| `app/config.py` vs `.env.example` vs `AGENTS.md` | three-way drift in limits and defaults |

## Known-good — do not re-report

Established by prior review; re-report only with new contradicting evidence.

- Kelly `f* = edge / (1 - price)` (C11) is the correct binary-contract form.
- `high` confidence capped to the `medium` composite weight for sports (C4) is
  evidence-backed; futures deliberately keep `high: 9`.
- No correlation guard, deliberately (C11b) — measured and rejected.
- Soccer margin stdev 1.8 is calibrated against 74 World Cup matches; do not lower it.
- Fix A / Fix B cross-game contamination guards are sound.
- Per-trade (not per-position) settlement revenue is correct.

## Output

**Required.** Write to
`docs/my-documents/repo-reviews/YYYY-MM-DD-betting-logic-review.md` (today's
date). If a file for today already exists, overwrite it — one report per day, not
a pile of suffixed variants. Structure:

```markdown
# Edge-Radar Betting-Logic Review — YYYY-MM-DD

Scope + method (say that claims were verified against the trade log / odds cache,
and give the test-suite result).

## Summary
3-5 bullets, each carrying a number.

## Issues (severity-ranked)
| # | Sev | Area | Finding | Location |

Severity: Critical = money lost or lost-tracking right now.
          High = mis-prices or mis-fills on a live path.
          Medium = real defect, bounded blast radius, or latent-but-reachable.
          Low = noise, cosmetics, or a trap that needs a future change to spring.

## <one section per finding>
Mechanism, the verifying numbers, then a concrete fix with effort.

## Carried over from <date of the previous report>
Findings from the last pass that are still open, and findings that have since been
fixed (say which, and how you confirmed). A reader should be able to open only the
newest report and know the current state.

## What is *not* broken
Record what you checked and found sound, so the next pass doesn't redo it.

## Recommended order of work
| # | Action | Effort | Why in this position |

## Skipped / not reviewed
```

**Add a row to `docs/my-documents/repo-reviews/README.md`** (the folder index) for
the report you just wrote — date, link, scope, and a one-line headline. Newest
first.

When a fix later lands for a finding, annotate that finding in its original report
(`— Critical · FIXED YYYY-MM-DD`, and replace the proposed fix with what actually
shipped) rather than deleting it. The folder is a history; a finding that vanishes
loses the evidence that motivated the change.

Then print a short end-of-turn summary: counts by severity, the headline finding,
and the report's file path. **Do not commit, do not push, do not apply fixes** —
fixing is a separate request.
