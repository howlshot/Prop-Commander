from __future__ import annotations

from datetime import datetime, timezone
from time import perf_counter
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .closing_lines import compute_closing_lines
from .conviction_evaluation import conviction_evaluation_run
from .evaluation_integrity import (
    capture_readiness_status,
    capture_self_check,
    evaluation_integrity_status,
    refresh_evaluation_provenance_for_sync,
    t60_capture_plan,
)
from .grading import grade_final_games
from .hermes_agent import hermes_status
from .injuries import injuries_status
from .model_quality import model_quality_status
from .model_quality_activation import activate_model_quality
from .market_baseline import market_baseline_status, prospective_reliability
from .odds_api import estimate_refresh, refresh_game
from .ops import refresh_current_board
from .pre_game_context import context_status, pre_game_context_refresh
from .queries import dashboard_grouped
from .scheduler import scheduler_status
from .watchlist import list_watchlist_items, refresh_watchlist_items


OPERATOR_STEPS = {
    "estimate_refresh",
    "capture_t60_core",
    "refresh_major_board",
    "refresh_context",
    "hermes_review",
    "dry_run_conviction_eval",
    "watch_clean_eval_candidates",
    "watch_selected_candidates",
    "refresh_watchlist",
    "compute_closing",
    "grade_finals",
    "activate_model_quality",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _num(value: Any, default: int = 0) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return default


def _latest_operator_runs(limit: int = 12) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM operator_step_runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    runs = rows_to_dicts(rows)
    for run in runs:
        run["dry_run"] = bool(run.get("dry_run"))
    return runs


def _record_operator_run(
    *,
    step: str,
    status: str,
    dry_run: bool,
    started_at: str,
    duration_ms: int,
    summary: dict[str, Any],
    warnings: list[str],
    error: str | None = None,
) -> dict[str, Any]:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO operator_step_runs(
              step, status, dry_run, started_at, finished_at, duration_ms,
              summary_json, warnings_json, error_message
            )
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, ?, ?)
            """,
            (
                step,
                status,
                1 if dry_run else 0,
                started_at,
                duration_ms,
                json_dumps(summary),
                json_dumps(warnings),
                error,
            ),
        )
        row = conn.execute("SELECT * FROM operator_step_runs WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    run = dict(row) if row else {}
    run["dry_run"] = bool(run.get("dry_run"))
    return run


def _board_summary(board: dict[str, Any]) -> dict[str, Any]:
    summary = board.get("summary") or {}
    ready_edges = board.get("ready_edges") or board.get("top_edges") or []
    context_warning_edges = [
        market
        for market in ready_edges
        if ((market.get("context_review") or {}).get("context_review_status") or "missing") != "clean"
    ]
    clean_edges = [market for market in ready_edges if market not in context_warning_edges]
    return {
        "games": _num(summary.get("games") or len(board.get("games") or [])),
        "markets": _num(summary.get("markets") or len(board.get("markets") or [])),
        "offers": _num(summary.get("offers")),
        "ready_edges": len(ready_edges),
        "clean_ready_edges": len(clean_edges),
        "context_warning_ready_edges": len(context_warning_edges),
        "edges_needing_review": len(board.get("edges_needing_review") or []),
        "top_passes": len(board.get("top_passes") or []),
        "latest_odds_sync_run_id": board.get("latest_odds_sync_run_id"),
        "blockers": board.get("blockers"),
        "alerts": board.get("alerts") or [],
    }


def _conviction_summary(result: dict[str, Any]) -> dict[str, Any]:
    coverage = result.get("coverage_summary") or {}
    return {
        "matching_candidates": _num(coverage.get("matching_candidates")),
        "selected_candidates": _num(coverage.get("selected_candidates")),
        "clean_candidate_count": _num(coverage.get("clean_candidates")),
        "context_review_candidate_count": _num(coverage.get("context_review_candidates")),
        "policy_default_availability_candidates": _num(coverage.get("policy_default_availability_candidates")),
        "next_actions": result.get("next_actions") or [],
    }


def _next_action(
    board: dict[str, Any],
    watchlist: dict[str, Any],
    conviction: dict[str, Any],
    context: dict[str, Any],
    evaluation_capture: dict[str, Any] | None = None,
    quota: dict[str, Any] | None = None,
) -> str:
    board_summary = _board_summary(board)
    if not board_summary["markets"]:
        return "estimate_refresh"
    staleness = board.get("board_staleness") or {}
    quota_state = (quota or {}).get("quota") or {}
    # A board whose games have all tipped cannot be acted on. Refreshing context or
    # capturing T-60 for a finished slate is wasted work, so say what is actually
    # blocking instead of recommending a no-op.
    if staleness.get("status") == "slate_complete":
        if quota_state.get("exhausted"):
            return "restore_odds_quota"
        return "refresh_board_slate_complete"
    if (evaluation_capture or {}).get("eligible_game_ids"):
        if quota_state.get("exhausted"):
            return "restore_odds_quota"
        return "capture_t60_core"
    latest_context = context.get("latestRun") or {}
    if not latest_context:
        return "refresh_context"
    if board_summary["context_warning_ready_edges"] and not board_summary["clean_ready_edges"]:
        return "refresh_context"
    if board_summary["clean_ready_edges"] and not _num((watchlist.get("summary") or {}).get("active")):
        return "dry_run_conviction_eval"
    if _num((conviction.get("coverage_summary") or {}).get("selected_candidates")):
        return "watch_clean_eval_candidates"
    if _num((watchlist.get("summary") or {}).get("active")):
        return "refresh_watchlist"
    if board_summary["context_warning_ready_edges"]:
        return "review_context_warnings"
    return "review_board"


async def operator_slate() -> dict[str, Any]:
    board = dashboard_grouped(include_secondary=False)
    watchlist = list_watchlist_items()
    context = context_status()
    hermes = await hermes_status()
    conviction = conviction_evaluation_run(dry_run=True, watch_ready_edges=False, max_watch_count=5)
    model_quality = model_quality_status()
    scheduler = scheduler_status()
    quota = estimate_refresh({"market_mode": "core", "include_h2h": False})
    availability = injuries_status()
    evaluation_capture = t60_capture_plan()
    evaluation_integrity = evaluation_integrity_status()
    prospective = prospective_reliability()
    baseline = market_baseline_status()
    return {
        "generated_at": _now(),
        "board": _board_summary(board),
        "context": {
            "latest_run": context.get("latestRun"),
            "hermes": context.get("hermes"),
            "freshness_policy": context.get("freshnessPolicy"),
        },
        "hermes": hermes,
        "conviction_evaluation": {
            **_conviction_summary(conviction),
            "candidates": conviction.get("candidates") or [],
            "clean_candidates": conviction.get("clean_candidates") or [],
            "context_review_candidates": conviction.get("context_review_candidates") or [],
        },
        "watchlist": watchlist.get("summary") or {},
        "model_quality": model_quality,
        "quota": quota,
        "evaluation_capture": evaluation_capture,
        "evaluation_quality": {
            "prospective": prospective.get("summary") or {},
            "capture_quality": prospective.get("capture_quality") or {},
            "market_baseline": baseline.get("summary") or {},
            "integrity": {
                "source_categories": evaluation_integrity.get("source_categories") or [],
                "immutable_decision_coverage": evaluation_integrity.get("immutable_decision_coverage") or {},
                "calibration_eligible": evaluation_integrity.get("calibration_eligible"),
            },
            "activation_blockers": prospective.get("activation_blockers") or [],
        },
        "scheduler": {
            "enabled": scheduler.get("enabled"),
            "freshness": scheduler.get("freshness") or {},
            "warnings": scheduler.get("warnings") or [],
        },
        "board_staleness": board.get("board_staleness") or {},
        "availability_health": {
            key: availability.get(key)
            for key in ("source", "health", "healthy", "freshStatusCount", "playersCovered", "entriesParsed", "warnings")
        },
        "capture_readiness": capture_readiness_status(),
        "recent_runs": _latest_operator_runs(),
        "recommended_next_action": _next_action(board, watchlist, conviction, context, evaluation_capture, quota),
        "warnings": list(
            dict.fromkeys(
                [
                    *(quota.get("warnings") or []),
                    *((quota.get("quota") or {}).get("warnings") or []),
                    *(
                        [(board.get("board_staleness") or {}).get("message")]
                        if (board.get("board_staleness") or {}).get("level") in {"warning", "danger"}
                        else []
                    ),
                    *(availability.get("warnings") or []),
                    *(scheduler.get("warnings") or []),
                ]
            )
        ),
    }


async def _run_step(payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    step = str(payload.get("step") or "")
    dry_run = bool(payload.get("dry_run", True))
    max_watch_count = _num(payload.get("max_watch_count"), 5)
    max_candidates_per_game = _num(payload.get("max_candidates_per_game"), 3)
    selected_group_ids = [str(group_id) for group_id in (payload.get("selected_group_ids") or []) if group_id]
    selected_game_ids = [int(game_id) for game_id in (payload.get("selected_game_ids") or [])]
    include_game_context = bool(payload.get("include_game_context", True))

    if step == "estimate_refresh":
        return estimate_refresh({"market_mode": "core", "include_h2h": False}), []

    if step == "capture_t60_core":
        plan = t60_capture_plan(selected_game_ids=selected_game_ids, include_game_context=include_game_context)
        if dry_run:
            return {"status": "planned", **plan}, list(plan.get("warnings") or [])
        if not payload.get("confirm_spend_quota"):
            return {
                "status": "skipped",
                "reason": "confirm_spend_quota=true is required for T-60 core capture.",
                "planned": plan,
            }, ["T-60 capture was skipped because quota-spend confirmation was missing."]
        eligible = list(plan.get("eligible_game_ids") or [])
        if not eligible:
            return {"status": "skipped", "reason": "no_games_in_t60_window", "planned": plan}, [
                "No selected current-board games are inside the T-60 qualification window."
            ]
        results = []
        for game_id in eligible:
            result = await refresh_game(
                int(game_id),
                {
                    "market_mode": "core" if include_game_context else "core_props_only",
                    "include_h2h": False,
                    "dry_run": False,
                    "confirm_spend_quota": True,
                },
            )
            if result.get("sync_run_id"):
                result["evaluation_provenance"] = refresh_evaluation_provenance_for_sync(
                    int(result["sync_run_id"]),
                    game_id=int(game_id),
                    capture_source="operator_t60_core_context" if include_game_context else "operator_t60_core_props_only",
                )
            results.append(result)
        # Verify the capture actually produced learning evidence rather than
        # reporting success purely because the HTTP calls returned.
        self_checks = [
            capture_self_check(int(result["sync_run_id"]))
            for result in results
            if result.get("sync_run_id")
        ]
        check_warnings = [warning for check in self_checks for warning in (check.get("warnings") or [])]
        failed_checks = [check for check in self_checks if check.get("status") != "pass"]
        return {
            "status": "success" if not failed_checks else "warning",
            "captured_game_ids": eligible,
            "estimated_credits": plan.get("estimated_credits"),
            "actual_credits": sum(int(result.get("actual_credits") or 0) for result in results),
            "results": results,
            "self_checks": self_checks,
            "learning_eligible_captured": sum(
                int((check.get("counts") or {}).get("learning_eligible") or 0) for check in self_checks
            ),
            "after": t60_capture_plan(selected_game_ids=eligible, include_game_context=include_game_context),
        }, list(dict.fromkeys(check_warnings))

    if step == "refresh_major_board":
        if dry_run:
            return await refresh_current_board({"market_mode": "major", "include_h2h": False, "dry_run": True}), []
        if not payload.get("confirm_spend_quota"):
            return {
                "status": "skipped",
                "reason": "confirm_spend_quota=true is required to refresh the trusted board.",
                "estimate": estimate_refresh({"market_mode": "core", "include_h2h": False}),
            }, ["Core board refresh was skipped because quota-spend confirmation was missing."]
        return await refresh_current_board(
            {
                "market_mode": "core",
                "include_h2h": False,
                "dry_run": False,
                "confirm_spend_quota": True,
            }
        ), []

    if step == "refresh_context":
        return await pre_game_context_refresh(include_ai=False, include_hermes=False, dry_run=dry_run), []

    if step == "hermes_review":
        return await pre_game_context_refresh(include_ai=False, include_hermes=True, dry_run=dry_run), []

    if step == "dry_run_conviction_eval":
        return conviction_evaluation_run(
            dry_run=True,
            watch_ready_edges=False,
            max_watch_count=max_watch_count,
            max_candidates_per_game=max_candidates_per_game,
        ), []

    if step == "watch_clean_eval_candidates":
        return conviction_evaluation_run(
            dry_run=dry_run,
            watch_ready_edges=not dry_run,
            max_watch_count=max_watch_count,
            max_candidates_per_game=max_candidates_per_game,
        ), []

    if step == "watch_selected_candidates":
        if not selected_group_ids:
            return {"status": "skipped", "reason": "selected_group_ids is required for selected candidate watching."}, [
                "No selected group IDs were provided."
            ]
        return conviction_evaluation_run(
            dry_run=dry_run,
            watch_ready_edges=not dry_run,
            selected_group_ids=selected_group_ids,
            max_watch_count=max_watch_count,
            max_candidates_per_game=max_candidates_per_game,
        ), []

    if step == "refresh_watchlist":
        if dry_run:
            summary = list_watchlist_items().get("summary") or {}
            return {"status": "planned", "would_refresh_active_items": _num(summary.get("active"))}, []
        return refresh_watchlist_items(), []

    if step == "compute_closing":
        return compute_closing_lines({"dry_run": dry_run}), []

    if step == "grade_finals":
        if dry_run:
            return {"status": "planned", "message": "Final-game grading would run in live mode."}, []
        return grade_final_games(), []

    if step == "activate_model_quality":
        if dry_run:
            return {"status": "planned", "message": "Model Quality activation would run closing, grading, and analytics in live mode."}, []
        return await activate_model_quality(refresh_board=False), []

    raise ValueError(f"Unknown operator step: {step}")


async def run_operator_step(payload: dict[str, Any]) -> dict[str, Any]:
    step = str(payload.get("step") or "")
    if step not in OPERATOR_STEPS:
        raise ValueError(f"Unknown operator step: {step}")

    dry_run = bool(payload.get("dry_run", True))
    started_at = _now()
    start = perf_counter()
    before = await operator_slate()
    warnings: list[str] = []
    try:
        summary, step_warnings = await _run_step(payload)
        warnings.extend(step_warnings)
        if isinstance(summary, dict):
            warnings.extend(str(warning) for warning in (summary.get("warnings") or []))
        status = "warning" if warnings else "success"
        if isinstance(summary, dict) and summary.get("status") == "skipped":
            status = "skipped"
        after = await operator_slate()
        duration_ms = int((perf_counter() - start) * 1000)
        run = _record_operator_run(
            step=step,
            status=status,
            dry_run=dry_run,
            started_at=started_at,
            duration_ms=duration_ms,
            summary=summary if isinstance(summary, dict) else {"result": summary},
            warnings=list(dict.fromkeys(warnings)),
        )
        return {
            "step": step,
            "status": status,
            "dry_run": dry_run,
            "summary": summary,
            "warnings": list(dict.fromkeys(warnings)),
            "before": before,
            "after": after,
            "next_action": after.get("recommended_next_action"),
            "run": run,
        }
    except Exception as exc:
        duration_ms = int((perf_counter() - start) * 1000)
        run = _record_operator_run(
            step=step,
            status="failed",
            dry_run=dry_run,
            started_at=started_at,
            duration_ms=duration_ms,
            summary={},
            warnings=list(dict.fromkeys(warnings)),
            error=str(exc),
        )
        raise RuntimeError(str(exc), {"run": run, "before": before}) from exc
