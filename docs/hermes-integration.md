# Hermes Local Analyst Integration

Prop Commander v0.8 Phase 1 can call Hermes as a local-only analyst for pre-game context review. Hermes is advisory only. It does not replace The Odds API, write trusted board odds, update projections, or overwrite manual/official player availability.

## Setup

Hermes is disabled by default.

```bash
HERMES_ENABLED=false
HERMES_BIN=/Users/user/.local/bin/hermes
HERMES_TIMEOUT_SECONDS=90
HERMES_TOOLSETS=web,browser
HERMES_MAX_PROMPT_CHARS=24000
HERMES_REQUIRE_JSON=true
```

To enable local review, set `HERMES_ENABLED=true` in `.env.local`. The browser never calls Hermes directly; FastAPI runs the local Hermes CLI subprocess.

## Workflow

1. Load the current board.
2. Run `Refresh Context` for deterministic availability and role-context notes.
3. Run `Context + Hermes Review` when you want Hermes to check public sources for late status and role-shift context.
4. Review Hermes findings on prop detail before watching ready edges.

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

## Limits

Phase 1 is manual only. It does not add scheduler jobs, source promotion, trusted odds scraping, projection changes, or the full analyst bridge. If Phase 1 is stable, the next phase can add scheduled context checks and broader source probing while keeping trusted board data isolated.
