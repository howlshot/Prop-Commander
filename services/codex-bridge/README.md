# Prop Commander Local Bridge

Local-only bridge target for AI prop explanations.

Run it on localhost:

```bash
../../.venv/bin/uvicorn bridge:app --host 127.0.0.1 --port 8765
```

The current implementation returns a deterministic fact-packet explanation. It keeps the same `/status` and `/analyze-prop` shape intended for a later Codex-login runner, so the backend/browser contract does not need to change.

