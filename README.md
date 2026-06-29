# Prop Commander

Private WNBA-first prop intelligence dashboard.

## Local Setup

1. Copy `.env.example` to `.env.local` and set `ODDS_API_KEY`.
2. Install dependencies:

```bash
pnpm setup
```

3. Run both services:

```bash
pnpm dev
```

Frontend: `http://127.0.0.1:5173`

Backend: `http://127.0.0.1:8000`

## First Data Pull

Use the dashboard refresh button, or call:

```bash
curl -X POST http://127.0.0.1:8000/api/refresh/today
```

Then load recent ESPN stat history for player-history projections:

```bash
curl -X POST 'http://127.0.0.1:8000/api/stats/refresh/recent?days=45'
```

The Odds API key is read from `.env.local` or `.env` and is never returned to the browser.

## Core API

- `GET /api/dashboard`
- `POST /api/refresh/today`
- `POST /api/stats/refresh/recent`
- `POST /api/games/reconcile`
- `GET /api/props/{prop_snapshot_id}`
- `GET /api/props/{prop_snapshot_id}/evidence`
- `GET /api/players/{player_id}/logs`
- `GET /api/players/{player_id}/splits`
- `GET /api/matching/status`
- `GET /api/projections/audit`
- `POST /api/results/grade-final-games`
- `GET /api/results`
- `GET /api/settings/status`
