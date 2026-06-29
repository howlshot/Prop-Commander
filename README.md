# Prop Commander

Private WNBA-first prop intelligence dashboard for odds ingestion, stat-backed projections, identity matching, availability context, game-market context, grouped prop review, readiness checks, and grading.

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

## Operating Workflow

1. Refresh the current board and readiness state:

```bash
curl -X POST http://127.0.0.1:8000/api/ops/refresh-current-board
```

This runs the current Odds refresh, checks ESPN stat freshness, reconciles games, attempts injury refresh, and returns current-board readiness metrics. Odds refresh is the critical step; ESPN and injury provider failures return warnings so the board remains usable.

2. If you need separate manual steps, refresh Odds data:

```bash
curl -X POST http://127.0.0.1:8000/api/refresh/today
```

3. Refresh ESPN stat history:

```bash
curl -X POST 'http://127.0.0.1:8000/api/stats/refresh/recent?days=45'
```

4. Reconcile Odds games to ESPN games:

```bash
curl -X POST http://127.0.0.1:8000/api/games/reconcile
```

5. Refresh injuries:

```bash
curl -X POST http://127.0.0.1:8000/api/injuries/refresh
```

6. Open Settings, use Current Board Readiness, verify safe identity rows, add manual overrides for unsafe matches, review availability, and add manual player statuses when needed.
7. Review the grouped dashboard. Top Edges are actionability-gated; blocked edges appear under Edges Needing Review.
8. Add watched props from a grouped card, sportsbook offer slot, or prop detail page.
9. Open Watchlist and use Refresh Board + Watchlist to update line movement.
10. Grade final games:

```bash
curl -X POST http://127.0.0.1:8000/api/results/grade-final-games
```

## Core API

- `GET /api/health`
- `GET /api/dashboard`
- `GET /api/dashboard/grouped`
- `POST /api/ops/refresh-current-board`
- `POST /api/refresh/today`
- `POST /api/refresh/game/{game_id}`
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
- `GET /api/watchlist`
- `POST /api/watchlist`
- `PATCH /api/watchlist/{id}`
- `DELETE /api/watchlist/{id}`
- `POST /api/watchlist/{id}/refresh`
- `POST /api/watchlist/refresh`
- `GET /api/watchlist/{id}/history`
- `GET /api/settings/status`
- `GET /api/projections/audit`
- `GET /api/matching/review-queue`
- `POST /api/matching/review/{prop_player_id}/verify`
- `GET /api/injuries/review-queue`

## Identity Matching

Settings includes an Identity Matching section for low-confidence, unmatched, ambiguous, and manual rows. v0.3.2 adds a current-board review queue with one row per affected prop player, plus a safe Verify action for exact unique ESPN/stat candidates with logs.

Endpoints:

- `GET /api/matching/status`
- `GET /api/matching/review-queue`
- `POST /api/matching/review/{prop_player_id}/verify`
- `GET /api/matching/candidates?name={name}&team={team}`
- `POST /api/matching/overrides`
- `PUT /api/matching/overrides/{id}`
- `DELETE /api/matching/overrides/{id}`
- `POST /api/matching/rebuild`
- `POST /api/matching/override` compatibility alias

Manual overrides and safe verified rows set confidence to `1.0` and verified to `true`.

## Injury And Availability

The official injury parser is conservative. Use the Settings Availability Review queue when current-board players are unknown, missing, or stale. Manual status entry is the reliable fallback when the parser misses a player or when status needs immediate correction.

Endpoints:

- `POST /api/injuries/refresh`
- `POST /api/injuries/manual`
- `GET /api/injuries/status`
- `GET /api/injuries/review-queue`
- `GET /api/injuries/reports/{id}/raw`
- `PUT /api/injuries/statuses/{id}`
- `POST /api/injuries/statuses/{id}/expire`

Manual statuses default to stale after 24 hours unless `expires_at` or `report_date` is provided.

## Current-Board Readiness

Grouped dashboard markets and prop evidence include a readiness block:

- `ready`: high-confidence identity, player-history projection, known/fresh availability, and no major context gaps.
- `limited`: projection is usable but has warnings such as stale/unknown availability, low sample size, or missing spread/total.
- `needs_review`: identity is low-confidence/ambiguous/unmatched or matched logs are missing.
- `unavailable`: player is out or inactive.

The board keeps model labels visible but gates actionability. A `PLAY` can appear as “needs review” until identity, logs, availability, and game context are repaired.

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

There is no scheduler or push notification system yet. Use Watchlist's Refresh Board + Watchlist button to run the current-board refresh and then recompute watchlist movement summaries.

## Testing

```bash
pnpm test
pnpm build
```

## Current Limitations

- Identity matching may need manual overrides, especially when Odds and ESPN names are only normalized-name matches.
- WNBA injury parsing is best effort; manual availability entry is the reliable fallback.
- Opponent context is team-level from ESPN logs only.
- Game spread/total context only appears when stored game odds snapshots include those markets.
- Watchlist movement uses stored Odds sync snapshots; no paid historical odds feed or background scheduler is included yet.
- No on/off splits, defender assignments, full play-by-play rotation modeling, screenshot upload, public accounts, automated Cloudflare setup, or real Codex-login analyst bridge replacement yet.
- The app is private tooling and does not place bets.
