from __future__ import annotations

from typing import Any

from ..db import connect
from .closing_lines import compute_closing_lines
from .grading import grade_final_games
from .grading_audit import grading_coverage
from .model_quality import clv_readiness, model_quality_status, performance, probability_coverage
from .ops import refresh_current_board
from .reconciliation_audit import auto_link_high_confidence, reconciliation_audit


def _counts() -> dict[str, Any]:
    status = model_quality_status()
    with connect() as conn:
        closing_rows = conn.execute("SELECT COUNT(*) FROM closing_line_snapshots").fetchone()[0]
        graded_rows = conn.execute("SELECT COUNT(*) FROM graded_results").fetchone()[0]
    return {
        "linked_games": status["reconciliation"].get("linked_games", 0),
        "unlinked_odds_games": status["reconciliation"].get("unlinked_odds_games", 0),
        "grade_eligible_unlinked_odds_games": status["reconciliation"].get("grade_eligible_unlinked_odds_games", 0),
        "closing_snapshots": closing_rows,
        "closing_available": status["closing_lines"].get("available") or 0,
        "graded_results": graded_rows,
        "clv_available": status["performance"].get("clv_available_count") or 0,
        "probability_coverage_rate": status["probability_coverage"].get("coverage_rate") or 0,
        "graded_with_closing": status["clv_readiness"].get("graded_with_closing") or 0,
    }


async def activate_model_quality(
    *,
    auto_reconcile: bool = True,
    compute_closing: bool = True,
    grade_finals: bool = True,
    refresh_board: bool = False,
    odds_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    before = _counts()
    steps: list[dict[str, Any]] = []
    warnings: list[str] = []

    if refresh_board:
        try:
            board_result = await refresh_current_board(odds_options)
            steps.append({"name": "refresh_board", "status": "success", "summary": board_result})
        except Exception as exc:  # pragma: no cover - defensive path
            steps.append({"name": "refresh_board", "status": "failed", "summary": {"error": str(exc)}})
            warnings.append(f"Board refresh failed: {exc}")

    try:
        audit_before = reconciliation_audit()
        reconcile_summary: dict[str, Any] = {"audit": audit_before["summary"]}
        if auto_reconcile:
            reconcile_summary["auto_link"] = auto_link_high_confidence()
            reconcile_summary["audit_after"] = reconciliation_audit()["summary"]
        steps.append({"name": "reconciliation", "status": "success", "summary": reconcile_summary})
    except Exception as exc:
        steps.append({"name": "reconciliation", "status": "failed", "summary": {"error": str(exc)}})
        warnings.append(f"Reconciliation failed: {exc}")

    if compute_closing:
        try:
            closing_result = compute_closing_lines()
            steps.append({"name": "closing_lines", "status": "success", "summary": closing_result})
        except Exception as exc:
            steps.append({"name": "closing_lines", "status": "failed", "summary": {"error": str(exc)}})
            warnings.append(f"Closing-line computation failed: {exc}")

    if grade_finals:
        try:
            grading_result = grade_final_games()
            steps.append({"name": "grading", "status": "success", "summary": grading_result})
        except Exception as exc:
            steps.append({"name": "grading", "status": "failed", "summary": {"error": str(exc)}})
            warnings.append(f"Grading failed: {exc}")

    after = _counts()
    coverage = grading_coverage()
    probability = probability_coverage()
    clv = clv_readiness()
    perf = performance()
    next_actions: list[str] = []
    if after["grade_eligible_unlinked_odds_games"]:
        next_actions.append("Review reconciliation candidates and manually link prop-bearing games.")
    if after["closing_available"] == 0:
        next_actions.append("Compute closing proxies after storing snapshots before game start.")
    if probability["summary"]["missing_probability"]:
        next_actions.append("Inspect missing probability rows before trusting calibration buckets.")
    next_actions.extend(clv["next_actions"])

    return {
        "ok": not any(step["status"] == "failed" for step in steps if step["name"] in {"refresh_board"}),
        "steps": steps,
        "before": before,
        "after": after,
        "warnings": warnings,
        "next_actions": list(dict.fromkeys(next_actions)),
        "coverage": coverage["summary"],
        "probability_coverage": probability["summary"],
        "clv_readiness": clv["summary"],
        "performance": perf["summary"],
    }
