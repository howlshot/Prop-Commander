from __future__ import annotations

from typing import Any


def readiness_snapshot() -> dict[str, Any]:
    from .queries import dashboard_grouped

    board = dashboard_grouped(include_secondary=False)
    markets = board.get("markets") or []
    ready_edges = board.get("ready_edges") or []
    blockers: dict[str, int] = {}
    for market in markets:
        for reason in (market.get("readiness") or {}).get("reasons") or []:
            blockers[str(reason)] = blockers.get(str(reason), 0) + 1
    return {
        "ready_edges": len(ready_edges),
        "needs_review": sum(1 for market in markets if (market.get("readiness") or {}).get("status") == "needs_review"),
        "limited": sum(1 for market in markets if (market.get("readiness") or {}).get("status") == "limited"),
        "availability_unknown": sum(
            1 for market in markets if (market.get("availability") or {}).get("player_status") in {None, "unknown"}
        ),
        "low_confidence_matches": sum(1 for market in markets if (market.get("match") or {}).get("is_low_confidence")),
        "ready_group_ids": [market.get("group_id") for market in ready_edges],
        "ready_markets": [
            {
                "group_id": market.get("group_id"),
                "player_name": market.get("player_name"),
                "market_label": market.get("market_label"),
                "game": market.get("game"),
                "best_offer": market.get("best_offer"),
            }
            for market in ready_edges[:20]
        ],
        "blockers": blockers,
    }


def readiness_impact(before: dict[str, Any] | None) -> dict[str, Any]:
    before = before or readiness_snapshot()
    after = readiness_snapshot()
    before_ids = set(before.get("ready_group_ids") or [])
    newly_ready = [market for market in after.get("ready_markets") or [] if market.get("group_id") not in before_ids]
    remaining = sorted((after.get("blockers") or {}).items(), key=lambda item: item[1], reverse=True)[:8]
    return {
        "before": {
            "ready_edges": before.get("ready_edges", 0),
            "needs_review": before.get("needs_review", 0),
            "availability_unknown": before.get("availability_unknown", 0),
        },
        "after": {
            "ready_edges": after.get("ready_edges", 0),
            "needs_review": after.get("needs_review", 0),
            "availability_unknown": after.get("availability_unknown", 0),
        },
        "newly_ready_markets": newly_ready,
        "remaining_blockers": [{"reason": reason, "count": count} for reason, count in remaining],
    }
