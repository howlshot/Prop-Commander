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
3. Run pre-game context or Hermes review when late availability/role context matters.
4. Inspect `Clean Ready Edges` separately from `Needs Context Review`.
5. Open Model Quality and dry-run conviction evaluation candidates.
6. Watch 3-5 clean candidates, or explicitly select context-warning candidates after manual review.
7. Refresh board/watchlist before games to capture line movement snapshots.
8. Compute closing-line proxies after pregame snapshots exist.
9. Grade final games after the slate is final.
10. Run Model Quality activation.
11. Review conviction buckets, availability-source segments, context-warning samples, hit rate, projection error, CLV, and small-sample warnings.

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

By default, live evaluation watch mode auto-watches only clean candidates. Context-warning candidates are included in dry-run output, but must be selected explicitly with `selected_group_ids` after review:

```bash
curl -X POST http://127.0.0.1:8000/api/model-quality/conviction-evaluation-run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":false,"watch_ready_edges":true,"selected_group_ids":["16_398_player_points_rebounds_assists"]}'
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
- context review status, warning messages, and source links

This lets Model Quality evaluate the decision context at the time the prop was watched instead of relying only on recalculated future context.

## Interpretation Rules

- Policy-default availability is an assumption, not verified injury data.
- Hermes/context warnings are advisory, but they should be reviewed before adding an evaluation sample.
- Small samples should not be trusted.
- CLV depends on repeated pregame snapshots.
- Conviction is an evidence score, not a betting guarantee.
- Do not promote Bovada or supplemental rows into trusted results.
