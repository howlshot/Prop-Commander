# Prop Commander

Private WNBA-first prop intelligence dashboard for odds ingestion, stat-backed projections, identity matching, availability context, grouped prop review, and grading.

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

1. Refresh Odds data:

```bash
curl -X POST http://127.0.0.1:8000/api/refresh/today
```

2. Refresh ESPN stat history:

```bash
curl -X POST 'http://127.0.0.1:8000/api/stats/refresh/recent?days=45'
```

3. Reconcile Odds games to ESPN games:

```bash
curl -X POST http://127.0.0.1:8000/api/games/reconcile
```

4. Refresh injuries:

```bash
curl -X POST http://127.0.0.1:8000/api/injuries/refresh
```

5. Open Settings, review identity matching, add manual overrides for low-confidence matches, review availability, and add manual player statuses when needed.
6. Review the grouped dashboard.
7. Grade final games:

```bash
curl -X POST http://127.0.0.1:8000/api/results/grade-final-games
```

## Core API

- `GET /api/health`
- `GET /api/dashboard`
- `GET /api/dashboard/grouped`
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
- `GET /api/settings/status`
- `GET /api/projections/audit`

## Identity Matching

Settings includes an Identity Matching section for low-confidence, unmatched, ambiguous, and manual rows.

Endpoints:

- `GET /api/matching/status`
- `GET /api/matching/candidates?name={name}&team={team}`
- `POST /api/matching/overrides`
- `PUT /api/matching/overrides/{id}`
- `DELETE /api/matching/overrides/{id}`
- `POST /api/matching/rebuild`
- `POST /api/matching/override` compatibility alias

Manual overrides set match method to `manual_override`, confidence to `1.0`, and verified to `true`.

## Injury And Availability

The official injury parser is conservative. Use manual status entry in Settings when the parser misses a player or when status needs immediate correction.

Endpoints:

- `POST /api/injuries/refresh`
- `POST /api/injuries/manual`
- `GET /api/injuries/status`
- `GET /api/injuries/reports/{id}/raw`
- `PUT /api/injuries/statuses/{id}`
- `POST /api/injuries/statuses/{id}/expire`

Manual statuses default to stale after 24 hours unless `expires_at` or `report_date` is provided.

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
- No on/off splits, defender assignments, full play-by-play rotation modeling, screenshot upload, public accounts, automated Cloudflare setup, or real Codex-login analyst bridge replacement yet.
- The app is private tooling and does not place bets.
