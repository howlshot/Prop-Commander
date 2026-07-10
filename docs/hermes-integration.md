# Hermes Local Analyst Integration

Prop Commander v0.8 can call Hermes as a local-only analyst for pre-game context review. Hermes is advisory only. It does not replace The Odds API, write trusted board odds, update projections, or overwrite manual/official player availability.

## Setup

Hermes is disabled by default.

```bash
HERMES_ENABLED=false
HERMES_BIN=/Users/user/.local/bin/hermes
HERMES_TIMEOUT_SECONDS=180
HERMES_TOOLSETS=web,browser
HERMES_MAX_PROMPT_CHARS=24000
HERMES_REQUIRE_JSON=true
HERMES_SCHEDULE_MAX_GAMES=6
HERMES_REVIEW_BEFORE_TIP_MINUTES=90
SCHEDULER_ENABLE_HERMES_REVIEWS=false
```

To enable local review, set `HERMES_ENABLED=true` in `.env.local`. The browser never calls Hermes directly; FastAPI runs the local Hermes CLI subprocess.

## Workflow

1. Load the current board.
2. Run `Refresh Context` for deterministic availability and role-context notes.
3. Run `Context + Hermes Review` when you want Hermes to check public sources for late status and role-shift context.
4. Review Hermes findings on prop detail before watching ready edges.
5. Treat clean ready edges separately from ready edges with Hermes/context warnings.
6. Optional: enable `hermes_context_review` as a scheduler job after manual reviews are stable.

API examples:

```bash
curl http://127.0.0.1:8000/api/hermes/status

curl -X POST http://127.0.0.1:8000/api/context/pre-game-refresh \
  -H 'Content-Type: application/json' \
  -d '{"include_ai": false, "include_hermes": true, "dry_run": false}'
```

## Safety Rules

- Hermes output is stored in `context_refresh_runs.metadata_json`.
- Source-backed Hermes notes may create advisory `context_prop_impacts`.
- Hermes never writes `player_status_snapshots`.
- Manual and official statuses always win.
- Policy-default availability stays labeled as an assumption.
- Hermes status updates and warnings are retained only when they match current-board prop players and include source evidence.
- Hermes role notes and ready-edge warnings are surfaced on Dashboard cards, Prop Detail, and at-watch evaluation context.
- Hermes should not check or prioritize WNBA official injury/game pages because they often block local automation. It should prefer ESPN, RotoWire, team news, and reputable news or beat sources. A blocked WNBA official page is not an actionable warning by itself.
- No login scraping, CAPTCHA bypass, stealth, proxies, or private endpoints are allowed.

## JSON Contract

Hermes must return JSON only:

```json
{
  "status": "success",
  "confidence": "low|medium|high",
  "sources_checked": [
    {"label": "source name", "url": "https://...", "checked_at": "ISO timestamp"}
  ],
  "status_updates": [
    {
      "player_name": "A'ja Wilson",
      "team_name": "Las Vegas Aces",
      "status": "out|questionable|doubtful|available|unknown",
      "confidence": "low|medium|high",
      "source_url": "https://...",
      "snippet": "short source-backed text",
      "note": "why this matters"
    }
  ],
  "role_shift_notes": [
    {
      "affected_player_name": "Jackie Young",
      "team_name": "Las Vegas Aces",
      "reason": "High-usage teammate listed out.",
      "confidence": "low|medium|high",
      "source_url": "https://...",
      "props_to_review": ["player_points", "player_points_assists"]
    }
  ],
  "ready_edge_warnings": [
    {
      "player_name": "Player",
      "prop_type": "player_points",
      "warning": "Late context makes this edge need review.",
      "source_url": "https://..."
    }
  ],
  "warnings": []
}
```

If Hermes times out, is disabled, is missing, or returns invalid JSON, Prop Commander stores warnings and keeps the regular board/context flow usable.

## Scheduler

Phase 2 adds an opt-in scheduler job named `hermes_context_review`.

```bash
curl -X POST http://127.0.0.1:8000/api/scheduler/jobs/hermes_context_review/run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true}'
```

Live scheduled Hermes reviews require `SCHEDULER_ENABLE_HERMES_REVIEWS=true` unless the job is run manually with `force=true`.

```bash
curl -X POST http://127.0.0.1:8000/api/scheduler/jobs/hermes_context_review/run \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":false,"force":true}'
```

The job only targets today's current-board games, limited by `HERMES_SCHEDULE_MAX_GAMES`. Dry runs build the packet and scheduler history only; they do not call Hermes or write context rows.

Recommended timing:

1. Manual context refresh after board load.
2. Hermes review 90 minutes before first tip.
3. Hermes review again 30-60 minutes before tip when you are actively selecting ready edges.
4. Review resulting prop impacts before adding evaluation/watchlist items.

## Limits

Hermes does not add source promotion, trusted odds scraping, projection changes, or the full analyst bridge. A later phase can evaluate broader source probing while keeping trusted board data isolated.
