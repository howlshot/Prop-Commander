# Pre-Game Context Refresh

Prop Commander v0.7.5 adds a context freshness pass that runs after board refresh and before Ready Edge selection. It is designed to catch late availability, teammate absence, and role-risk notes without rewriting projections or using AI as a source of truth.

## What It Does

- Reads the current grouped board.
- Checks current-board player availability using explicit statuses and the configured availability default policy.
- Detects unavailable or unresolved impact teammates from stored status rows and ESPN log-derived team context.
- Stores append-only audit rows in `context_refresh_runs`, `context_player_updates`, and `context_prop_impacts`.
- Optionally sends a structured context packet to the localhost AI bridge.
- Adds latest context metadata to dashboard, prop evidence, and Settings.

## API

```bash
curl -X POST http://127.0.0.1:8000/api/context/pre-game-refresh \
  -H 'Content-Type: application/json' \
  -d '{"include_ai":false,"dry_run":false}'
```

With AI review:

```bash
curl -X POST http://127.0.0.1:8000/api/context/pre-game-refresh \
  -H 'Content-Type: application/json' \
  -d '{"include_ai":true,"dry_run":false}'
```

Focused to a game:

```bash
curl -X POST http://127.0.0.1:8000/api/context/pre-game-refresh \
  -H 'Content-Type: application/json' \
  -d '{"game_ids":[2],"include_ai":true,"dry_run":false}'
```

Status:

```bash
curl http://127.0.0.1:8000/api/context/status
```

## Rules

- The refresh does not call The Odds API.
- The refresh does not call Bovada or supplemental sources.
- The refresh does not mark unknown players available.
- Policy-default availability remains an explicit assumption and is labeled as such.
- AI output is advisory and stored separately; it does not overwrite manual or official statuses.
- Manual or official statuses always have priority over AI notes.

## Daily Timing

1. Refresh the board in `major` mode only when intended.
2. Run Pre-Game Context Refresh.
3. Run Context + AI Review if the localhost bridge is available.
4. Review role-shift notes and unavailable/unresolved player warnings.
5. Select Ready Edges or run conviction evaluation.
6. Repeat 30-60 minutes before tip.
7. After final, compute closing proxies, grade, and activate Model Quality.

## What To Look For

- `unavailable_players`: current-board players explicitly out/inactive.
- `affected_teammates`: props where a high-minute/high-production teammate is out or unresolved.
- `prop_impacts`: specific prop-level context notes.
- `ai.status`: `success`, `failed`, `unavailable`, or `skipped`.
- `next_action`: the recommended operational step after the refresh.
