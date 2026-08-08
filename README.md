# Prop Commander

A WNBA player-prop research system, and the evaluation harness that proved its own model has no edge over the market.

> **Status: the projection model was evaluated and retired in August 2026.** Measured against
> sportsbook prices on 1,010 graded samples across 13 game dates, it carries no information the
> market does not already have, and paid odds capture has been stopped. The evaluation harness,
> the free ESPN data pipeline, and the graded dataset all remain in use. Read
> [docs/model-evaluation-findings.md](docs/model-evaluation-findings.md) before treating any
> projection or PLAY label in this app as a bet signal — they are research output, not advice.

## Licence, disclaimer, and third-party services

**Licence.** MIT — see [LICENSE](LICENSE). Provided as-is, without warranty of any kind.

**Not betting advice.** This is research tooling. The projections, confidence scores and
PLAY/LEAN/PASS labels are preserved so the negative result stays reproducible — not because they
work. They do not: the model was measured against sportsbook prices and carries no information the
market does not already have. Nothing here is betting, investment or financial advice.

**Gambling.** Sports betting is age-restricted, regulated, and legal only in some jurisdictions.
Complying with the law where you are is your responsibility. If gambling is causing you harm, in
the US call 1-800-GAMBLER.

**Third-party services.** You are responsible for complying with the terms of every service this
code talks to. Nothing here ships their data.

- **The Odds API** — paid and keyed. No key and no odds data are included; bring your own. Paid
  capture is opt-in (`install-daily-capture.sh --with-paid-auto`) and will bill your key.
- **ESPN** — an undocumented public endpoint, unsupported and liable to change. It currently
  returns 403 to requests carrying a `User-Agent`, so none is sent. Be conservative with request
  volume; this repo is not a licence to hammer it.
- **wnba.com** — best-effort injury report parsing, identified honestly.
- **Bovada** — experimental, off by default at several layers, and rate-limited. `robots.txt`
  permitting a path is not the same as a sportsbook consenting to automated access.

**Affiliation.** This project is unaffiliated with and unendorsed by the WNBA, ESPN, The Odds API,
or any sportsbook. All trademarks belong to their owners.

## Architecture

- Frontend: Vite, React, TypeScript, Tailwind.
- Backend: FastAPI with SQLite.
- Odds source: The Odds API.
- Stat source: ESPN public WNBA scoreboard/summary data.
- Injury source: best-effort official WNBA injury report parser plus manual status fallback.
- AI bridge: optional localhost bridge; prop pages still work without it.

## Local Setup

1. Copy `.env.example` to `.env.local`.
2. Set `ODDS_API_KEY`.
3. Optional env vars:
   - `APP_TIMEZONE=America/Chicago`
   - `WNBA_INJURY_REPORT_URL=https://www.wnba.com/wnba-injury-report`
   - `PROP_COMMANDER_DB=data/app.db`
   - `AVAILABILITY_DEFAULT_POLICY=assume_available_unless_listed`
   - `ODDS_REFRESH_DEFAULT_MODE=core`
   - `ODDS_INCLUDE_H2H_DEFAULT=false`
   - `ODDS_MIN_REQUESTS_REMAINING=50`
   - `ODDS_ALLOW_ALL_MODE=false`
   - `EXPERIMENTAL_BOVADA_ENABLED=false`
   - `BOVADA_BASE_URL=https://www.bovada.lv`
   - `BOVADA_REQUEST_TIMEOUT_SECONDS=15`
   - `BOVADA_MAX_EVENTS_PER_PROBE=12`
   - `BOVADA_MIN_SECONDS_BETWEEN_REQUESTS=2`
   - `HERMES_ENABLED=false`
   - `HERMES_BIN=$HOME/.local/bin/hermes`
   - `HERMES_TOOLSETS=web,browser`
   - `HERMES_SCHEDULE_MAX_GAMES=6`
   - `HERMES_REVIEW_BEFORE_TIP_MINUTES=90`
4. Install dependencies:

```bash
pnpm setup
```

5. Run both services:

```bash
pnpm dev
```

Frontend: `http://127.0.0.1:5173`

Backend: `http://127.0.0.1:8000`

Individual services:

```bash
pnpm dev:api
pnpm dev:web
pnpm dev:bridge
```

## Production Build Serving

Build the frontend and serve it from FastAPI:

```bash
pnpm build
cd apps/api
../../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

FastAPI serves `apps/web/dist` when it exists. Direct frontend routes such as `/dashboard`, `/settings`, `/watchlist`, `/results`, and `/props/{id}` fall back to `index.html`; `/api/*`, `/docs`, `/openapi.json`, `/redoc`, and static assets keep their normal behavior. The private deployment target remains a Cloudflare Tunnel or Cloudflare Access-protected origin pointed at the FastAPI service, with no public app accounts required for MVP/private use.

See [docs/cloudflare-access.md](docs/cloudflare-access.md) for the Cloudflare Tunnel + Access checklist, route validation steps, mobile/friend-access checks, scheduler caveats, and public-repo hygiene checks. See [docs/roadmap-status.md](docs/roadmap-status.md) for the current implementation-to-roadmap comparison. See [docs/conviction-evaluation.md](docs/conviction-evaluation.md) for the live-use conviction evaluation workflow. See [docs/pre-game-context-refresh.md](docs/pre-game-context-refresh.md) for the late availability, role-context, and AI analyst refresh workflow. See [docs/hermes-integration.md](docs/hermes-integration.md) for the local-only Hermes analyst adapter. See [docs/model-evaluation-findings.md](docs/model-evaluation-findings.md) for the model evaluation, what was tested, and why paid capture was stopped.

## Operating Workflow

1. Run Daily Prep from Settings or call the endpoint:

```bash
curl http://127.0.0.1:8000/api/ops/daily-prep
curl -X POST http://127.0.0.1:8000/api/ops/daily-prep/run \
  -H 'Content-Type: application/json' \
  -d '{"refresh_board":true,"verify_safe_identities":true,"repair_teams":true,"infer_availability":true}'
```

Daily Prep reports current-board freshness, sync tagging, identity blockers, availability gaps, injury-report coverage, game-context coverage, ready edges, edges needing review, active watchlist count, the next recommended repair action, and readiness impact after repair runs.

2. Estimate and refresh the current board and readiness state:

```bash
curl -X POST http://127.0.0.1:8000/api/odds/estimate-refresh \
  -H 'Content-Type: application/json' \
  -d '{"market_mode":"major"}'

curl -X POST http://127.0.0.1:8000/api/ops/refresh-current-board \
  -H 'Content-Type: application/json' \
  -d '{"market_mode":"major"}'
```

This runs a quota-aware Odds refresh, checks ESPN stat freshness, reconciles games, attempts injury refresh, and returns current-board readiness metrics. The default mode is `major`, which pulls the nine modelable player-prop markets plus `spreads` and `totals`. Odds refresh is the critical step; ESPN and injury provider failures return warnings so the board remains usable.

3. Verify safe identity matches:

```bash
curl -X POST http://127.0.0.1:8000/api/matching/review/verify-safe
```

4. Repair missing current-board teams when identity/log evidence is safe:

```bash
curl -X POST http://127.0.0.1:8000/api/ops/repair-current-board-teams
```

Team repair uses existing explicit teams first, then verified/manual/source-ID/logged-team evidence, then exact single logged team-aware candidates. It only assigns teams that are one of the current Odds game teams. Ambiguous or off-game candidates remain unassigned with skipped reasons. The response includes repaired counts, skipped reasons, warnings, and readiness impact.

5. Review availability policy and infer explicit availability when safe:

```bash
curl -X POST http://127.0.0.1:8000/api/injuries/infer-current-board-availability
```

Inference returns one decision row per current-board player with `inference_result`, `skip_reason`, matchup/team, current status, and markets affected. It only writes a current-board player available when the official report is fresh, parser coverage confidently confirms the relevant team/game, the player is not listed with an injury status, and no manual status overrides it.

Local MVP default is `AVAILABILITY_DEFAULT_POLICY=assume_available_unless_listed`. Under that policy, players with no explicit injury status are treated as policy-default available for readiness and conviction, without writing rows to `player_status_snapshots`. Dashboard, evidence, Settings, and conviction output label these rows with `source="availability_default_policy"` / `freshness_status="policy_default"` and a warning. Set `AVAILABILITY_DEFAULT_POLICY=strict_unknown_blocks` to restore the older conservative behavior where unknown availability blocks readiness.

6. Manually review explicit stale, questionable, doubtful, out, inactive, or disputed statuses in the Settings game-day availability checklist. Rows are grouped by matchup and team, show inference skip reasons, policy-default assumptions when applicable, and support selected/team bulk actions:

```bash
curl -X POST http://127.0.0.1:8000/api/injuries/review/mark-selected \
  -H 'Content-Type: application/json' \
  -d '{"prop_player_ids":[123],"status":"available","note":"cleared before tip","status_scope":"game_day"}'
```

Bulk “available today” actions are explicit manual writes and should be confirmed against the report/source you trust. Game-day manual statuses expire after the player’s current-board game plus buffer when start time is known, otherwise after 24 hours. Explicit statuses always override policy-default availability.

7. Review the Board Blockers cards on Dashboard and Settings. They summarize blocked markets by low-confidence identity, missing team, unknown/stale availability, missing logs, low sample size, missing game context, unavailable players, and no strong model edge.
8. Run the Pre-Game Context Refresh before selecting props, and again 30-60 minutes before tip:

```bash
curl -X POST http://127.0.0.1:8000/api/context/pre-game-refresh \
  -H 'Content-Type: application/json' \
  -d '{"include_ai":false,"dry_run":false}'
```

Use `include_ai=true` when the local bridge is running. AI context is advisory only and does not overwrite manual or official statuses.

9. Review Ready Edges on the grouped board. These are actionability-gated `PLAY`/`LEAN` markets only.
10. Watch selected ready edges:

```bash
curl -X POST http://127.0.0.1:8000/api/watchlist/watch-ready-edges \
  -H 'Content-Type: application/json' \
  -d '{"all":true}'
```

11. Track movement on Watchlist and refresh as needed.
12. If you need separate manual steps, refresh Odds data. Default to `major`; use `all` only with explicit force after reviewing the estimate:

```bash
curl -X POST http://127.0.0.1:8000/api/refresh/today \
  -H 'Content-Type: application/json' \
  -d '{"market_mode":"major"}'

curl -X POST http://127.0.0.1:8000/api/refresh/today \
  -H 'Content-Type: application/json' \
  -d '{"market_mode":"all","force":true}'
```

13. Refresh ESPN stat history:

```bash
curl -X POST 'http://127.0.0.1:8000/api/stats/refresh/recent?days=45'
```

14. Reconcile Odds games to ESPN games:

```bash
curl -X POST http://127.0.0.1:8000/api/games/reconcile
```

15. Refresh injuries:

```bash
curl -X POST http://127.0.0.1:8000/api/injuries/refresh
```

16. Grade final games:

```bash
curl -X POST http://127.0.0.1:8000/api/results/grade-final-games
```

## Core API

- `GET /api/health`
- `GET /api/dashboard`
- `GET /api/dashboard/grouped`
- `POST /api/ops/refresh-current-board`
- `POST /api/ops/repair-current-board-teams`
- `GET /api/ops/daily-prep`
- `POST /api/ops/daily-prep/run`
- `POST /api/odds/estimate-refresh`
- `POST /api/refresh/today`
- `POST /api/refresh/game/{game_id}`
- `GET /api/sources/coverage`
- `POST /api/sources/bovada/probe`
- `POST /api/sources/capture`
- `GET /api/sources/capture-history`
- `GET /api/sources/validation`
- `POST /api/stats/refresh/recent`
- `POST /api/games/reconcile`
- `GET /api/games/{game_id}`
- `GET /api/props/{prop_snapshot_id}`
- `GET /api/props/{prop_snapshot_id}/evidence`
- `POST /api/props/{prop_snapshot_id}/analyze-ai`
- `GET /api/players/{player_id}/logs`
- `GET /api/players/{player_id}/splits`
- `GET /api/results`
- `POST /api/results/grade-final-games`
- `GET /api/results/coverage`
- `GET /api/reconciliation/audit`
- `POST /api/reconciliation/link`
- `DELETE /api/reconciliation/link/{id}`
- `POST /api/lines/compute-closing`
- `GET /api/lines/closing`
- `POST /api/model-quality/activate`
- `GET /api/model-quality/status`
- `GET /api/model-quality/calibration`
- `GET /api/model-quality/performance`
- `GET /api/model-quality/grouped-performance`
- `GET /api/model-quality/projection-diagnostics`
- `GET /api/model-quality/probability-calibration`
- `POST /api/model-quality/probability-calibration/rebuild`
- `GET /api/model-quality/model-comparison`
- `GET /api/model-quality/probability-coverage`
- `GET /api/model-quality/clv-readiness`
- `GET /api/model-quality/conviction`
- `POST /api/model-quality/conviction-evaluation-run`
- `GET /api/watchlist`
- `POST /api/watchlist`
- `PATCH /api/watchlist/{id}`
- `DELETE /api/watchlist/{id}`
- `POST /api/watchlist/{id}/refresh`
- `POST /api/watchlist/refresh`
- `POST /api/watchlist/watch-ready-edges`
- `GET /api/watchlist/{id}/history`
- `GET /api/settings/status`
- `GET /api/projections/audit`
- `GET /api/matching/review-queue`
- `POST /api/matching/review/{prop_player_id}/verify`
- `POST /api/matching/review/verify-safe`
- `POST /api/matching/review/verify-selected`
- `GET /api/injuries/review-queue`
- `POST /api/injuries/infer-current-board-availability`
- `POST /api/injuries/review/mark-selected`
- `POST /api/injuries/review/clear-selected`
- `GET /api/injuries/reports/{id}/raw`

## Identity Matching

Settings includes an Identity Matching section for low-confidence, unmatched, ambiguous, and manual rows. The current-board review queue has one row per affected prop player, plus single-row and bulk safe Verify actions for exact unique ESPN/stat candidates with logs.

Endpoints:

- `GET /api/matching/status`
- `GET /api/matching/review-queue`
- `POST /api/matching/review/{prop_player_id}/verify`
- `POST /api/matching/review/verify-safe`
- `POST /api/matching/review/verify-selected`
- `GET /api/matching/candidates?name={name}&team={team}`
- `POST /api/matching/overrides`
- `PUT /api/matching/overrides/{id}`
- `DELETE /api/matching/overrides/{id}`
- `POST /api/matching/rebuild`
- `POST /api/matching/override` compatibility alias

Manual overrides and safe verified rows set confidence to `1.0` and verified to `true`.

## Injury And Availability

The official injury parser is conservative. Availability inference can write a player available only when a fresh official report confirms team/game coverage and the player is not listed. Manual status entry remains the reliable fallback when parser coverage is missing or status needs immediate correction.

Availability default policy:

- `strict_unknown_blocks`: original conservative mode. Missing or unknown availability blocks readiness.
- `assume_available_unless_listed`: local MVP default. Missing or unknown availability is dynamically treated as available for readiness/conviction, but the assumption is labeled as `policy_default` and never written to the status table.

Explicit source/manual statuses always win over the policy default. `out` and `inactive` still force unavailable; `questionable` and `doubtful` still carry risk and limit confidence/actionability.

`GET /api/injuries/status` includes compact report metadata only: report ID/source, fetched/report dates, parsed count, warning count, raw lengths, parser status, status counts, freshness summary, and a coverage block with `teams_covered`, `games_covered`, `parser_confidence`, `coverage_confidence`, and warnings. Raw report text is available only through `GET /api/injuries/reports/{id}/raw`.

`GET /api/injuries/review-queue` is checklist-oriented. Each row includes `game_id`, `matchup`, `team`, `status_source`, `inference_result`, `skip_reason`, `skip_details`, and `markets_affected`.

Endpoints:

- `POST /api/injuries/refresh`
- `POST /api/injuries/manual`
- `POST /api/injuries/infer-current-board-availability`
- `GET /api/injuries/status`
- `GET /api/injuries/review-queue`
- `POST /api/injuries/review/mark-selected`
- `POST /api/injuries/review/clear-selected`
- `GET /api/injuries/reports/{id}/raw`
- `PUT /api/injuries/statuses/{id}`
- `POST /api/injuries/statuses/{id}/expire`

Manual statuses default to stale after today’s game when the player is on the current board, otherwise after 24 hours unless `expires_at` or `report_date` is provided. Current-board review writes use `status_scope='game_day'` by default.

Repair endpoints such as bulk safe identity verification, availability inference, and availability mark/clear return a `readiness_impact` block with `before`, `after`, `newly_ready_markets`, and `remaining_blockers`.

## Odds Refresh Modes And Quota

The Odds API quota cost scales by markets returned and regions. Prop Commander uses `regions=us`, estimates cost before every refresh, and defaults to the four core props plus spreads/totals. Multiple bookmakers, player rows, or duplicate-looking offers do not multiply provider credits; requesting more market keys does.

Refresh payload:

```json
{
  "market_mode": "core",
  "include_h2h": false,
  "confirm_spend_quota": true,
  "force": false,
  "dry_run": false,
  "custom_markets": []
}
```

Modes:

- `core`: points, rebounds, assists, threes, plus `spreads` and `totals`. This is the default.
- `core_props_only`: points, rebounds, assists, and threes without game context.
- `major`: core props plus PRA, PR, PA, RA, fantasy, `spreads`, and `totals`.
- `all`: every supported player prop plus game context. This requires `force=true` unless `ODDS_ALLOW_ALL_MODE=true`.
- `game_context_only`: only `spreads` and `totals`, with optional `h2h`.
- `watchlist_only`: active watched prop types for active watched games only; no-ops when no supported watchlist scope exists.
- `secondary_only`: steals, blocks, stocks, turnovers, field goals, free throws, double-double, and triple-double markets.
- `custom`: backend/API mode for exact supported market lists.

Use dry runs to avoid spending quota:

```bash
curl -X POST http://127.0.0.1:8000/api/ops/refresh-current-board \
  -H 'Content-Type: application/json' \
  -d '{"market_mode":"major","dry_run":true}'
```

Every live paid refresh requires `confirm_spend_quota=true`. Settings and Dashboard estimate cost first and ask for confirmation. A shared lock prevents concurrent refreshes, and an identical event/market fingerprint is blocked for 15 minutes unless `force=true` is intentionally supplied. Sync history stores estimated and actual credits, quota before/after, untracked quota gaps, and forced duplicate provenance.

## Supplemental Sources

The Odds API remains the trusted primary source. Supplemental providers are isolated from `player_prop_snapshots` unless the local owner explicitly activates the reversible Bovada fallback board. Fallback snapshots and projections are always labeled experimental/provisional and are excluded from trusted grading, calibration, model learning, and activation gates.

`GET /api/sources/coverage` reports source coverage and overlap. `POST /api/sources/bovada/probe` is disabled by default through `EXPERIMENTAL_BOVADA_ENABLED=false`. When enabled, Bovada uses public unauthenticated WNBA JSON endpoints, fetches the league coupon plus a capped number of event detail payloads, stores raw responses, and writes only to `supplemental_prop_offers`.

Bovada probe payload:

```json
{
  "sport": "wnba",
  "dry_run": true,
  "max_events": 6,
  "detail_events_only": false,
  "store_raw": true
}
```

Mapped supplemental markets are points, rebounds, assists, threes, PRA, PR, PA, and RA. Milestones, first basket, alternate lines, score props, squares, and ambiguous markets are ignored. Supplemental rows are labeled experimental in Settings/Watchlist. They affect the dashboard only after an explicit confirmed fallback activation.

Preview, activate, inspect, and deactivate a manual fallback:

```bash
curl -X POST http://127.0.0.1:8000/api/sources/bovada/board-fallback/activate \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true}'

curl -X POST http://127.0.0.1:8000/api/sources/bovada/board-fallback/activate \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":false,"confirm_experimental":true}'

curl http://127.0.0.1:8000/api/sources/bovada/board-fallback
curl -X POST http://127.0.0.1:8000/api/sources/bovada/board-fallback/deactivate
```

Activation promotes only safely matched offers from one successful supplemental run into source-tagged snapshots. It costs zero Odds API credits, automatically expires after the slate, can be reversed immediately, and never masquerades as trusted multi-book consensus.

The intended coverage spike workflow is 3-5 manual probes per day: morning slate check, midday check, 2-3 hours before first tip, 30-60 minutes before first tip, and optional final pre-tip snapshot. Any source probe must use public unauthenticated pages or structured endpoints only, must not bypass login/paywall/CAPTCHA/access controls, must avoid stealth/proxy tactics, must rate-limit conservatively, and must fail cleanly with warnings if coverage disappears.

## Source Validation Workflow

The source validation workflow measures Bovada coverage without changing the trusted board:

1. Keep The Odds API as the trusted source for projections, recommendations, CLV, grading, and dashboard rows.
2. Enable `EXPERIMENTAL_BOVADA_ENABLED=true` only while testing supplemental coverage.
3. Run 3-5 captures on game days from Settings or the API:

```bash
curl -X POST http://127.0.0.1:8000/api/sources/capture \
  -H 'Content-Type: application/json' \
  -d '{"cadence_slot":"morning","run_bovada":true,"dry_run":false,"max_events":6,"store_raw":true}'
```

Supported cadence slots are `morning`, `midday`, `pre_tip`, `final_pre_tip`, and `manual`. Dry-run captures parse public Bovada JSON and return metrics without writing raw responses, supplemental offers, or source coverage snapshots.

Review validation state:

```bash
curl http://127.0.0.1:8000/api/sources/validation
curl http://127.0.0.1:8000/api/sources/capture-history
```

Settings shows seven-day captures, events with player props, offers parsed, trusted overlap, matched-player rate, current recommendation, and capture history. Recommendations are conservative: Bovada cannot become a promotion candidate until at least three capture days and meaningful trusted overlap exist.

## Manual Operations And History

Background scheduling was removed in v0.9.1 after duplicate trusted refreshes consumed quota. FastAPI never launches timed or startup jobs. The legacy job registry and run history remain for explicit manual operations and auditability.

Manual operation status and history:

```bash
curl http://127.0.0.1:8000/api/scheduler/status
curl http://127.0.0.1:8000/api/scheduler/jobs
curl http://127.0.0.1:8000/api/scheduler/runs
```

Run a dry plan:

```bash
curl -X POST http://127.0.0.1:8000/api/scheduler/jobs/trusted_major_board_refresh/run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true}'

curl -X POST http://127.0.0.1:8000/api/scheduler/run-daily-cycle \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true,"include_trusted_odds":false,"include_supplemental_sources":false,"include_local_jobs":true}'
```

Available jobs:

- `trusted_major_board_refresh`: compatibility name for the manual trusted core refresh.
- `trusted_game_context_refresh`: spreads/totals only.
- `trusted_watchlist_refresh`: active watchlist markets only, then watchlist movement refresh.
- `secondary_markets_refresh`: secondary/noisy prop markets only.
- `bovada_source_capture`: experimental supplemental Bovada capture only.
- `hermes_context_review`: local Hermes pre-game context review for today's board; advisory notes only.
- `injury_refresh`: injury report refresh, optionally safe inference.
- `stats_refresh`: ESPN recent player logs.
- `watchlist_summary_refresh`: recompute watchlist summaries/events from stored data.
- `closing_line_compute`: idempotent closing-line proxy computation.
- `grade_final_games`: grade final games.
- `model_quality_activation`: update Model Quality analytics without refreshing board by default.

Manual operation quota policy:

- Trusted Odds operations never use `all` mode through the legacy job endpoint.
- `include_trusted_odds=false` excludes all The Odds API jobs, including watchlist-only and game-context refreshes.
- `include_supplemental_sources=false` excludes Bovada/source captures.
- `no_paid_calls=true` excludes The Odds API and live supplemental fetches while allowing local DB-only jobs.
- `trusted_major_board_refresh` uses `core`.
- `trusted_watchlist_refresh` uses `watchlist_only`.
- `trusted_game_context_refresh` uses `game_context_only`.
- `secondary_markets_refresh` is opt-in and should be used sparingly.
- A paid run also requires `confirm_spend_quota=true`; `force=true` does not substitute for confirmation.
- Dry runs do not call paid Odds endpoints.

Every manual run reports whether external calls, trusted Odds calls, supplemental calls, or DB mutations were attempted. Existing scheduler run history is retained.

Bovada manual-operation policy:

- Bovada remains supplemental and experimental.
- Bovada captures require an explicit manual action and `EXPERIMENTAL_BOVADA_ENABLED=true`.
- Captures write raw/supplemental/source-validation rows only.
- A separate owner-confirmed fallback action may create source-tagged provisional snapshots and projections for the active dashboard.
- Provisional rows never enter trusted grading, calibration training, prospective model evaluation, or activation gates.
- Automatic conviction evaluation will not watch provisional candidates; individual manual watches remain available.

Recommended capture cadence remains morning, midday, pre-tip, and final pre-tip. Recommended Odds cadence is sparse major refreshes, watchlist-only refreshes once you have active watches, game-context-only refreshes for spread/total updates, and manual/rare secondary-only refreshes.

Hermes manual-operation policy:

- Hermes remains local-only and advisory.
- Hermes reviews run only through explicit Dashboard, Settings, Operator, or API actions.
- Dry runs build the context packet and write scheduler history only; they do not call Hermes or write context rows.
- Hermes may add advisory context impacts but never overwrites manual/official availability, projections, recommendations, readiness, trusted odds, CLV, or grading.

### Notification Digest

Notifications are local in-app records only. There are no external push notifications. Scheduler failures, quota skips, daily-cycle warnings, source-capture warnings, closing-line/grading/model-quality highlights, and selected stale-state warnings can create notifications with dedupe to avoid repeated noise.

```bash
curl http://127.0.0.1:8000/api/notifications
curl -X POST http://127.0.0.1:8000/api/notifications/read-all
curl -X POST http://127.0.0.1:8000/api/notifications/{id}/read
curl -X POST http://127.0.0.1:8000/api/notifications/{id}/dismiss
```

Settings shows unread count, recent notifications, mark-read, dismiss, and mark-all-read controls. Dashboard, Watchlist, and Model Quality surface compact scheduler/notification warnings when relevant.

### Storage Retention Dry Run

v0.6.1 adds report-only storage retention planning. It does not delete rows.

```bash
curl 'http://127.0.0.1:8000/api/storage/retention-plan?keep_raw_days=14&keep_supplemental_days=30&keep_scheduler_runs_days=30'
```

The report includes candidate row counts and rough storage estimates for raw API responses, supplemental offers, source coverage snapshots, and scheduler job runs.

## Current-Board Readiness

Grouped dashboard markets and prop evidence include a readiness block:

- `ready`: high-confidence identity, player-history projection, usable availability, and no major context gaps.
- `limited`: projection is usable but has warnings such as stale/unknown availability, low sample size, or missing spread/total.
- `needs_review`: identity is low-confidence/ambiguous/unmatched or matched logs are missing.
- `unavailable`: player is out or inactive.

The board keeps model labels visible but gates actionability. A `PLAY` can appear as “needs review” until identity, logs, availability, and game context are repaired.

The grouped board exposes a Ready Edge queue. Ready Edges are actionable `PLAY`/`LEAN` grouped markets with verified/high-confidence identity, enough matched logs, player-history projections, spread/total context, and availability that is explicit/manual/official/inferred or policy-default under `assume_available_unless_listed`. Policy-default ready edges are usable for the private MVP, but they carry an assumption warning. Blocked edges stay in Edges Needing Review. If there are no Ready Edges, the dashboard shows the next blocker instead of a dead empty queue.

Dashboard, Settings, and projection audit also expose a Board Blockers summary. The blocker summary is derived from the latest grouped board and includes counts plus next-action text for missing team, low-confidence identity, unknown or stale availability, missing logs, low sample size, missing spread/total, unavailable players, and no strong model edge.

## Readiness Repair Workflow

v0.6.2 adds a guided Fix Ready Edges workflow. It does not weaken readiness gating and it does not make paid source calls. The repair endpoints only use stored board data plus existing safe local repair services.

```bash
curl http://127.0.0.1:8000/api/readiness/repair-plan

curl -X POST http://127.0.0.1:8000/api/readiness/repair/run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true}'

curl -X POST http://127.0.0.1:8000/api/readiness/repair/run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":false,"actions":["verify_safe_identities","repair_current_board_teams","infer_availability","recompute_readiness"]}'
```

The repair plan reports current board blockers, safe repair counts, ready edges, edges needing review, and the next recommended action. Supported repair actions are safe identity verification, current-board team repair, conservative availability inference, local readiness recomputation, local Model Quality status refresh, and ready-edge watchlist handoff.

Recommended daily flow:

1. Open Dashboard or Settings.
2. Run Fix Ready Edges dry run.
3. Verify safe identities.
4. Repair current-board teams.
5. Infer availability only from fresh covered official reports.
6. Manually review remaining availability by matchup/team.
7. Watch ready edges when they appear.
8. Manually refresh watched markets before tip, then compute closing lines and Model Quality after games.

In strict mode, unknown availability remains blocking unless official inference or manual review resolves it. In the local MVP default mode, unknown availability can be policy-default available and will no longer block readiness by itself. Manual “available today” statuses are explicit user actions and follow the existing game-day expiry/staleness rules. Readiness repair can still end with zero ready edges when the board has no strong model edge or when identity, logs, or game context remain insufficient.

## Corroboration And Conviction

v0.7 adds a deterministic evidence layer on top of existing projections and readiness. It does not replace `player_history_v1`, does not weaken readiness gates, and does not promote supplemental sources.

Prop evidence and grouped dashboard markets now include:

- Market vs Model: model probability, market-implied probability, no-vig probability when both sides are present, probability edge, and selected side.
- Corroboration: deterministic support/conflict/missing signals for minutes, rates, recent role, opponent/team context, game environment, teammate context, availability, and available movement context.
- Data quality: readiness-aware quality score and caps for identity, logs, availability, game context, model version, and missing data.
- Conviction: an explainable score/label using edge, data quality, corroboration, and market movement, with hard caps for unavailable or needs-review records.

Conviction labels are `strong_play`, `play`, `lean`, `pass`, `avoid`, `needs_review`, and `unavailable`. Conviction is an evidence/triage score, not a profitability claim. Historical conviction analytics remain sparse until snapshots are generated and graded outcomes accumulate.

```bash
curl http://127.0.0.1:8000/api/model-quality/conviction
curl http://127.0.0.1:8000/api/props/{prop_snapshot_id}/evidence
```

To prepare a small evaluation sample without refreshing odds:

```bash
curl -X POST http://127.0.0.1:8000/api/model-quality/conviction-evaluation-run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true,"watch_ready_edges":false,"max_watch_count":5}'
```

## Current-Board Team Repair

Odds player props can arrive without player-team metadata. `POST /api/ops/repair-current-board-teams` fills safe current-board team assignments without guessing:

- existing explicit player team wins
- verified/manual/source-ID/logged match team can assign when it is in the current Odds game
- exact single logged team-aware candidate can assign with lower confidence
- ambiguous candidates, multiple current games, and off-game teams are skipped

Team assignment provenance is included in grouped dashboard markets and prop evidence. If assigning `players.team_id` would collide with an existing normalized ESPN/stat player, the repair stores assignment provenance separately and still surfaces the team for readiness and availability review.

## Game Odds Context

The Odds API refresh now requests player props separately from game markets (`h2h`, `spreads`, `totals`). Game odds rows are stored with sync tags when available. Game context normalizes spread as the home-team spread, computes representative spread/total from latest sportsbook rows, and exposes home/away/team/opponent implied totals when sign conventions are clear.

## Watchlist And Line Movement

The Watchlist tracks saved grouped markets or exact sportsbook offers over future Odds syncs. Use Watch on a grouped card to save the current best offer for that player/market, or Watch on an offer slot / prop detail page to preserve the exact `prop_snapshot_id`, book, line, and side.

Watchlist movement compares the original watched state to the current latest board:

- Over/MORE watches: lower lines are better and higher lines are worse.
- Under/LESS watches: higher lines are better and lower lines are worse.
- No side: line movement is reported as neutral.
- Same-book movement is tracked separately from best-market movement.
- Recommendation, confidence, readiness, availability, book changes, disappeared offers, and grading results are stored as watchlist events.

Use the manual Watchlist refresh and trusted watchlist-only Odds mode when you intentionally want a new movement snapshot. There is no push notification system; use the Watchlist page or Settings Manual Operations panel to inspect freshness and movement.

Ready Edge actions can watch selected ready grouped markets or all ready grouped markets. Duplicate active watches are skipped by the same group/side/book rules as normal Watchlist creation.

## Model Quality Activation

The Model Quality page measures whether the projection layer is producing useful, gradeable, and calibratable records. v0.5.1 adds an activation workflow that prepares the data needed for calibration and CLV without consuming Odds API quota by default.

Run the activation workflow from `/model-quality` or call:

```bash
curl -X POST http://127.0.0.1:8000/api/model-quality/activate \
  -H 'Content-Type: application/json' \
  -d '{"auto_reconcile":true,"compute_closing":true,"grade_finals":true,"refresh_board":false}'
```

Activation captures before/after metrics, runs reconciliation audit, auto-links only high-confidence single-candidate games, computes closing-line proxies, grades final games, refreshes grading coverage, and returns warnings plus next actions. Set `refresh_board=true` only when you intentionally want the workflow to spend live Odds API quota.

### Reconciliation Repair

`GET /api/reconciliation/audit` returns linked games, unlinked Odds games, unlinked ESPN games, candidate suggestions, candidate score, match reasons, failure reasons, ambiguity, and prop count affected. The Model Quality page shows suggested manual links and existing links. Manual repair uses:

```bash
curl -X POST http://127.0.0.1:8000/api/reconciliation/link \
  -H 'Content-Type: application/json' \
  -d '{"odds_game_id":1,"espn_game_id":2,"confidence":1.0,"notes":"verified"}'
```

Bad links can be soft-unlinked:

```bash
curl -X DELETE http://127.0.0.1:8000/api/reconciliation/link/{id}
```

Ambiguous candidates are never auto-linked.

### Closing-Line Proxy Lifecycle

Closing-line proxy means the latest stored prop snapshot before game start for each `game_id + player_id + prop_type + bookmaker`. If no pregame row exists, the service can use the latest snapshot before final status when available. Missing data is reported explicitly.

Compute proxies:

```bash
curl -X POST http://127.0.0.1:8000/api/lines/compute-closing
```

Optional filters:

```bash
curl -X POST 'http://127.0.0.1:8000/api/lines/compute-closing?game_id=1&dry_run=true'
curl 'http://127.0.0.1:8000/api/lines/closing?date_from=2026-06-01&date_to=2026-06-30'
```

The response includes coverage by method, market, bookmaker, sync run, examples, last computed time, and unavailable reasons such as missing game start, no pregame snapshot, missing bookmaker, or missing group identity. The write is idempotent.

### Probability Coverage

Calibration uses the side-specific model probability:

- `MORE` / `OVER`: `probability_more`, with `prob_over` fallback.
- `LESS` / `UNDER`: `probability_less`, with `prob_under` fallback.
- Missing side/probability is not invented; it is counted with a reason.

Check coverage:

```bash
curl http://127.0.0.1:8000/api/model-quality/probability-coverage
```

### v0.8.9 Projection Reliability

`player_history_v3` keeps the v2 component means, adds position-aware role classification, bounded minutes-regime detection, and a smoothed empirical probability stage. Probability evidence is stored as analytical, empirical-hybrid, and final calibrated values so Model Quality can compare each stage.

Calibration profiles use grouped cluster-primary outcomes and monotonic isotonic knots. Overall profiles require 200 outcomes across 20 game dates; narrower profiles require 120 outcomes across 20 dates. A profile activates only when walk-forward Brier improves and family regression guards pass. Rebuilding profiles is local and does not call an odds or stats provider:

```bash
curl http://127.0.0.1:8000/api/model-quality/probability-calibration
curl -X POST http://127.0.0.1:8000/api/model-quality/probability-calibration/rebuild \
  -H 'Content-Type: application/json' \
  -d '{"model_version":"player_history_v3","dry_run":true}'
curl http://127.0.0.1:8000/api/model-quality/model-comparison
```

New v3 projections also store an isolated v2 shadow projection for the same prop input. Shadow rows never affect board recommendations or readiness.

### v0.8.9.1 Evaluation Integrity

New projections freeze an `as_of` cutoff and immutable context so later ESPN results cannot enter historical features. Grading requires the linked ESPN game to be final, matchup rankings use the correct most-allowed direction, and stored historical recommendations are reported separately from counterfactual current-rule recalibration.

- `GET /api/model-quality/evaluation-integrity` reports provenance and prospective/retrospective T-60 coverage.
- `POST /api/model-quality/evaluation-integrity/rebuild` defaults to a dry-run retrospective candidate audit.
- Player logs, splits, team context, and matchup context accept an optional `as_of` query parameter.

### v0.9.2–v0.9.3 Reliability Checkpoints

Evaluation samples are now classified as `t60_qualified`, `early_pregame`, `post_tip_ineligible`, or `missing_time`. Only prospective T-60 rows within the configured two-hour window count toward calibration and activation. Context is also game-specific: a run from another slate is `missing`, while a run older than `CONTEXT_FRESHNESS_MINUTES` or older than the current board is `stale`. Missing/stale context stays visible but is excluded from automatic evaluation/watch selection.

`player_history_v3_1` is a shadow-only reliability candidate. It replaces the deterministic blowout penalty with normal-rotation and blowout-rotation minutes scenarios. Residual context profiles require 80 grouped cluster-primary outcomes across 10 game dates and remain inactive below those gates.

```bash
curl http://127.0.0.1:8000/api/model-quality/evaluation-integrity
curl -X POST http://127.0.0.1:8000/api/model-training/v3-1/rebuild \
  -H 'Content-Type: application/json' -d '{"dry_run":true}'
curl http://127.0.0.1:8000/api/model-quality/context-adjustments
curl -X POST http://127.0.0.1:8000/api/model-quality/context-adjustments/rebuild \
  -H 'Content-Type: application/json' -d '{"model_version":"player_history_v3","dry_run":true}'
```

v3.1 cannot replace active v3 until its paired comparison has at least 20 game dates, improves minutes MAE by 3%, does not regress aggregate MAE or Brier, and keeps each major market family within the 5% regression guard.

### v0.9.4 Opportunity Shadow + Manual T-60 Capture

`player_history_v3_2` is a shadow-only opportunity model. It decomposes points into 2PA, 3PA, and FTA volume plus league-shrunk efficiency; projects offensive and defensive rebounds separately; shrinks assists by as-of role/position baselines; and derives combo props from 4,000 deterministic correlated component draws. It never changes the production v3 recommendation, board order, readiness, conviction, watchlist, or grading.

The Operator page includes a manual T-60 capture step. It only targets selected games whose pregame qualification window is open. The default `core` capture requests points, rebounds, assists, threes, spread, and total in one per-game call; `include_game_context=false` retains the four-credit `core_props_only` path. It never requests H2H, secondary markets, Bovada, or Hermes. A live capture requires explicit quota confirmation; dry runs make no provider calls or writes.

```bash
curl -X POST http://127.0.0.1:8000/api/model-training/v3-2/rebuild \
  -H 'Content-Type: application/json' -d '{"dry_run":true}'
curl http://127.0.0.1:8000/api/model-quality/v3-2-validation
curl 'http://127.0.0.1:8000/api/model-quality/slate-review?game_date=2026-07-13'
curl -X POST http://127.0.0.1:8000/api/operator/run-step \
  -H 'Content-Type: application/json' \
  -d '{"step":"capture_t60_core","dry_run":true,"selected_game_ids":[]}'
```

Activation remains unavailable in v0.9.4. The validation endpoint requires at least 200 prospective cluster-primary samples across 20 T-60 dates plus MAE, Brier, log-loss, minutes, and market-family gates before promotion should be considered.

### v0.9.7 Prospective Capture + Market Baseline

Prospective T-60 samples now preserve their capture conditions: minutes to tip, source sync run, context run/status, availability source/freshness, Hermes-review state, sportsbook/offer coverage, and frozen game context. A context review completed after the odds capture but before tip can annotate that same prospective sample; post-tip context is never attached.

The Operator distinguishes `too_early`, `window_open`, `captured`, `missed`, `postponed`, `cancelled`, and `missing_time` games. ESPN postponed/cancelled events are retained even when no box score exists. Grading diagnostics distinguish settled outcomes from `player_dnp_void`, `game_postponed_void`, `game_cancelled_void`, `missing_player_log`, and `unreconciled` rows.

The market baseline is built from stored trusted offers in the same sync run. It records one main line per book, median/dispersion, best executable MORE/LESS offers, and no-vig probabilities only among books posting the same modal line. BetRivers and other configured exclusions remain out of the benchmark. This is evaluation data only and never changes projected means, probabilities, readiness, conviction, recommendations, or board ordering.

```bash
curl http://127.0.0.1:8000/api/model-quality/market-baseline
curl http://127.0.0.1:8000/api/model-quality/prospective-reliability
curl -X POST http://127.0.0.1:8000/api/model-quality/market-baseline/rebuild \
  -H 'Content-Type: application/json' -d '{"dry_run":true}'
```

The baseline rebuild uses stored SQLite rows only and makes zero provider calls. Model Quality compares active v3, shadow v3.2/v3.4, and sportsbook consensus only on prospective, pre-tip, T-60-qualified, cluster-primary outcomes.

### v0.9.8 Rebound Opportunity + Price Reliability

`player_history_v3_5` is a rebound-only shadow model. It models offensive and defensive rebounds from as-of missed-shot opportunities, projected minutes/blowout scenarios, position-shrunk capture rates, and confirmed teammate absences. Unresolved teammate availability widens uncertainty but does not move the mean. The model is deterministic and never affects production v3 recommendations, readiness, conviction, board ordering, or pick volume.

Rebound price diagnostics compare the exact selected offer with the stored trusted-book median/main line and same-line no-vig consensus. The consensus remains an evaluation benchmark; market prices never enter the projected rebound mean.

```bash
curl -X POST http://127.0.0.1:8000/api/model-training/v3-5/rebuild \
  -H 'Content-Type: application/json' -d '{"dry_run":true}'
curl http://127.0.0.1:8000/api/model-quality/v3-5-validation
curl http://127.0.0.1:8000/api/model-quality/rebound-price-reliability
```

Promotion is not available in this version. Evaluation requires 200 prospective rebound samples across 20 T-60 game dates, at least 3% MAE improvement, at least `0.005` Brier improvement, non-regressing log loss, and stable MORE/LESS performance.

### v0.9 Learned Projection Engine (Shadow)

`player_history_v4` is a time-safe scikit-learn research model. It trains deterministic minutes and component models from expanding as-of player-game features, then derives combo and fantasy distributions through correlated residual simulation. The learned output is shadow-only: v3 continues to control the dashboard, readiness, conviction, watchlist, and grading.

Artifacts are written under ignored `data/models/` with their SHA-256 digest, feature-schema hash, training cutoff, and validation metrics. Training and validation are local and never call Odds, ESPN, Bovada, or Hermes.

```bash
curl -X POST http://127.0.0.1:8000/api/model-training/v4/rebuild \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true}'
curl http://127.0.0.1:8000/api/model-quality/v4-validation
curl http://127.0.0.1:8000/api/model-quality/v3-v4-comparison
```

Activation is deliberately blocked unless historical and prospective gates pass. A failed experiment stays visible in Model Quality instead of replacing the stronger production baseline.

### v1.0 Prediction Reliability Rebuild

New projections now create an immutable `prediction_decisions` row in the same transaction as the projection and recommendation. The row freezes the prediction-time raw/calibrated label, side, confidence, model probability, no-vig market probability, model-versus-market edge, and context provenance. Model Quality, probability calibration, and context-profile training use only exact prospective T-60 samples linked to these frozen decisions; later dashboard reads or recalibration cannot rewrite historical performance.

Dashboard and evidence GET requests are read-only. Dynamic conviction remains an explanation layer and is not used to rank automatic evaluation candidates. Candidate ranking now requires a positive model-versus-market edge and treats prediction reliability as a separate input.

`player_history_v5` is a time-safe, cross-fitted component shadow model. It learns bounded residual corrections over a rolling player baseline, trains component models with out-of-fold minutes, derives scoring/rebounding/assist distributions from opportunity components, and keeps sportsbook lines out of projected means. It has no activation endpoint and cannot affect production v3 recommendations, readiness, board order, watchlist, conviction, or grading.

```bash
curl -X POST http://127.0.0.1:8000/api/model-training/v5/rebuild \
  -H 'Content-Type: application/json' -d '{"dry_run":true}'
curl http://127.0.0.1:8000/api/model-quality/v5-validation
curl http://127.0.0.1:8000/api/model-quality/v3-v5-comparison
```

The dry run uses stored SQLite logs only and writes neither artifacts nor database rows. Promotion consideration requires at least 200 paired prospective T-60 cluster-primary outcomes across 20 dates, a 3% MAE improvement, a `0.005` Brier improvement, non-regressing log loss, and no major market-family MAE regression above 5%. Until then, `player_history_v3` remains active.

### v1.1 Trustworthy Prospective Evaluation

The Operator `T-60 Core + Context` step is the canonical model-evaluation capture. It targets selected games only, requests points, rebounds, assists, threes, spreads, and totals, estimates six credits per game, requires explicit quota confirmation, and blocks duplicate captures inside a 10-minute cooldown.

Each new trusted projection now freezes a stable decision key plus:

- exact game, player, prop, book, line, prices, source, trust level, and sync run;
- raw and calibrated labels, sides, probabilities, confidence, and model-versus-market edge;
- readiness, conviction, availability, policy-default status, feature cutoff, and input hash.

The matching evaluation sample freezes the same decision, its v3.2 shadow prediction, T-60 distance, context/Hermes state, market-consensus reference, and one deterministic `cluster_primary` choice. Evaluation sources are explicit:

- `trusted_prospective_t60`
- `trusted_early_pregame`
- `experimental_bovada_observational`
- `retrospective`
- `posttip`

Only learning-eligible trusted T-60 cluster-primary rows enter calibration, context-profile training, or activation evidence. Bovada, retrospective rows, early snapshots, post-tip rows, and legacy rows without frozen decisions remain visible but cannot promote a model.

Model Quality now reports probability and model-edge buckets, monotonicity checks, and separate milestones. The first `50` samples across `5` game dates allow directional review only. Activation remains unavailable until at least `200` prospective samples across `20` dates pass the existing paired MAE, Brier, log-loss, and market-family gates.

**That 200/20 rule was later found to be underpowered, and is kept here as a lesson rather than a target.** At 20 game dates the smallest Brier difference detectable at 80% power is roughly 0.0086-0.0116, while an economically meaningful edge is about 0.0035 - so reaching the target and reporting "no significant difference" would not have distinguished "no edge" from "an edge worth having". Detecting an edge that size needs 122-219 dates. See [docs/model-evaluation-findings.md](docs/model-evaluation-findings.md); do not spend money collecting toward this number.

```bash
curl http://127.0.0.1:8000/api/operator/slate
curl -X POST http://127.0.0.1:8000/api/operator/run-step \
  -H 'Content-Type: application/json' \
  -d '{"step":"capture_t60_core","dry_run":true,"selected_game_ids":[],"include_game_context":true}'
curl http://127.0.0.1:8000/api/model-quality/evaluation-integrity
curl http://127.0.0.1:8000/api/model-quality/prospective-reliability
```

### CLV Readiness

CLV is only meaningful when graded or watched rows overlap stored closing proxies. Check readiness:

```bash
curl http://127.0.0.1:8000/api/model-quality/clv-readiness
```

The readiness block reports closing snapshot count, graded result count, graded rows with closing proxy, watchlist rows with closing proxy, overlap rate, missing reasons, and next actions. If old graded rows predate the closing table, the page will explain that instead of showing misleading CLV.

### Recommended Model Quality Cycle

1. Refresh board.
2. Repair identity, teams, and availability readiness.
3. Watch interesting props before games.
4. Refresh board over time to store line movement snapshots.
5. Compute closing-line proxies before/after games.
6. Grade final games after games are final.
7. Run Model Quality activation.
8. Review reconciliation coverage, grading coverage, probability coverage, CLV readiness, calibration, and performance.

## Testing

```bash
pnpm test
pnpm build
```

## Current Limitations

- Identity matching may need manual overrides, especially when Odds and ESPN names are only normalized-name matches.
- WNBA injury parsing is best effort; manual availability entry is the reliable fallback for explicit statuses.
- Local MVP default assumes players are available unless explicitly listed or manually marked otherwise. This is transparent and reversible, but it is still an assumption.
- Opponent context is team-level from ESPN logs only.
- Game spread/total context only appears when stored game odds snapshots include those markets.
- Watchlist movement uses stored Odds sync snapshots; no paid historical odds feed is included.
- Closing-line and CLV analytics depend on refresh frequency and overlap between watched/graded rows and stored closing proxies.
- Calibration remains directional until probability coverage is high and buckets have enough graded rows.
- Conviction analytics remain directional until enough conviction snapshots overlap graded results and closing-line proxies.
- Background scheduling is removed; all refresh, source, and analytics operations are manual.
- Retention is report-only; there is no destructive cleanup endpoint.
- No on/off splits, defender assignments, full play-by-play rotation modeling, screenshot upload, public accounts, automated Cloudflare setup, external push notifications, or real Codex-login analyst bridge replacement yet.
- The app is private tooling and does not place bets.
