# Conviction Evaluation Workflow

This workflow measures whether Prop Commander conviction scores help prioritize WNBA props. It does not change projections, weaken readiness, call Bovada, or make profitability claims.

## Setup

Start the app with the local MVP availability policy:

```bash
cd apps/api
SCHEDULER_ENABLED=false \
AVAILABILITY_DEFAULT_POLICY=assume_available_unless_listed \
../../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open:

```text
http://127.0.0.1:8000/dashboard
```

## Daily Evaluation Loop

1. Refresh the board in `major` mode only when you intend to spend Odds API quota.
2. Review Ready Edges on the Dashboard.
3. Confirm policy-default availability warnings are acceptable for private MVP use.
4. Open Model Quality and dry-run conviction evaluation candidates.
5. Watch 3-5 selected ready edges, or use Watch top 5 from the Conviction Evaluation card.
6. Refresh board/watchlist before games to capture line movement snapshots.
7. Compute closing-line proxies after pregame snapshots exist.
8. Grade final games after the slate is final.
9. Run Model Quality activation.
10. Review conviction buckets, availability-source segments, hit rate, projection error, CLV, and small-sample warnings.

## API

Dry-run candidates without writing watchlist rows:

```bash
curl -X POST http://127.0.0.1:8000/api/model-quality/conviction-evaluation-run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true,"watch_ready_edges":false,"max_watch_count":5,"min_conviction_score":58,"labels":["lean","play","strong_play"]}'
```

Create evaluation watchlist samples:

```bash
curl -X POST http://127.0.0.1:8000/api/model-quality/conviction-evaluation-run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":false,"watch_ready_edges":true,"max_watch_count":5,"min_conviction_score":58,"labels":["lean","play","strong_play"]}'
```

Then refresh and evaluate:

```bash
curl -X POST http://127.0.0.1:8000/api/watchlist/refresh
curl -X POST http://127.0.0.1:8000/api/lines/compute-closing
curl -X POST http://127.0.0.1:8000/api/results/grade-final-games
curl -X POST http://127.0.0.1:8000/api/model-quality/activate \
  -H 'Content-Type: application/json' \
  -d '{"auto_reconcile":true,"compute_closing":true,"grade_finals":true,"refresh_board":false}'
```

## What Gets Preserved At Watch Time

Evaluation samples preserve:

- conviction score and label
- readiness status
- availability status, source, freshness, and policy-default flag
- model probability
- market probability
- model-vs-market edge
- top corroboration signals
- known gaps

This lets Model Quality evaluate the decision context at the time the prop was watched instead of relying only on recalculated future context.

## Interpretation Rules

- Policy-default availability is an assumption, not verified injury data.
- Small samples should not be trusted.
- CLV depends on repeated pregame snapshots.
- Conviction is an evidence score, not a betting guarantee.
- Do not promote Bovada or supplemental rows into trusted results.
