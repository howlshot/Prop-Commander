from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .availability_inference import infer_current_board_availability
from .entity_matching import identity_review_queue, verify_safe_identity_reviews
from .injuries import availability_review_queue
from .model_quality import model_quality_status
from .notifications import create_notification
from .queries import dashboard_grouped, model_readiness_coverage
from .repair_summary import readiness_impact, readiness_snapshot
from .team_repair import repair_current_board_teams
from .watchlist import watch_ready_edges


BLOCKER_LABELS = {
    "low_confidence_identity": "Low-confidence identity",
    "unmatched_identity": "Unmatched identity",
    "ambiguous_identity": "Ambiguous identity",
    "missing_team": "Missing team",
    "unknown_availability": "Unknown availability",
    "stale_availability": "Stale availability",
    "unavailable_player": "Unavailable player",
    "missing_logs": "Missing player logs",
    "low_sample_size": "Low sample size",
    "missing_game_context": "Missing spread/total",
    "no_strong_model_edge": "No strong model edge",
}

REPAIR_ACTIONS = {
    "low_confidence_identity": "verify_safe_identities",
    "unmatched_identity": "verify_safe_identities",
    "ambiguous_identity": None,
    "missing_team": "repair_current_board_teams",
    "unknown_availability": "manual_availability_review",
    "stale_availability": "manual_availability_review",
    "unavailable_player": None,
    "missing_logs": None,
    "low_sample_size": None,
    "missing_game_context": "refresh_game_context",
    "no_strong_model_edge": None,
}

NEXT_ACTIONS = {
    "low_confidence_identity": "Verify safe identity matches.",
    "unmatched_identity": "Verify safe identity matches or add manual overrides.",
    "ambiguous_identity": "Manually review ambiguous identity matches.",
    "missing_team": "Repair current-board team assignments.",
    "unknown_availability": "Infer availability from a fresh report or review statuses manually.",
    "stale_availability": "Refresh injury data or update manual game-day statuses.",
    "unavailable_player": "Unavailable players cannot become ready edges.",
    "missing_logs": "Refresh ESPN stats and reconcile finished games.",
    "low_sample_size": "Treat low-sample props as limited until more logs exist.",
    "missing_game_context": "Refresh game context for spreads and totals.",
    "no_strong_model_edge": "Wait for a stronger model edge or better line.",
}

ACTION_ORDER = [
    "verify_safe_identities",
    "repair_current_board_teams",
    "infer_availability",
    "recompute_readiness",
    "refresh_model_quality_status",
    "watch_ready_edges",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _reason_from_readiness(reason: str) -> str:
    if reason == "unavailable_players":
        return "unavailable_player"
    if reason == "low_confidence_identity":
        return "low_confidence_identity"
    return reason


def _next_action(action: str, label: str, count: int) -> dict[str, Any]:
    descriptions = {
        "verify_safe_identities": f"{count} players can be safely verified.",
        "repair_current_board_teams": f"{count} players can be checked for safe team assignment.",
        "infer_availability": "Run conservative official-report availability inference.",
        "manual_availability_review": "Review availability by matchup and team.",
        "refresh_game_context": "Run a game-context Odds refresh when you intentionally want to spend quota.",
        "watch_ready_edges": "Ready edges can be saved to the watchlist.",
        "none": "No safe automated repair is available for the top blocker.",
    }
    return {
        "action": action,
        "label": label,
        "description": descriptions.get(action, label),
    }


def _market_reason_counts(markets: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    counts = {
        key: {"markets": 0, "players": set(), "players_override": None}
        for key in BLOCKER_LABELS
    }
    for market in markets:
        player_id = market.get("player_id")
        match = market.get("match") or {}
        readiness = market.get("readiness") or {}
        reasons = {_reason_from_readiness(str(reason)) for reason in readiness.get("reasons") or []}
        if match.get("match_method") == "ambiguous":
            reasons.add("ambiguous_identity")
            reasons.discard("low_confidence_identity")
        elif not match.get("matched"):
            reasons.add("unmatched_identity")
            reasons.discard("low_confidence_identity")
        for reason in reasons:
            if reason not in counts:
                continue
            counts[reason]["markets"] += 1
            if player_id is not None:
                counts[reason]["players"].add(int(player_id))
    return counts


def _blocker_rows(board: dict[str, Any], matching: dict[str, Any], availability: dict[str, Any]) -> list[dict[str, Any]]:
    counts = _market_reason_counts(board.get("markets") or [])
    for row in ((board.get("blockers") or {}).get("reasons") or []):
        reason = _reason_from_readiness(str(row.get("reason") or ""))
        if reason not in counts:
            continue
        counts[reason]["markets"] = max(int(counts[reason]["markets"]), int(row.get("markets") or 0))
        counts[reason]["players_override"] = max(int(counts[reason].get("players_override") or 0), int(row.get("players") or 0))
    safe_to_verify = int((matching.get("summary") or {}).get("safe_to_verify") or 0)
    availability_summary = availability.get("summary") or {}
    rows: list[dict[str, Any]] = []
    for reason, label in BLOCKER_LABELS.items():
        market_count = int(counts[reason]["markets"])
        player_count = int(counts[reason].get("players_override") or len(counts[reason]["players"]))
        if reason == "unknown_availability":
            player_count = max(player_count, int(availability_summary.get("unknown_or_missing") or 0))
        elif reason == "stale_availability":
            player_count = max(player_count, int(availability_summary.get("stale") or 0))
        if market_count <= 0 and player_count <= 0:
            continue
        repair_action = REPAIR_ACTIONS.get(reason)
        safe = False
        if repair_action == "verify_safe_identities":
            safe = safe_to_verify > 0
        elif repair_action == "repair_current_board_teams":
            safe = True
        rows.append(
            {
                "reason": reason,
                "label": label,
                "players": player_count,
                "markets": market_count,
                "safe_to_repair": safe,
                "repair_action": repair_action,
                "next_action": NEXT_ACTIONS[reason],
            }
        )
    rows.sort(key=lambda row: (0 if row.get("safe_to_repair") else 1, -int(row["markets"]), row["label"]))
    return rows


def _recommended_action(plan: dict[str, Any]) -> dict[str, Any]:
    coverage = plan.get("coverage") or {}
    sync = coverage.get("sync") or {}
    matching = plan.get("matching") or {}
    availability = plan.get("availability") or {}
    safe_to_verify = int(matching.get("safe_to_verify") or 0)
    if sync.get("legacy_fallback_active"):
        return _next_action("refresh_current_board", "Refresh current board", int(sync.get("latest_props") or 0))
    if safe_to_verify > 0:
        return _next_action("verify_safe_identities", "Verify safe identity matches", safe_to_verify)
    for row in plan.get("blockers") or []:
        if row["reason"] == "missing_team" and int(row["markets"] or 0) > 0:
            return _next_action("repair_current_board_teams", "Repair current-board teams", int(row["players"] or 0))
    decision_summary = availability.get("inference_decision_summary") or {}
    if int(decision_summary.get("inferred_available") or 0) > 0:
        return _next_action("infer_availability", "Infer safe availability", int(decision_summary.get("inferred_available") or 0))
    for row in plan.get("blockers") or []:
        if row["reason"] in {"unknown_availability", "stale_availability"}:
            return _next_action("manual_availability_review", "Review availability by matchup", int(row["players"] or 0))
    for row in plan.get("blockers") or []:
        if row["reason"] == "missing_game_context":
            return _next_action("refresh_game_context", "Refresh game context", int(row["markets"] or 0))
    if int(plan.get("ready_edges_count") or 0) > 0:
        return _next_action("watch_ready_edges", "Watch ready edges", int(plan.get("ready_edges_count") or 0))
    return _next_action("none", "No safe repair available", 0)


def readiness_repair_plan() -> dict[str, Any]:
    board = dashboard_grouped(include_secondary=False)
    coverage = model_readiness_coverage()
    matching = identity_review_queue()
    availability = availability_review_queue()
    summary = board.get("summary") or {}
    blockers = _blocker_rows(board, matching, availability)
    plan: dict[str, Any] = {
        "generated_at": _now(),
        "board": {
            "games": summary.get("games", 0),
            "grouped_markets": summary.get("markets", 0),
            "offers": summary.get("offers", 0),
            "ready_markets": summary.get("ready_markets", 0),
            "ready_edges": len(board.get("ready_edges") or []),
            "edges_needing_review": len(board.get("edges_needing_review") or []),
        },
        "blockers": blockers,
        "coverage": coverage,
        "matching": matching.get("summary") or {},
        "availability": {
            "summary": availability.get("summary") or {},
            "coverage": availability.get("coverage"),
            "inference_decision_summary": _availability_decision_summary(availability.get("decisions") or []),
        },
        "ready_edges_count": len(board.get("ready_edges") or []),
        "edges_needing_review_count": len(board.get("edges_needing_review") or []),
        "can_watch_ready_edges": bool(board.get("ready_edges")),
        "warnings": [],
    }
    plan["recommended_next_action"] = _recommended_action(plan)
    return plan


def _availability_decision_summary(decisions: list[dict[str, Any]]) -> dict[str, int]:
    summary: dict[str, int] = {}
    for decision in decisions:
        key = str(decision.get("inference_result") or decision.get("skip_reason") or "unknown")
        summary[key] = summary.get(key, 0) + 1
    return summary


def _dry_run_step(action: str, plan: dict[str, Any]) -> dict[str, Any]:
    matching = plan.get("matching") or {}
    availability = plan.get("availability") or {}
    if action == "verify_safe_identities":
        count = int(matching.get("safe_to_verify") or 0)
        status = "planned" if count else "skipped"
        return {"action": action, "status": status, "summary": {"would_verify_players": count}, "reason": None if count else "no_safe_identity_rows"}
    if action == "repair_current_board_teams":
        missing = next((row for row in plan.get("blockers") or [] if row["reason"] == "missing_team"), {})
        count = int(missing.get("players") or 0)
        return {"action": action, "status": "planned" if count else "skipped", "summary": {"would_check_players": count}, "reason": None if count else "no_missing_team_blockers"}
    if action == "infer_availability":
        decisions = availability.get("inference_decision_summary") or {}
        count = int(decisions.get("inferred_available") or 0)
        return {"action": action, "status": "planned" if count else "skipped", "summary": {"would_infer_available": count}, "reason": None if count else "no_safe_availability_inferences"}
    if action == "watch_ready_edges":
        count = int(plan.get("ready_edges_count") or 0)
        return {"action": action, "status": "planned" if count else "skipped", "summary": {"would_watch_ready_edges": count}, "reason": None if count else "no_ready_edges"}
    return {"action": action, "status": "planned", "summary": {}, "reason": None}


def _notify_repair(result: dict[str, Any]) -> None:
    if result.get("dry_run"):
        return
    before = result.get("before") or {}
    after = result.get("after") or {}
    before_ready = int(before.get("ready_edges") or 0)
    after_ready = int(after.get("ready_edges") or 0)
    level = "success" if after_ready > before_ready else "warning"
    title = "Ready edges appeared" if after_ready > before_ready else "Readiness repair completed"
    if after_ready == 0:
        title = "No ready edges after repair"
    create_notification(
        level=level,
        category="readiness",
        title=title,
        message=str(result.get("next_action", {}).get("description") or "Review remaining readiness blockers."),
        source="readiness_repair",
        action_label="Open Settings",
        action_href="/settings",
        dedupe_key=f"readiness:repair:{title}:{after_ready}:{result.get('next_action', {}).get('action')}",
        dedupe_minutes=60,
    )
    watched = ((result.get("steps_by_action") or {}).get("watch_ready_edges") or {}).get("summary") or {}
    if int(watched.get("created_count") or 0) > 0:
        create_notification(
            level="success",
            category="readiness",
            title="Ready edges watched",
            message=f"Added {watched.get('created_count')} ready edges to the watchlist.",
            source="readiness_repair",
            action_label="Open Watchlist",
            action_href="/watchlist",
            dedupe_key=f"readiness:watched:{watched.get('created_count')}",
            dedupe_minutes=30,
        )


def run_readiness_repair(
    *,
    dry_run: bool = True,
    actions: list[str] | None = None,
    watch_ready: bool = False,
) -> dict[str, Any]:
    requested = actions or ["verify_safe_identities", "repair_current_board_teams", "infer_availability", "recompute_readiness"]
    if watch_ready and "watch_ready_edges" not in requested:
        requested.append("watch_ready_edges")
    ordered = [action for action in ACTION_ORDER if action in set(requested)]
    unknown = [action for action in requested if action not in ACTION_ORDER]
    before = readiness_snapshot()
    before_plan = readiness_repair_plan()
    steps: list[dict[str, Any]] = []
    warnings: list[str] = []

    if dry_run:
        steps = [_dry_run_step(action, before_plan) for action in ordered]
        skipped = [{"action": action, "reason": "unsupported_action"} for action in unknown]
        after_plan = before_plan
        result = {
            "ok": True,
            "dry_run": True,
            "generated_at": _now(),
            "before": before,
            "steps": steps,
            "steps_by_action": {step["action"]: step for step in steps},
            "skipped_actions": skipped,
            "after": before,
            "readiness_impact": {"before": before, "after": before, "newly_ready_markets": [], "remaining_blockers": before_plan.get("blockers") or []},
            "newly_ready_edges": [],
            "remaining_blockers": before_plan.get("blockers") or [],
            "repair_plan": after_plan,
            "next_action": before_plan.get("recommended_next_action"),
            "warnings": warnings,
        }
        return result

    for action in ordered:
        try:
            if action == "verify_safe_identities":
                summary = verify_safe_identity_reviews(verified_by="readiness_repair")
            elif action == "repair_current_board_teams":
                summary = repair_current_board_teams()
            elif action == "infer_availability":
                summary = infer_current_board_availability()
            elif action == "refresh_model_quality_status":
                summary = model_quality_status()
            elif action == "watch_ready_edges":
                summary = watch_ready_edges(all_ready=True)
            elif action == "recompute_readiness":
                summary = readiness_repair_plan()
            else:
                summary = {"status": "skipped", "reason": "unsupported_action"}
            step_warnings = summary.get("warnings") or []
            warnings.extend(step_warnings)
            steps.append({"action": action, "status": summary.get("status") or "success", "summary": summary, "warnings": step_warnings})
        except Exception as exc:
            warnings.append(f"{action} failed: {exc}")
            steps.append({"action": action, "status": "warning", "summary": {"error": str(exc)}, "warnings": [str(exc)]})

    for action in unknown:
        steps.append({"action": action, "status": "skipped", "summary": {}, "reason": "unsupported_action"})
    impact = readiness_impact(before)
    after_plan = readiness_repair_plan()
    result = {
        "ok": not any(step["status"] == "failed" for step in steps),
        "dry_run": False,
        "generated_at": _now(),
        "before": impact.get("before"),
        "steps": steps,
        "steps_by_action": {step["action"]: step for step in steps},
        "skipped_actions": [step for step in steps if step.get("status") == "skipped"],
        "after": impact.get("after"),
        "readiness_impact": impact,
        "newly_ready_edges": impact.get("newly_ready_markets") or [],
        "remaining_blockers": after_plan.get("blockers") or [],
        "repair_plan": after_plan,
        "next_action": after_plan.get("recommended_next_action"),
        "warnings": list(dict.fromkeys(warnings)),
    }
    _notify_repair(result)
    return result


def watch_ready_edges_from_readiness(group_ids: list[str] | None = None, all_ready: bool = False) -> dict[str, Any]:
    result = watch_ready_edges(group_ids=group_ids, all_ready=all_ready)
    if int(result.get("created_count") or 0) > 0:
        create_notification(
            level="success",
            category="readiness",
            title="Ready edges watched",
            message=f"Added {result.get('created_count')} ready edges to the watchlist.",
            source="readiness_repair",
            action_label="Open Watchlist",
            action_href="/watchlist",
            dedupe_key=f"readiness:watch-ready:{result.get('created_count')}:{result.get('duplicate_count')}",
            dedupe_minutes=30,
        )
    return result
