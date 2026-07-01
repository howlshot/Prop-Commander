from __future__ import annotations

from typing import Any

from .queries import dashboard_grouped
from .watchlist import create_watchlist_item, list_watchlist_items


DEFAULT_LABELS = ["lean", "play", "strong_play"]


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _candidate_from_market(market: dict[str, Any]) -> dict[str, Any]:
    best = market.get("best_offer") or {}
    conviction = best.get("conviction") or market.get("conviction") or {}
    market_vs_model = best.get("market_vs_model") or market.get("market_vs_model") or {}
    availability = market.get("availability") or {}
    readiness = market.get("readiness") or {}
    return {
        "group_id": market.get("group_id"),
        "prop_snapshot_id": best.get("prop_snapshot_id"),
        "player_id": market.get("player_id"),
        "player_name": market.get("player_name"),
        "matchup": (market.get("game") or {}).get("display_name"),
        "market_label": market.get("market_label"),
        "prop_type": market.get("prop_type"),
        "bookmaker": best.get("bookmaker"),
        "line_value": best.get("line_value"),
        "recommended_side": best.get("recommended_side"),
        "recommendation": best.get("recommendation"),
        "probability": best.get("probability"),
        "confidence": best.get("confidence"),
        "readiness": readiness,
        "availability": availability,
        "conviction": conviction,
        "market_vs_model": market_vs_model,
        "warnings": [
            "Availability is policy-default assumed available."
            for _ in [0]
            if availability.get("freshness_status") == "policy_default"
        ],
    }


def _sort_key(candidate: dict[str, Any]) -> tuple[float, float, float]:
    conviction = candidate.get("conviction") or {}
    market_vs_model = candidate.get("market_vs_model") or {}
    return (
        _num(conviction.get("score")),
        _num(market_vs_model.get("raw_probability_edge")),
        _num(candidate.get("confidence")),
    )


def conviction_evaluation_run(
    *,
    watch_ready_edges: bool = False,
    max_watch_count: int = 5,
    min_conviction_score: float = 58,
    labels: list[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    allowed_labels = {str(label).lower() for label in (labels or DEFAULT_LABELS)}
    board = dashboard_grouped(include_secondary=False)
    ready_edges = board.get("ready_edges") or []
    all_candidates = [_candidate_from_market(market) for market in ready_edges]
    candidates = [
        candidate
        for candidate in all_candidates
        if ((candidate.get("readiness") or {}).get("actionable"))
        and str((candidate.get("conviction") or {}).get("label") or "").lower() in allowed_labels
        and _num((candidate.get("conviction") or {}).get("score")) >= float(min_conviction_score)
        and candidate.get("prop_snapshot_id")
    ]
    candidates.sort(key=_sort_key, reverse=True)
    selected = candidates[: max(0, int(max_watch_count))]
    policy_default_count = sum(1 for candidate in selected if (candidate.get("availability") or {}).get("freshness_status") == "policy_default")

    created = 0
    duplicates = 0
    skipped: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []

    if watch_ready_edges and not dry_run:
        for candidate in selected:
            prop_snapshot_id = candidate.get("prop_snapshot_id")
            if not prop_snapshot_id:
                skipped.append({"group_id": candidate.get("group_id"), "reason": "missing_prop_snapshot_id"})
                continue
            try:
                result = create_watchlist_item(
                    int(prop_snapshot_id),
                    group_id=str(candidate.get("group_id") or ""),
                    watched_side=candidate.get("recommended_side"),
                    watched_bookmaker=candidate.get("bookmaker"),
                    notes="Conviction evaluation sample.",
                    evaluation_sample=True,
                )
            except ValueError as exc:
                skipped.append({"group_id": candidate.get("group_id"), "reason": str(exc)})
                continue
            if result.get("duplicate"):
                duplicates += 1
            else:
                created += 1
            items.append(result["item"])

    next_actions = [
        "Refresh watchlist before games to capture movement.",
        "Compute closing-line proxies after pregame snapshots exist.",
        "Grade final games and review Model Quality conviction segments.",
    ]
    if not selected:
        next_actions = ["No ready conviction candidates matched the requested labels/score; review Ready Edges and blockers."]
    elif dry_run:
        next_actions.insert(0, "Approve watching selected candidates when ready to create evaluation samples.")

    return {
        "dry_run": dry_run,
        "watch_ready_edges": watch_ready_edges,
        "requested": {
            "max_watch_count": max_watch_count,
            "min_conviction_score": min_conviction_score,
            "labels": sorted(allowed_labels),
        },
        "coverage_summary": {
            "ready_edges": len(ready_edges),
            "matching_candidates": len(candidates),
            "selected_candidates": len(selected),
            "policy_default_availability_candidates": policy_default_count,
            "active_watchlist": (list_watchlist_items().get("summary") or {}).get("active"),
        },
        "candidates": selected,
        "created_count": created,
        "duplicate_count": duplicates,
        "skipped_count": len(skipped),
        "skipped": skipped,
        "items": items,
        "next_actions": next_actions,
    }
