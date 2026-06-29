from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from .espn import refresh_recent
from .game_reconciliation import reconcile_games
from .injuries import refresh_injuries
from .odds_api import refresh_today
from .queries import latest_sync, model_readiness_coverage, projection_audit


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _espn_refresh_needed() -> bool:
    sync = latest_sync("espn", "success")
    if not sync:
        return True
    finished = _parse_time(sync.get("finished_at") or sync.get("started_at"))
    if finished is None:
        return True
    return datetime.now(timezone.utc) - finished > timedelta(hours=24)


def _next_repair_action(coverage: dict[str, Any]) -> str:
    sync = coverage.get("sync") or {}
    identity = coverage.get("identity") or {}
    availability = coverage.get("availability") or {}
    game = coverage.get("gameEnvironment") or {}
    readiness = coverage.get("readiness") or {}
    if sync.get("legacy_fallback_active"):
        return "Run a fresh odds refresh to sync-tag the current board."
    if int(identity.get("low_confidence_markets") or 0) or int(identity.get("unmatched_markets") or 0):
        return "Review identity matches for current-board players."
    if int(availability.get("unknown_or_missing_markets") or 0) or int(availability.get("stale_markets") or 0):
        return "Add or refresh current-board availability statuses."
    if int(game.get("missing_spread_or_total_markets") or 0):
        return "Refresh game odds context or confirm spread/total coverage is unavailable."
    if int(readiness.get("actionable_markets") or 0):
        return "Current board is ready for watchlist and line-movement work."
    return "Refresh current board and review readiness warnings."


async def refresh_current_board() -> dict[str, Any]:
    settings = get_settings()
    steps: dict[str, Any] = {}
    warnings: list[str] = []
    ok = True

    try:
        steps["odds"] = await refresh_today()
    except Exception as exc:
        ok = False
        steps["odds"] = {"status": "failed", "error": str(exc), "configured": settings.has_odds_key}
        warnings.append(f"Odds refresh failed: {exc}")

    if _espn_refresh_needed():
        try:
            steps["stats"] = await refresh_recent(days=45)
        except Exception as exc:
            steps["stats"] = {"status": "warning", "error": str(exc)}
            warnings.append(f"ESPN stats refresh failed: {exc}")
    else:
        steps["stats"] = {"status": "skipped", "reason": "Latest successful ESPN sync is less than 24 hours old."}

    try:
        steps["reconciliation"] = reconcile_games()
    except Exception as exc:
        steps["reconciliation"] = {"status": "warning", "error": str(exc)}
        warnings.append(f"Game reconciliation failed: {exc}")

    try:
        steps["injuries"] = await refresh_injuries()
        warnings.extend(steps["injuries"].get("warnings") or [])
    except Exception as exc:
        steps["injuries"] = {"status": "warning", "error": str(exc)}
        warnings.append(f"Injury refresh failed: {exc}")

    coverage = model_readiness_coverage()
    audit = projection_audit()
    return {
        "ok": ok,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "steps": steps,
        "warnings": warnings,
        "coverage": coverage,
        "audit": audit,
        "next_repair_action": _next_repair_action(coverage),
    }
