# Cloudflare Access Deployment Checklist

Prop Commander is private tooling. The intended production shape is one local FastAPI origin protected by Cloudflare Tunnel and Cloudflare Access. The app itself stays account-free for now; Cloudflare handles who can reach it.

## Build And Run The Origin

From the repo root:

```bash
pnpm setup
pnpm build
cd apps/api
../../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Origin target:

```text
http://127.0.0.1:8000
```

FastAPI serves the built React app from `apps/web/dist` when it exists. Direct frontend links such as `/dashboard`, `/settings`, `/watchlist`, `/model-quality`, `/results`, and `/props/{id}` should all return the React app. API and docs routes stay separate: `/api/*`, `/docs`, `/openapi.json`, and `/redoc` must not be swallowed by the SPA fallback.

## Required Local Environment

Use `.env.local` or process environment variables. Do not commit real values.

```bash
ODDS_API_KEY=...
PROP_COMMANDER_DB=data/app.db
APP_TIMEZONE=America/Chicago
SCHEDULER_ENABLED=false
EXPERIMENTAL_BOVADA_ENABLED=false
```

Recommended safety defaults:

```bash
ODDS_REFRESH_DEFAULT_MODE=major
ODDS_INCLUDE_H2H_DEFAULT=false
ODDS_MIN_REQUESTS_REMAINING=50
ODDS_ALLOW_ALL_MODE=false
SCHEDULER_MODE=conservative
SCHEDULER_MIN_ODDS_REQUESTS_REMAINING=50
SCHEDULER_ENABLE_BOVADA_CAPTURES=false
```

If the Odds API key has ever been pasted into a public chat, issue tracker, screenshot, or terminal recording, rotate it before exposing the app over a tunnel.

## Cloudflare Tunnel

Create and route a tunnel:

```bash
cloudflared tunnel create prop-commander
cloudflared tunnel route dns prop-commander props.yourdomain.com
cloudflared tunnel run prop-commander
```

Public hostname target:

```text
props.yourdomain.com -> http://127.0.0.1:8000
```

Equivalent `config.yml` shape:

```yaml
tunnel: prop-commander
credentials-file: /path/to/prop-commander.json

ingress:
  - hostname: props.yourdomain.com
    service: http://127.0.0.1:8000
  - service: http_status:404
```

## Cloudflare Access Policy

In Cloudflare Zero Trust:

1. Create a self-hosted Access application for `props.yourdomain.com`.
2. Allow only explicit email addresses or a small trusted group.
3. Use one-time PIN or the identity provider you already trust.
4. Do not create a public bypass policy.
5. Confirm a denied user cannot load `/dashboard`, `/settings`, `/api/health`, or `/docs`.

Friend access should be handled through Cloudflare Access allowlists only. Prop Commander does not have its own account system yet.

## Routes To Validate

From a browser after Access login:

- `/`
- `/dashboard`
- `/settings`
- `/watchlist`
- `/model-quality`
- `/results`
- one valid `/props/{id}`
- `/api/health`

Expected:

- Frontend routes load directly on refresh and from a copied link.
- `/api/health` returns JSON.
- `/docs`, `/openapi.json`, and `/redoc` are reachable only after Access login if you choose to expose them.
- No frontend route returns a FastAPI 404.

## Mobile And Friend-Access Checks

Before sharing broadly:

1. Open the Access-protected hostname from a phone off home Wi-Fi.
2. Confirm Dashboard, Settings, Watchlist, Model Quality, Results, and a prop detail page render without horizontal page overflow.
3. Confirm Settings shows Fix Ready Edges, Automation / Scheduled Jobs, notifications, and source validation without layout breakage.
4. Ask one allowlisted friend to load a direct route such as `/dashboard`.
5. Confirm one non-allowlisted browser profile is blocked by Access.

## Scheduler And Process Caveats

The scheduler is local/private infrastructure:

- It runs only while the FastAPI process is alive.
- It does not install an OS daemon.
- It does not keep the laptop awake.
- It does not automate Cloudflare.
- It is disabled by default with `SCHEDULER_ENABLED=false`.
- No-paid-calls mode does not refresh live Odds or live supplemental source data.

For a private tunnel, run the FastAPI process and `cloudflared` under a process manager you trust, or keep them manual while validating. A future deployment pass can add launchd/systemd examples.

## Source And API Safety

The Odds API remains the only trusted board source. Bovada is experimental, disabled by default, supplemental-only, and must never write to trusted `player_prop_snapshots`.

Do not expose:

- local Codex bridge ports
- raw `.env.local`
- local SQLite backups
- terminal logs containing secrets
- private admin/debug ports outside FastAPI

The optional AI/Codex bridge, if used later, must stay bound to `127.0.0.1` and be called only by the backend. The browser should never talk directly to that bridge.

## Live Validation Workflow

Recommended validation before sharing a new version:

```bash
pnpm test
pnpm build

cd apps/api
../../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then run safe checks:

```bash
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/dashboard/grouped
curl http://127.0.0.1:8000/api/readiness/repair-plan
curl -X POST http://127.0.0.1:8000/api/scheduler/run-daily-cycle \
  -H 'Content-Type: application/json' \
  -d '{"dry_run":true,"include_trusted_odds":false,"include_supplemental_sources":false,"include_local_jobs":true}'
curl -X POST http://127.0.0.1:8000/api/scheduler/run-daily-cycle \
  -H 'Content-Type: application/json' \
  -d '{"no_paid_calls":true,"include_local_jobs":true}'
```

Use a cloned database for repair-flow testing:

```bash
mkdir -p /tmp/prop-commander-live-validation
cp data/app.db /tmp/prop-commander-live-validation/audit.db
cd apps/api
PROP_COMMANDER_DB=/tmp/prop-commander-live-validation/audit.db \
  ../../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8010
```

Against the clone, validate:

- Fix Ready Edges dry run.
- safe identity verification.
- team repair.
- conservative availability inference.
- manual availability checklist behavior.
- Watch Ready Edges only when ready edges exist.
- no-paid scheduler daily cycle.

Do not bulk-mark unknown players available in the live DB unless you have independently verified the current injury/availability source.

## Public Repo Hygiene

Before pushing or sharing the repo:

```bash
git status --short
git ls-files | rg '(^|/)(\\.env|\\.env\\.local|.*\\.db|.*\\.sqlite|dist/|build/|node_modules/|.*\\.log$)'
git grep -nE 'ODDS_API_KEY=|[0-9a-f]{32}' -- .
```

Expected:

- `.env.example` contains placeholders only.
- no real API keys are tracked.
- no SQLite DB, logs, screenshots, build output, or dependency folders are tracked.
- the GitHub default branch points at a stable current branch. If it does not, update the default branch manually in GitHub settings after choosing the stable target.
