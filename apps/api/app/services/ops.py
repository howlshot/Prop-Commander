from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from .availability_inference import infer_current_board_availability
from .espn import refresh_recent
from .entity_matching import identity_review_queue, verify_safe_identity_reviews
from .game_reconciliation import reconcile_games
from .injuries import availability_review_queue, injuries_status, refresh_injuries
from .odds_api import estimate_refresh, refresh_today
from .queries import dashboard_grouped, latest_sync, model_readiness_coverage, odds_quota_state, projection_audit
from .repair_summary import readiness_impact, readiness_snapshot
from .team_repair import repair_current_board_teams
from .watchlist import list_watchlist_items, watch_ready_edges
from .model_quality import model_quality_status
from .readiness_repair import readiness_repair_plan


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


async def refresh_current_board(options: dict[str, Any] | None = None) -> dict[str, Any]:
    settings = get_settings()
    options = options or {"market_mode": "core"}
    steps: dict[str, Any] = {}
    warnings: list[str] = []
    ok = True

    try:
        steps["odds"] = await refresh_today(options)
    except Exception as exc:
        ok = False
        steps["odds"] = {"status": "failed", "error": str(exc), "configured": settings.has_odds_key}
        warnings.append(f"Odds refresh failed: {exc}")

    if options.get("dry_run"):
        coverage = model_readiness_coverage()
        audit = projection_audit()
        return {
            "ok": ok,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "dry_run": True,
            "steps": steps,
            "warnings": warnings,
            "coverage": coverage,
            "audit": audit,
            "next_repair_action": "Dry run only; no data refresh or repair steps were executed.",
        }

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


def daily_prep_status() -> dict[str, Any]:
    coverage = model_readiness_coverage()
    audit = projection_audit()
    grouped = dashboard_grouped(include_secondary=False)
    repair_plan = readiness_repair_plan()
    matching_queue = identity_review_queue()
    availability_queue = availability_review_queue()
    injury_status = injuries_status()
    watchlist = list_watchlist_items()
    quality = model_quality_status()
    latest_odds = latest_sync("the_odds_api", "success") or latest_sync("the_odds_api")
    quota = odds_quota_state()
    odds_estimates = {
        "core": estimate_refresh({"market_mode": "core"}),
        "core_props_only": estimate_refresh({"market_mode": "core_props_only"}),
        "major": estimate_refresh({"market_mode": "major"}),
        "all": estimate_refresh({"market_mode": "all"}),
        "watchlist_only": estimate_refresh({"market_mode": "watchlist_only"}),
        "secondary_only": estimate_refresh({"market_mode": "secondary_only"}),
        "game_context_only": estimate_refresh({"market_mode": "game_context_only"}),
    }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "odds": {
            "last_sync": latest_odds,
            "latest_sync_run_id": (latest_odds or {}).get("id"),
            "latest_prop_count": (coverage.get("sync") or {}).get("latest_props", 0),
            "default_market_mode": get_settings().odds_refresh_default_mode,
            "include_h2h_default": get_settings().odds_include_h2h_default,
            "last_market_mode": (latest_odds or {}).get("market_mode"),
            "last_estimated_credits": (latest_odds or {}).get("estimated_credits"),
            "quota": quota,
            "estimates": odds_estimates,
        },
        "sync": coverage.get("sync") or {},
        "identity": {
            **(coverage.get("identity") or {}),
            "review_count": (matching_queue.get("summary") or {}).get("needs_review", 0),
            "safe_verify_count": (matching_queue.get("summary") or {}).get("safe_to_verify", 0),
        },
        "availability": {
            **(coverage.get("availability") or {}),
            "review_count": (availability_queue.get("summary") or {}).get("needs_review", 0),
            "unknown_review_count": (availability_queue.get("summary") or {}).get("unknown_or_missing", 0),
            "stale_review_count": (availability_queue.get("summary") or {}).get("stale", 0),
            "coverage": availability_queue.get("coverage"),
            "inference_decision_summary": _availability_decision_summary(availability_queue.get("decisions") or []),
        },
        "injuries": {
            "latestReport": injury_status.get("latestReport"),
            "playersCovered": injury_status.get("playersCovered"),
            "freshnessSummary": injury_status.get("freshnessSummary"),
            "statusSummary": injury_status.get("statusSummary"),
        },
        "game_context": coverage.get("gameEnvironment") or {},
        "team_repair": {
            "missing_team_markets": ((coverage.get("blockers") or {}).get("counts") or {}).get("missing_team", 0),
            "next_action": ((coverage.get("blockers") or {}).get("next_action")),
        },
        "readiness": {
            **(coverage.get("readiness") or {}),
            "ready_edge_count": len(grouped.get("ready_edges") or grouped.get("top_edges") or []),
            "edges_needing_review_count": len(grouped.get("edges_needing_review") or []),
        },
        "watchlist": watchlist.get("summary") or {},
        "model_quality": quality,
        "repair_plan": repair_plan,
        "blockers": coverage.get("blockers") or {},
        "audit": audit,
        "recommended_next_action": (repair_plan.get("recommended_next_action") or {}).get("label") or _next_repair_action(coverage),
    }


async def run_daily_prep(
    *,
    refresh_board: bool = False,
    refresh_injury_report: bool = False,
    verify_safe_identities: bool = False,
    repair_teams: bool = False,
    infer_availability: bool = False,
    watch_ready: bool = False,
    odds_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    before = readiness_snapshot()
    steps: dict[str, Any] = {}
    warnings: list[str] = []
    ok = True

    if refresh_board:
        board_result = await refresh_current_board(odds_options)
        steps["refresh_board"] = board_result
        warnings.extend(board_result.get("warnings") or [])
        if not board_result.get("ok", True):
            ok = False

    if refresh_injury_report:
        try:
            steps["refresh_injuries"] = await refresh_injuries()
            warnings.extend(steps["refresh_injuries"].get("warnings") or [])
        except Exception as exc:
            steps["refresh_injuries"] = {"status": "warning", "error": str(exc)}
            warnings.append(f"Injury refresh failed: {exc}")

    if verify_safe_identities:
        try:
            steps["verify_safe_identities"] = verify_safe_identity_reviews(verified_by="daily_prep")
            warnings.extend(steps["verify_safe_identities"].get("warnings") or [])
        except Exception as exc:
            steps["verify_safe_identities"] = {"status": "warning", "error": str(exc)}
            warnings.append(f"Safe identity verification failed: {exc}")

    if repair_teams:
        try:
            steps["repair_teams"] = repair_current_board_teams()
            warnings.extend(steps["repair_teams"].get("warnings") or [])
        except Exception as exc:
            steps["repair_teams"] = {"status": "warning", "error": str(exc)}
            warnings.append(f"Current-board team repair failed: {exc}")

    if infer_availability:
        try:
            steps["infer_availability"] = infer_current_board_availability()
            warnings.extend(steps["infer_availability"].get("warnings") or [])
        except Exception as exc:
            steps["infer_availability"] = {"status": "warning", "error": str(exc)}
            warnings.append(f"Availability inference failed: {exc}")

    if watch_ready:
        try:
            steps["watch_ready_edges"] = watch_ready_edges(all_ready=True)
            warnings.extend(steps["watch_ready_edges"].get("warnings") or [])
        except Exception as exc:
            steps["watch_ready_edges"] = {"status": "warning", "error": str(exc)}
            warnings.append(f"Watch ready edges failed: {exc}")

    return {
        "ok": ok,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "steps": steps,
        "warnings": warnings,
        "readiness_impact": readiness_impact(before),
        "repair_plan": readiness_repair_plan(),
        "daily_prep": daily_prep_status(),
    }


def _availability_decision_summary(decisions: list[dict[str, Any]]) -> dict[str, int]:
    summary: dict[str, int] = {}
    for decision in decisions:
        key = str(decision.get("skip_reason") or decision.get("inference_result") or "unknown")
        summary[key] = summary.get(key, 0) + 1
    return summary
