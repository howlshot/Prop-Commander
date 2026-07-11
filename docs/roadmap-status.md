# Prop Commander Roadmap Status

This document compares the current implementation against the original MVP and full-product roadmap documents:

- `Prop_Commander_MVP_Build_Plan.docx`
- `WNBA_Prop_Lab_Full_Product_Plan.docx`

Current implementation reference: v0.9.1 manual quota guardrails, with `player_history_v3` active and v4 shadow evaluation available.

## Executive Summary

Prop Commander has moved well beyond the original v0.1 MVP. The app now has a grouped WNBA board, ESPN stat warehouse, time-safe player-history projections, readiness gating, identity/team repair, availability handling, watchlist and line movement, Model Quality analytics, quota-aware manual refresh modes, supplemental Bovada validation, Hermes advisory analysis, and deterministic corroboration/conviction.

The biggest intentional change from the earlier roadmap is availability handling. The original conservative mode treated unknown availability as blocking. For private MVP usability, the local default is now `AVAILABILITY_DEFAULT_POLICY=assume_available_unless_listed`: if no explicit injury status exists, the app treats the player as available for readiness and conviction while clearly labeling the assumption as policy-default. The strict mode still exists as `strict_unknown_blocks`.

## Roadmap Comparison

| Area | Original Target | Current Status | Notes / Adjustment |
|---|---|---|---|
| Private WNBA-first app | Private, phone-usable WNBA prop intelligence dashboard | Working | Vite/React frontend, FastAPI backend, SQLite, built-app serving, Cloudflare Access docs. |
| Odds ingestion | The Odds API current WNBA events and player props | Working | Manual quota-aware refresh defaults to `core`; every paid run requires confirmation. Locking and a 15-minute fingerprint prevent duplicate refreshes. |
| Raw response storage | Save raw source responses before normalization | Working | Odds, ESPN, injury, and supplemental source runs store raw/source metadata where applicable. |
| Major-market board | Points, rebounds, assists, threes, PRA/PR/PA/RA, fantasy first | Working | Grouped dashboard defaults to major markets and preserves exact offer snapshot links. |
| Secondary markets | Store broader markets conservatively | Working | Secondary/noisy markets are supported but can be pulled separately to save quota. |
| Dashboard UX | Premium prop board, filtering, clear labels | Working | Consolidated player-market cards, matchup filters, offers, readiness, blockers, conviction chips, ready edges. |
| Prop detail | Projection, confidence, recent profile, opponent context, AI summary | Partially Working | Evidence includes projection, logs, context, readiness, market-vs-model, corroboration, and conviction. Full AI analyst bridge remains optional/not central. |
| ESPN stat warehouse | Schedule, scores, box scores, player logs | Working | ESPN ingestion normalizes teams, games, players, and logs. Response-shape changes are handled defensively. |
| Entity matching | Deterministic source/name/team matching and overrides | Working | Safe verification, manual overrides, review queues, matching status, and team repair exist. |
| Projection model | Minutes x weighted per-minute rate, strongest on core markets | Working / Evaluating | `player_history_v3` is active. v4 learned projections remain shadow-only until prospective activation gates pass. |
| Recommendation labels | PLAY / LEAN / PASS / AVOID with confidence | Working | Labels remain visible but actionability is gated by readiness. |
| Readiness gating | Block low-quality or unsafe outputs | Working | Ready/limited/needs_review/unavailable states exist; ready edges require identity/log/context quality and usable availability. |
| Availability / injuries | Official injury source plus manual fallback | Adjusted | Parser is conservative. v0.7.2 local default assumes available unless explicitly listed, with transparent policy-default metadata. Strict unknown-blocking mode remains supported. |
| Opponent/team context | Team-level defensive/pace context | Working | Derived from ESPN logs; no defender assignment or play-by-play claims. |
| Game environment | Spread, total, implied totals when available | Working | Stored from The Odds API game markets, surfaced in dashboard/evidence/readiness. |
| Watchlist | Save props, track line movement and outcomes | Working | Exact offer and grouped watch support, event history, side-aware movement, readiness/availability changes. |
| Grading/results | Grade final games and store outcomes | Working but data-dependent | Grading coverage depends on game reconciliation and matching/log coverage. |
| Model Quality | Backtesting, calibration, CLV, performance analytics | Working but sample-dependent | Endpoints and UI exist. Usefulness depends on accumulated graded results and closing-line proxies. |
| Closing-line proxy / CLV | Measure whether lines beat close | Working but refresh-dependent | Proxy comes from stored snapshots; quality depends on refresh cadence. |
| Supplemental sources | Free-first exploration of public sources | Implemented as experimental | Bovada coverage probe/capture is supplemental-only and disabled by default. It never mutates trusted board rows. |
| Scheduler | Refresh/capture jobs and daily workflow | Removed by design | Background execution was removed in v0.9.1 after duplicate quota spend. Manual operations and historical run records remain. |
| Cloudflare remote access | Tunnel + Access-protected private origin | Documented, not fully validated here | Docs cover build/run, Access allowlist, route checks, mobile checks, and process caveats. A real tunnel test is still a deployment task. |
| AI / Codex bridge | Local backend-mediated analyst bridge | Partially Implemented / Deferred | Optional bridge pattern exists; the main current evidence layer is deterministic conviction, not a full Codex-login analyst replacement. |
| Advanced modeling | On/off, rotations, play-by-play, defender context | Missing | Still intentionally out of scope. Current model avoids unsupported claims. |
| Public accounts / payments | Out of scope | Missing by design | App remains private tooling. |

## What Changed From The Master Roadmap

1. Availability policy changed for MVP usability.
   - Earlier behavior: unknown availability blocked readiness.
   - Current local default: unknown/missing status becomes policy-default available, clearly labeled and not written to the database.
   - Strict mode still exists with `AVAILABILITY_DEFAULT_POLICY=strict_unknown_blocks`.

2. Readiness now separates trust from actionability more explicitly.
   - Model labels can still say `PLAY` or `LEAN`.
   - Ready Edges only appear when identity, logs, context, and availability policy are acceptable.
   - Policy-default availability is acceptable in local MVP mode but surfaced as a warning.

3. Quota strategy became a first-class architecture concern.
   - `core` market refresh is now the default.
   - `all` mode is guarded.
   - Watchlist-only, game-context-only, secondary-only, and dry-run estimate paths exist.

4. Bovada and other public sources are not replacements yet.
   - They are supplemental-only coverage experiments.
   - They do not affect projections, recommendations, CLV truth, grading, or trusted board data.

5. Model Quality was built before advanced model upgrades.
   - The app can now measure grading coverage, calibration, CLV readiness, performance, probability coverage, and conviction coverage before adding heavier modeling.

6. v0.7 added a deterministic Corroboration + Conviction layer instead of a full AI bridge.
   - Conviction combines model edge, data quality, corroboration, and market movement.
   - It is explainable and auditable.
   - It is not a profitability claim.

7. Background scheduling was removed.
   - All external and local operational jobs require explicit manual action.
   - Paid refreshes require an estimate and confirmation, with lock/cooldown protection.

## Current Daily Workflow

1. Start FastAPI with local MVP policy:

```bash
AVAILABILITY_DEFAULT_POLICY=assume_available_unless_listed \
cd apps/api && ../../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

2. Open the grouped board:

```text
http://127.0.0.1:8000/dashboard
```

3. Estimate and refresh the board only when intended, using quota-aware `core` mode.
4. Run Fix Ready Edges for identity/team repairs if blockers appear.
5. Treat policy-default availability as an assumption; manually override explicit injury statuses when known.
6. Watch ready edges when useful.
7. Let stored snapshots accumulate.
8. Compute closing-line proxies, grade finals, and review Model Quality after games.

## Current Known Gaps

| Gap | Why It Matters | Recommended Next Step |
|---|---|---|
| Real Cloudflare Access tunnel not fully validated in this environment | Needed before sharing privately from phone/friends | Run actual tunnel/access test using `docs/cloudflare-access.md`. |
| Conviction analytics have limited graded coverage | Conviction is not yet measurable without outcomes | Watch ready edges, collect snapshots, grade finals, then review `/model-quality`. |
| Closing-line quality depends on refresh cadence | CLV proxy is only as good as stored pregame snapshots | Run intentional manual core/watchlist refreshes before tip. |
| Injury parser coverage is conservative | Official reports may not parse safely enough for strict inference | Keep policy-default transparent; manually override explicit statuses. |
| Full AI analyst bridge is not built | Prop explanations are deterministic rather than conversational analyst output | Build v0.8 or v0.9 AI analyst bridge after data quality is stable. |
| Advanced rotation/on-off/play-by-play modeling is missing | Current model cannot claim usage-shift or lineup effects | Add richer data sources only after Model Quality proves current layers. |

## Recommended Next Version

Recommended next version: `v0.7.3 Live Use + Conviction Evaluation`.

Goal:

- Use the current v0.7.2 board in real daily operation without adding new model complexity.

Key changes:

- Watch a small number of ready edges.
- Run watchlist refreshes before games to capture movement.
- Compute closing-line proxies.
- Grade final games.
- Evaluate conviction buckets, calibration, hit rate, projection error, and CLV overlap.
- Follow the live-use workflow in `docs/conviction-evaluation.md`.
- Only then decide whether the next build should prioritize AI analyst output, advanced model data, or deployment hardening.

Acceptance criteria:

- Ready edges can be watched from the live board.
- Watchlist captures movement for those edges.
- Finished games grade successfully.
- `/model-quality/conviction` has nonzero graded coverage.
- The report clearly separates useful signals from small-sample noise.
