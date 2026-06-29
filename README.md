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
curl -X POST http://127.0.0.1:8000/refresh/today
```

The Odds API key is read from `.env.local` or `.env` and is never returned to the browser.

