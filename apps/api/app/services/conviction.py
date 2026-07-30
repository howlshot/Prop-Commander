from __future__ import annotations

import json
from typing import Any

from ..db import connect, row_to_dict
from .corroboration import corroboration_for_evidence
from .market_vs_model import calculate_market_vs_model


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _label(score: float, caps: list[str], availability_status: str | None = None) -> str:
    if availability_status in {"out", "inactive"} or "unavailable" in caps:
        return "unavailable"
    if any(cap in caps for cap in ["needs_review", "identity_needs_review", "missing_logs"]):
        return "needs_review"
    if score >= 80:
        return "strong_play"
    if score >= 70:
        return "play"
    if score >= 58:
        return "lean"
    if score >= 45:
        return "pass"
    return "avoid"


def data_quality_for_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    readiness = evidence.get("readiness") or {}
    match = evidence.get("match_provenance") or evidence.get("match") or {}
    availability = evidence.get("availability") or {}
    projection = evidence.get("projection") or {}
    game = evidence.get("game_context") or {}
    missing_data = evidence.get("missing_data") or []
    score = 100
    caps: list[str] = []
    reasons: list[str] = []

    status = availability.get("player_status")
    freshness = availability.get("freshness_status")
    if status in {"out", "inactive"}:
        score = 0
        caps.append("unavailable")
        reasons.append(f"Player status is {status}.")
    elif status in {None, "unknown"}:
        score -= 18
        caps.append("unknown_availability")
        reasons.append("Availability is unknown.")
    elif freshness not in {"fresh", "policy_default"}:
        score -= 12
        caps.append("stale_or_missing_availability")
        reasons.append(f"Availability freshness is {freshness or 'missing'}.")
    elif status in {"questionable", "doubtful"}:
        score -= 20
        caps.append("unresolved_availability")
        reasons.append(f"Availability is unresolved: {status}.")
    elif freshness == "policy_default":
        score -= 4
        reasons.append("Availability is assumed available by policy, not independently verified.")

    if not match.get("matched"):
        score -= 35
        caps.append("identity_needs_review")
        reasons.append("Identity is not matched.")
    elif match.get("is_low_confidence") or _num(match.get("match_confidence")) < 0.85:
        score -= 30
        caps.append("identity_needs_review")
        reasons.append("Identity match is low confidence.")
    elif match.get("verified"):
        score += 3

    sample_size = int(_num(match.get("logs_sample_size"), 0))
    if sample_size == 0:
        score -= 30
        caps.append("missing_logs")
        reasons.append("No matched player logs are available.")
    elif sample_size < 5:
        score -= 12
        caps.append("low_sample_size")
        reasons.append("Matched player log sample is limited.")

    if projection.get("model_version") not in {"player_history_v1", "player_history_v2", "player_history_v3"}:
        score -= 15
        caps.append("fallback_model")
        reasons.append("Projection is not using a player-history model.")
    if game.get("spread") is None or game.get("total") is None:
        score -= 8
        caps.append("missing_game_context")
        reasons.append("Game spread/total context is missing.")
    if missing_data:
        filtered_missing = [
            str(item)
            for item in missing_data
            if not (freshness == "policy_default" and "availability data is" in str(item).lower())
        ]
        score -= min(15, len(filtered_missing) * 3)
        reasons.extend(filtered_missing[:3])
    if readiness.get("status") == "needs_review":
        caps.append("needs_review")
    if readiness.get("status") == "unavailable":
        caps.append("unavailable")

    score = int(max(0, min(100, score)))
    label = "high" if score >= 80 else "medium" if score >= 60 else "low" if score >= 40 else "blocked"
    if "unavailable" in caps or "identity_needs_review" in caps or "missing_logs" in caps:
        label = "blocked"
    return {"score": score, "label": label, "caps": list(dict.fromkeys(caps)), "reasons": list(dict.fromkeys(reasons))}


def _edge_score(market_vs_model: dict[str, Any]) -> int:
    raw = market_vs_model.get("raw_probability_edge")
    if raw is not None:
        return int(max(0, min(100, 50 + float(raw) * 500)))
    line_edge = market_vs_model.get("line_edge")
    if line_edge is not None:
        return int(max(0, min(100, 50 + float(line_edge) * 8)))
    return 50


def conviction_for_evidence(evidence: dict[str, Any], *, prop_snapshot_id: int | None = None, projection_id: int | None = None, recommendation_id: int | None = None, store: bool = False) -> dict[str, Any]:
    market_vs_model = calculate_market_vs_model(evidence.get("market") or {}, evidence.get("projection") or {})
    corroboration = corroboration_for_evidence(evidence, market_vs_model)
    data_quality = data_quality_for_evidence(evidence)
    market_movement_score = 50
    edge_score = _edge_score(market_vs_model)
    score = round(0.40 * edge_score + 0.25 * data_quality["score"] + 0.25 * corroboration["score"] + 0.10 * market_movement_score)
    caps = list(dict.fromkeys([*(data_quality.get("caps") or [])]))
    availability = evidence.get("availability") or {}
    label = _label(score, caps, availability.get("player_status"))
    known_gaps = list(dict.fromkeys([*(corroboration.get("known_gaps") or []), *(data_quality.get("reasons") or [])]))
    if market_vs_model.get("market_quality") != "complete":
        known_gaps.append("Market probability is partial or unavailable.")
    known_gaps.append("Market movement score is neutral until watchlist/opening-line history exists.")
    result = {
        "score": score,
        "label": label,
        "model_side": market_vs_model.get("model_side"),
        "market_vs_model_edge": market_vs_model.get("raw_probability_edge"),
        "caps": caps,
        "components": {
            "edge": edge_score,
            "data_quality": data_quality["score"],
            "corroboration": corroboration["score"],
            "market_movement": market_movement_score,
        },
        "reason": _reason(label, market_vs_model, data_quality, corroboration),
        "known_gaps": list(dict.fromkeys(known_gaps))[:10],
    }
    if store and prop_snapshot_id is not None:
        store_conviction_snapshot(
            prop_snapshot_id=prop_snapshot_id,
            projection_id=projection_id,
            recommendation_id=recommendation_id,
            evidence=evidence,
            market_vs_model=market_vs_model,
            corroboration=corroboration,
            data_quality=data_quality,
            conviction=result,
        )
    return {
        "market_vs_model": market_vs_model,
        "corroboration": corroboration,
        "data_quality": data_quality,
        "conviction": result,
    }


def _reason(label: str, market_vs_model: dict[str, Any], data_quality: dict[str, Any], corroboration: dict[str, Any]) -> str:
    if label == "unavailable":
        return "Player is unavailable; conviction is blocked."
    if label == "needs_review":
        first = (data_quality.get("reasons") or ["Readiness cap requires review."])[0]
        return f"Model evidence is capped by data quality: {first}"
    edge = market_vs_model.get("edge_percentage_points")
    support = corroboration.get("supporting_count", 0)
    conflict = corroboration.get("conflicting_count", 0)
    return (
        f"Model-vs-market edge {edge if edge is not None else 'n/a'} percentage points "
        f"with {support} supporting and {conflict} conflicting signals."
    )


def store_conviction_snapshot(*, prop_snapshot_id: int, projection_id: int | None, recommendation_id: int | None, evidence: dict[str, Any], market_vs_model: dict[str, Any], corroboration: dict[str, Any], data_quality: dict[str, Any], conviction: dict[str, Any]) -> dict[str, Any]:
    readiness = evidence.get("readiness") or {}
    availability = evidence.get("availability") or {}
    availability_freshness = availability.get("freshness_status")
    availability_source = availability.get("source")
    availability_policy_default = 1 if availability_freshness == "policy_default" or availability_source == "availability_default_policy" else 0
    with connect() as conn:
        existing = conn.execute(
            """
            SELECT * FROM prop_conviction_snapshots
            WHERE prop_snapshot_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (prop_snapshot_id,),
        ).fetchone()
        payload = (
            prop_snapshot_id,
            projection_id,
            recommendation_id,
            (evidence.get("projection") or {}).get("model_version"),
            market_vs_model.get("market_probability"),
            market_vs_model.get("model_probability"),
            market_vs_model.get("raw_probability_edge"),
            market_vs_model.get("line_edge"),
            conviction.get("components", {}).get("edge"),
            data_quality.get("score"),
            corroboration.get("score"),
            conviction.get("components", {}).get("market_movement"),
            conviction.get("score"),
            conviction.get("label"),
            conviction.get("model_side"),
            readiness.get("status"),
            availability.get("player_status"),
            availability_source,
            availability_freshness,
            availability_policy_default,
            json.dumps(conviction.get("caps") or []),
            json.dumps(corroboration.get("signals") or []),
            json.dumps(conviction.get("known_gaps") or []),
        )
        if existing and existing["conviction_score"] == conviction.get("score") and existing["conviction_label"] == conviction.get("label"):
            return row_to_dict(existing) or {}
        row_id = conn.execute(
            """
            INSERT INTO prop_conviction_snapshots(
              prop_snapshot_id, projection_id, recommendation_id, model_version,
              market_implied_probability, model_probability, probability_edge,
              line_edge, edge_score, data_quality_score, corroboration_score,
              market_movement_score, conviction_score, conviction_label,
              model_side, readiness_status, availability_status,
              availability_source, availability_freshness,
              availability_policy_default, caps_json, signals_json,
              known_gaps_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        ).lastrowid
        return row_to_dict(conn.execute("SELECT * FROM prop_conviction_snapshots WHERE id = ?", (row_id,)).fetchone()) or {}
