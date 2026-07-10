from __future__ import annotations

from typing import Any


def market_readiness(
    *,
    match: dict[str, Any] | None = None,
    availability: dict[str, Any] | None = None,
    projection: dict[str, Any] | None = None,
    game_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    match = match or {}
    availability = availability or {}
    projection = projection or {}
    game_context = game_context or {}
    reasons: list[str] = []
    score = 100

    status_value = availability.get("player_status")
    freshness = availability.get("freshness_status")
    if status_value in {"out", "inactive"}:
        return {
            "status": "unavailable",
            "score": 0,
            "reasons": [f"Player status is {status_value}."],
            "actionable": False,
        }

    if not match.get("matched"):
        reasons.append("Identity match needs review.")
        score -= 35
    elif match.get("is_low_confidence") or float(match.get("match_confidence") or 0) < 0.85:
        reasons.append("Identity match is low confidence.")
        score -= 30

    sample_size = int(match.get("logs_sample_size") or 0)
    if sample_size == 0:
        reasons.append("No matched player logs are available.")
        score -= 30
    elif sample_size < 5:
        reasons.append("Matched player log sample is limited.")
        score -= 12

    if status_value in {None, "unknown"}:
        reasons.append("Availability is unknown.")
        score -= 12
    elif freshness in {"stale", "missing", None}:
        reasons.append(f"Availability data is {freshness or 'missing'}.")
        score -= 10
    elif status_value in {"questionable", "doubtful"}:
        reasons.append(f"Availability is unresolved: {status_value}.")
        score -= 18

    if projection.get("model_version") not in {"player_history_v1", "player_history_v2", "player_history_v3"}:
        reasons.append("Projection is not using a player-history model.")
        score -= 12

    if game_context.get("spread") is None or game_context.get("total") is None:
        reasons.append("Game spread/total context is missing.")
        score -= 8

    score = max(0, min(100, score))
    if any("Identity" in reason or "No matched player logs" in reason for reason in reasons):
        status = "needs_review"
    elif reasons:
        status = "limited"
    else:
        status = "ready"
    return {
        "status": status,
        "score": score,
        "reasons": reasons,
        "actionable": status == "ready",
    }
