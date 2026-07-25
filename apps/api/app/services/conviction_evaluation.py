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
    context_review = market.get("context_review") or {}
    return {
        "group_id": market.get("group_id"),
        "game_id": market.get("game_id") or (market.get("game") or {}).get("id"),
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
        "context_review": context_review,
        "odds_source": market.get("odds_source") or {},
        "warnings": [
            "Availability is policy-default assumed available."
            for _ in [0]
            if availability.get("freshness_status") == "policy_default"
        ]
        + [
            message
            for message in (context_review.get("messages") or [])[:2]
            if message
        ],
    }


def _sort_key(candidate: dict[str, Any]) -> tuple[float, float, float, float]:
    market_vs_model = candidate.get("market_vs_model") or {}
    context_review = candidate.get("context_review") or {}
    readiness = candidate.get("readiness") or {}
    clean_bonus = 1.0 if context_review.get("context_review_status") == "clean" else 0.0
    return (
        clean_bonus,
        _num(market_vs_model.get("raw_probability_edge")),
        _num(readiness.get("score")),
        _num(candidate.get("confidence")),
    )


def conviction_evaluation_run(
    *,
    watch_ready_edges: bool = False,
    max_watch_count: int = 5,
    min_conviction_score: float = 58,
    labels: list[str] | None = None,
    dry_run: bool = True,
    selected_group_ids: list[str] | None = None,
    max_candidates_per_game: int = 3,
) -> dict[str, Any]:
    allowed_labels = {str(label).lower() for label in (labels or DEFAULT_LABELS)}
    board = dashboard_grouped(include_secondary=False)
    ready_edges = board.get("ready_edges") or []
    all_candidates = [_candidate_from_market(market) for market in ready_edges]
    candidates = [
        candidate
        for candidate in all_candidates
        if ((candidate.get("readiness") or {}).get("actionable"))
        and str(candidate.get("recommendation") or "").lower() in allowed_labels
        and _num((candidate.get("market_vs_model") or {}).get("raw_probability_edge")) > 0
        and candidate.get("prop_snapshot_id")
    ]
    candidates.sort(key=_sort_key, reverse=True)
    game_counts: dict[str, int] = {}
    exposure_eligible: list[dict[str, Any]] = []
    exposure_excluded: list[dict[str, Any]] = []
    per_game_limit = max(1, int(max_candidates_per_game))
    for candidate in candidates:
        game_key = str(candidate.get("game_id") or candidate.get("matchup") or "unknown")
        rank = game_counts.get(game_key, 0) + 1
        game_counts[game_key] = rank
        candidate["game_exposure_rank"] = rank
        candidate["game_exposure_limit"] = per_game_limit
        if rank <= per_game_limit:
            exposure_eligible.append(candidate)
        else:
            exposure_excluded.append(candidate)
    selected_ids = {str(group_id) for group_id in (selected_group_ids or []) if group_id}
    clean_candidates = [
        candidate
        for candidate in exposure_eligible
        if (candidate.get("context_review") or {}).get("context_review_status") == "clean"
        and (candidate.get("odds_source") or {}).get("learning_eligible", True)
    ]
    review_candidates = [candidate for candidate in exposure_eligible if candidate not in clean_candidates]
    provisional_candidates = [
        candidate
        for candidate in exposure_eligible
        if (candidate.get("odds_source") or {}).get("provisional")
    ]
    if selected_ids:
        selected = [candidate for candidate in candidates if str(candidate.get("group_id")) in selected_ids][: max(0, int(max_watch_count))]
    else:
        selected = exposure_eligible[: max(0, int(max_watch_count))]
    watch_selected = selected
    if watch_ready_edges and not dry_run and not selected_ids:
        watch_selected = clean_candidates[: max(0, int(max_watch_count))]
    policy_default_count = sum(1 for candidate in selected if (candidate.get("availability") or {}).get("freshness_status") == "policy_default")
    review_selected_count = sum(1 for candidate in selected if (candidate.get("context_review") or {}).get("context_review_status") != "clean")

    created = 0
    duplicates = 0
    skipped: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []

    if watch_ready_edges and not dry_run:
        for candidate in watch_selected:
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
    elif watch_ready_edges and not selected_ids and review_candidates:
        next_actions.insert(0, "Context-warning candidates were not auto-watched; select them explicitly after review.")
    if provisional_candidates:
        next_actions.insert(0, "Provisional-source candidates require explicit selection and are excluded from trusted evaluation.")

    return {
        "dry_run": dry_run,
        "watch_ready_edges": watch_ready_edges,
        "requested": {
            "max_watch_count": max_watch_count,
            "min_conviction_score": min_conviction_score,
            "labels": sorted(allowed_labels),
            "selected_group_ids": sorted(selected_ids),
            "max_candidates_per_game": per_game_limit,
            "legacy_min_conviction_score_ignored_for_ranking": min_conviction_score,
        },
        "ranking_policy": {
            "basis": ["context_cleanliness", "positive_no_vig_edge", "readiness_score", "stored_confidence"],
            "conviction_role": "advisory_display_only",
        },
        "coverage_summary": {
            "ready_edges": len(ready_edges),
            "matching_candidates": len(candidates),
            "game_exposure_eligible_candidates": len(exposure_eligible),
            "excluded_by_game_exposure_limit": len(exposure_excluded),
            "selected_candidates": len(selected),
            "clean_candidates": len(clean_candidates),
            "context_review_candidates": len(review_candidates),
            "provisional_source_candidates": len(provisional_candidates),
            "selected_context_review_candidates": review_selected_count,
            "policy_default_availability_candidates": policy_default_count,
            "active_watchlist": (list_watchlist_items().get("summary") or {}).get("active"),
        },
        "candidates": selected,
        "clean_candidates": clean_candidates[: max(0, int(max_watch_count))],
        "context_review_candidates": review_candidates[: max(0, int(max_watch_count))],
        "provisional_source_candidates": provisional_candidates[: max(0, int(max_watch_count))],
        "game_exposure_excluded": exposure_excluded,
        "created_count": created,
        "duplicate_count": duplicates,
        "skipped_count": len(skipped),
        "skipped": skipped,
        "items": items,
        "next_actions": next_actions,
    }
