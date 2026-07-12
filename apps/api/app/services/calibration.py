from __future__ import annotations

import json
from typing import Any

from ..db import connect, row_to_dict
from .stat_math import is_noisy_stat, prop_type_to_stat_key


POINTS_FAMILY = {
    "player_points",
    "player_points_rebounds_assists",
    "player_points_rebounds",
    "player_points_assists",
}
COMBO_FAMILY = {
    "player_points_rebounds_assists",
    "player_points_rebounds",
    "player_points_assists",
    "player_rebounds_assists",
}
FRAGILE_FAMILY = POINTS_FAMILY | COMBO_FAMILY | {"player_threes"}


def market_family(prop_type: str | None) -> str:
    prop_type = str(prop_type or "")
    if prop_type == "player_assists":
        return "assists"
    if prop_type == "player_rebounds":
        return "rebounds"
    if prop_type == "player_points":
        return "points"
    if prop_type == "player_threes":
        return "threes"
    if prop_type in {"player_points_rebounds_assists", "player_points_rebounds", "player_points_assists"}:
        return "points_combo"
    if prop_type == "player_rebounds_assists":
        return "combo"
    if prop_type == "player_fantasy_points":
        return "fantasy"
    stat_key = prop_type_to_stat_key(prop_type)
    if is_noisy_stat(stat_key):
        return "noisy"
    return "standard"


def cluster_family(prop_type: str | None) -> str:
    prop_type = str(prop_type or "")
    if prop_type in COMBO_FAMILY:
        return "combo_family"
    if prop_type in {"player_points", "player_threes"}:
        return "points_family"
    if prop_type == "player_rebounds":
        return "rebounds_family"
    if prop_type == "player_assists":
        return "assists_family"
    return market_family(prop_type)


def _num(value: Any, default: float = 0.0) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _cap(current: int, cap: int, reason: str, caps: list[dict[str, Any]]) -> int:
    caps.append({"cap": cap, "reason": reason})
    return min(current, cap)


def _selected_probability(projection: dict[str, Any], side: str | None) -> float | None:
    side = str(side or "").upper()
    if side == "LESS":
        value = projection.get("probability_less")
        if value is None:
            value = projection.get("prob_less") or projection.get("prob_under")
        return _num(value, 0.0)
    if side == "MORE":
        value = projection.get("probability_more")
        if value is None:
            value = projection.get("prob_more") or projection.get("prob_over")
        return _num(value, 0.0)
    return None


def market_play_threshold(prop_type: str | None, noisy: bool | None = None) -> dict[str, Any]:
    prop_type = str(prop_type or "")
    family = market_family(prop_type)
    stat_key = prop_type_to_stat_key(prop_type)
    if noisy is None:
        noisy = is_noisy_stat(stat_key)
    if family == "assists":
        return {"probability": 0.57, "confidence": 65, "reason": "Assists have been the most stable graded market family.", "market_family": family}
    if family == "rebounds":
        return {"probability": 0.62, "confidence": 70, "reason": "Rebounds require a stronger calibrated edge.", "market_family": family}
    if family == "points":
        return {"probability": 0.64, "confidence": 72, "reason": "Points props require stronger calibrated evidence.", "market_family": family}
    if family == "threes":
        return {"probability": 0.70, "confidence": 74, "reason": "Threes are volatile and require a larger edge.", "market_family": family}
    if family == "points_combo":
        return {"probability": 0.70, "confidence": 74, "reason": "Points-combo props are fragile and require a larger edge.", "market_family": family}
    if family == "combo":
        return {"probability": 0.68, "confidence": 74, "reason": "Combo props require extra stability.", "market_family": family}
    if family == "fantasy":
        return {"probability": 0.62, "confidence": 72, "reason": "Fantasy props require stronger multi-stat support.", "market_family": family}
    if noisy:
        return {"probability": 0.64, "confidence": 74, "reason": "Noisy market requires stronger evidence.", "market_family": family}
    return {"probability": 0.60, "confidence": 70, "reason": "Standard calibrated PLAY threshold.", "market_family": family}


def calibrate_recommendation(
    *,
    projection: dict[str, Any],
    prop_type: str | None,
    availability: dict[str, Any] | None = None,
    context_review: dict[str, Any] | None = None,
    match: dict[str, Any] | None = None,
    readiness: dict[str, Any] | None = None,
    role_matchup_context: dict[str, Any] | None = None,
    game_context: dict[str, Any] | None = None,
    missing_data: list[str] | None = None,
    model_version: str | None = None,
) -> dict[str, Any]:
    existing_calibration = projection.get("calibration") if isinstance(projection.get("calibration"), dict) else {}
    original_label = str(
        projection.get("raw_recommendation")
        or projection.get("original_recommendation")
        or existing_calibration.get("original_label")
        or projection.get("recommendation")
        or projection.get("label")
        or "PASS"
    ).upper()
    original_side = str(
        projection.get("raw_side")
        or projection.get("original_side")
        or existing_calibration.get("original_side")
        or projection.get("recommended_side")
        or projection.get("side")
        or "NONE"
    ).upper()
    original_confidence = int(
        _num(
            projection.get("raw_confidence")
            if projection.get("raw_confidence") is not None
            else projection.get("original_confidence")
            if projection.get("original_confidence") is not None
            else existing_calibration.get("original_confidence")
            if existing_calibration.get("original_confidence") is not None
            else projection.get("confidence"),
            0,
        )
    )
    calibrated_confidence = original_confidence
    calibrated_label = original_label
    calibrated_side = original_side
    reasons: list[str] = []
    caps: list[dict[str, Any]] = []
    warnings: list[str] = []
    missing = list(missing_data or projection.get("missing_data") or [])
    availability = availability or {}
    context_review = context_review or {}
    match = match or {}
    readiness = readiness or {}
    role_matchup_context = role_matchup_context or {}
    game_context = game_context or {}
    model_version = model_version or str(projection.get("model_version") or "")

    freshness = str(availability.get("freshness_status") or "").lower()
    source = str(availability.get("source") or "").lower()
    status = str(availability.get("player_status") or "").lower()
    warning_count = int(context_review.get("warning_count") or 0)
    hermes_warning_count = int(context_review.get("hermes_warning_count") or 0)
    role_note_count = int(context_review.get("hermes_role_note_count") or 0)
    logs_sample_size = int(match.get("logs_sample_size") or 0)
    prop_type_value = str(prop_type or "")
    family = market_family(prop_type_value)
    fragile_market = prop_type_value in FRAGILE_FAMILY or family in {"points_combo", "combo", "threes", "noisy"}
    stability_buffer_market = family in {"points_combo", "combo", "threes", "noisy"}
    matchup_rating = str(role_matchup_context.get("rating") or "").lower()
    matchup_warnings = list(role_matchup_context.get("warnings") or [])
    has_game_context = game_context.get("spread") is not None and game_context.get("total") is not None

    if freshness == "policy_default" or source == "availability_default_policy":
        calibrated_confidence = _cap(
            calibrated_confidence,
            78,
            "Availability is assumed by policy, not explicitly confirmed.",
            caps,
        )
        warnings.append("Policy-default availability is an assumption.")
    if freshness in {"missing", "stale"}:
        calibrated_confidence = _cap(calibrated_confidence, 78, f"Availability data is {freshness}.", caps)
    if role_note_count:
        calibrated_confidence = _cap(calibrated_confidence, 72, "Hermes found role-shift context to review.", caps)
    if hermes_warning_count:
        calibrated_confidence = _cap(calibrated_confidence, 74, "Hermes flagged this ready edge for review.", caps)
    if warning_count >= 2:
        calibrated_confidence = _cap(calibrated_confidence, 70, "Multiple unresolved context warnings are attached.", caps)
    if logs_sample_size and logs_sample_size < 5:
        calibrated_confidence = _cap(calibrated_confidence, 72, "Player log sample is below five games.", caps)
    elif logs_sample_size and logs_sample_size < 10:
        calibrated_confidence = _cap(calibrated_confidence, 82, "Player log sample is below ten games.", caps)
    if family in {"points_combo", "combo"}:
        calibrated_confidence = _cap(calibrated_confidence, 80, "Correlated combo market confidence is capped.", caps)
    if family == "threes":
        calibrated_confidence = _cap(calibrated_confidence, 80, "Three-point market confidence is capped for volatility.", caps)
    if not has_game_context:
        calibrated_confidence = _cap(calibrated_confidence, 80, "Game spread/total context is missing.", caps)
    matchup_incomplete = matchup_rating in {"", "unknown"} or bool(matchup_warnings)
    if matchup_incomplete:
        calibrated_confidence = _cap(calibrated_confidence, 80, "Role matchup context is incomplete.", caps)
    if model_version == "fallback_market_proxy_v0":
        calibrated_confidence = _cap(calibrated_confidence, 68, "Fallback model cannot carry high confidence.", caps)
    if len(missing) >= 2:
        calibrated_confidence = _cap(calibrated_confidence, 78, "Projection has multiple missing-data warnings.", caps)
    clean_high_confidence_context = (
        freshness == "fresh"
        and source != "availability_default_policy"
        and warning_count == 0
        and hermes_warning_count == 0
        and role_note_count == 0
        and logs_sample_size >= 10
        and not missing
        and has_game_context
        and matchup_rating not in {"", "unknown"}
        and not matchup_warnings
    )
    if calibrated_confidence > 84 and not clean_high_confidence_context:
        calibrated_confidence = _cap(calibrated_confidence, 84, "85+ confidence requires clean identity, availability, logs, game, matchup, and context data.", caps)

    if status in {"out", "inactive"}:
        calibrated_label = "AVOID"
        calibrated_side = "NONE"
        reasons.append("Player is unavailable.")
    elif status in {"questionable", "doubtful"} and calibrated_label == "PLAY":
        calibrated_label = "LEAN"
        reasons.append("Unresolved player availability downgrades PLAY to LEAN.")

    threshold = market_play_threshold(prop_type_value)
    selected_prob = _selected_probability(projection, original_side)
    strong_clean_non_assist = (
        family in {"points", "rebounds"}
        and selected_prob is not None
        and selected_prob >= float(threshold["probability"]) + 0.02
        and has_game_context
        and not matchup_incomplete
        and warning_count == 0
        and hermes_warning_count == 0
        and role_note_count == 0
        and logs_sample_size >= 10
        and model_version in {"player_history_v1", "player_history_v2", "player_history_v3", "player_history_v3_1"}
    )
    if calibrated_label == "PLAY":
        if selected_prob is None or selected_prob < float(threshold["probability"]):
            calibrated_label = "LEAN" if selected_prob is not None and selected_prob >= 0.54 else "PASS"
            reasons.append(
                f"{prop_type_value or 'market'} did not clear calibrated PLAY probability threshold "
                f"({(selected_prob or 0):.1%} vs {float(threshold['probability']):.1%})."
            )
        if calibrated_confidence < int(threshold["confidence"]):
            calibrated_label = "LEAN" if calibrated_confidence >= 55 else "PASS"
            reasons.append(
                f"Confidence after caps ({calibrated_confidence}) is below calibrated PLAY threshold "
                f"({threshold['confidence']})."
            )
        if stability_buffer_market and selected_prob is not None and selected_prob < float(threshold["probability"]) + 0.04:
            calibrated_label = "LEAN" if calibrated_confidence >= 55 else "PASS"
            reasons.append("Fragile market did not clear the extra v0.8.6 stability buffer.")
        if (
            (freshness == "policy_default" or source == "availability_default_policy")
            and family not in {"assists"}
            and not strong_clean_non_assist
        ):
            calibrated_label = "LEAN" if calibrated_confidence >= 55 else "PASS"
            reasons.append("Policy-default availability requires strong clean context for non-assist PLAY candidates.")
        if (warning_count or hermes_warning_count or role_note_count) and fragile_market:
            calibrated_label = "LEAN" if selected_prob is not None and selected_prob >= float(threshold["probability"]) and calibrated_confidence >= 55 else "PASS"
            reasons.append("Context warnings prevent fragile markets from carrying PLAY.")
        if original_side == "LESS" and (role_note_count or hermes_warning_count) and prop_type_value in POINTS_FAMILY:
            calibrated_label = "LEAN" if calibrated_confidence >= 55 else "PASS"
            reasons.append("Points-family LESS is downgraded because role-shift context can break unders.")
    elif calibrated_label == "LEAN" and calibrated_confidence < 55:
        calibrated_label = "PASS"
        reasons.append("Confidence after caps is below LEAN threshold.")

    if calibrated_label == "PASS":
        calibrated_side = "NONE"

    changed = calibrated_label != original_label or calibrated_confidence != original_confidence or calibrated_side != original_side
    if caps and not reasons:
        reasons.append("Confidence was capped by calibration guardrails.")
    return {
        "version": "calibration_guardrails_v2",
        "market_family": family,
        "fragile_market": fragile_market,
        "original_label": original_label,
        "original_side": original_side,
        "original_confidence": original_confidence,
        "calibrated_label": calibrated_label,
        "calibrated_side": calibrated_side,
        "calibrated_confidence": calibrated_confidence,
        "effective_label": calibrated_label,
        "effective_side": calibrated_side,
        "effective_confidence": calibrated_confidence,
        "changed": changed,
        "downgraded": _label_rank(calibrated_label) < _label_rank(original_label),
        "selected_probability": selected_prob,
        "play_threshold": threshold,
        "caps": caps,
        "reasons": reasons,
        "warnings": warnings,
    }


def _label_rank(label: str) -> int:
    return {"AVOID": 0, "PASS": 1, "LEAN": 2, "PLAY": 3}.get(str(label or "").upper(), 1)


def store_calibration_snapshot(
    *,
    prop_snapshot_id: int,
    projection_id: int | None = None,
    recommendation_id: int | None = None,
    calibration: dict[str, Any],
) -> dict[str, Any]:
    with connect() as conn:
        existing = row_to_dict(
            conn.execute(
                """
                SELECT *
                FROM calibration_snapshots
                WHERE prop_snapshot_id = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (prop_snapshot_id,),
            ).fetchone()
        )
        payload = json.dumps(calibration, sort_keys=True)
        if existing and existing.get("payload_json") == payload:
            return existing
        cursor = conn.execute(
            """
            INSERT INTO calibration_snapshots(
              prop_snapshot_id, projection_id, recommendation_id,
              original_label, calibrated_label, original_confidence, calibrated_confidence,
              cap_reasons_json, threshold_reason, payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prop_snapshot_id,
                projection_id,
                recommendation_id,
                calibration.get("original_label"),
                calibration.get("calibrated_label"),
                calibration.get("original_confidence"),
                calibration.get("calibrated_confidence"),
                json.dumps(calibration.get("caps") or []),
                (calibration.get("play_threshold") or {}).get("reason"),
                payload,
            ),
        )
        conn.commit()
        return row_to_dict(conn.execute("SELECT * FROM calibration_snapshots WHERE id = ?", (cursor.lastrowid,)).fetchone()) or {}
