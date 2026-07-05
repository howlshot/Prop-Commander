from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from statistics import pstdev
from typing import Any

from ..db import connect
from .calibration import calibrate_recommendation
from .player_splits import player_logs, player_splits
from .stat_math import FANTASY_SCORING_NOTE, is_noisy_stat, prop_type_to_stat_key, safe_float, stat_value


PLAYER_MODEL_VERSION = "player_history_v1"
FALLBACK_MODEL_VERSION = "fallback_market_proxy_v0"
MODEL_VERSION = FALLBACK_MODEL_VERSION


def american_to_implied_probability(price: int | None) -> float | None:
    if price is None:
        return None
    if price < 0:
        return abs(price) / (abs(price) + 100)
    return 100 / (price + 100)


def no_vig_probabilities(over_price: int | None, under_price: int | None) -> tuple[float, float]:
    over = american_to_implied_probability(over_price)
    under = american_to_implied_probability(under_price)
    if over is None and under is None:
        return 0.5, 0.5
    if over is None:
        under = under or 0.5
        return max(0.05, 1 - under), under
    if under is None:
        return over, max(0.05, 1 - over)
    total = over + under
    if total <= 0:
        return 0.5, 0.5
    return over / total, under / total


@dataclass(frozen=True)
class ProjectionResult:
    projected_mean: float
    projected_median: float
    prob_over: float
    prob_under: float
    fair_line: float
    confidence: int
    label: str
    side: str
    quick_reason: str
    drivers: list[str]
    risks: list[str]
    inputs_hash: str
    model_version: str
    projected_minutes: float | None = None
    season_rate: float | None = None
    last5_rate: float | None = None
    last10_rate: float | None = None
    probability_more: float | None = None
    probability_less: float | None = None
    missing_data: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)


def _weighted_average(parts: list[tuple[float | None, float]]) -> float | None:
    available = [(value, weight) for value, weight in parts if value is not None]
    weight_sum = sum(weight for _, weight in available)
    if not available or weight_sum <= 0:
        return None
    return sum((value or 0) * weight for value, weight in available) / weight_sum


def _normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _prob_more(mean: float, line: float, logs: list[dict[str, Any]], stat_key: str, noisy: bool) -> float:
    values = [stat_value(log, stat_key) for log in logs[:10]]
    if len(values) > 1:
        stdev = max(0.75, pstdev(values))
    else:
        stdev = max(1.0, math.sqrt(max(abs(mean), 1.0)))
    if noisy:
        stdev *= 1.35
    return max(0.01, min(0.99, 1.0 - _normal_cdf((line - mean) / stdev)))


def _recommendation(
    probability_more: float,
    probability_less: float,
    confidence: int,
    noisy: bool,
    missing_data: list[str],
    market_more: float,
    market_less: float,
) -> tuple[str, str, str]:
    model_side = "MORE" if probability_more >= probability_less else "LESS"
    selected_prob = max(probability_more, probability_less)
    market_side = "MORE" if market_more >= market_less else "LESS"
    model_prob_for_market = probability_more if market_side == "MORE" else probability_less
    severe_missing = len(missing_data) >= 3

    if model_prob_for_market < 0.48 and confidence >= 60:
        return "AVOID", market_side, "Model disagrees with the market-preferred side."
    if severe_missing:
        return "PASS", "NONE", "Too much missing data for an actionable recommendation."

    if noisy:
        if selected_prob >= 0.60 and confidence >= 68:
            return "PLAY", model_side, "Noisy market clears stricter v0.2 model thresholds."
        if selected_prob >= 0.56 and confidence >= 58:
            return "LEAN", model_side, "Noisy market has a modest edge but needs caution."
    else:
        if selected_prob >= 0.57 and confidence >= 65:
            return "PLAY", model_side, "Player-history projection shows a meaningful edge."
        if selected_prob >= 0.54 and confidence >= 55:
            return "LEAN", model_side, "Player-history projection shows a modest edge."
    return "PASS", "NONE", "Projection is close to the line or confidence is too low."


def _apply_context(
    confidence: int,
    label: str,
    side: str,
    quick_reason: str,
    drivers: list[str],
    risks: list[str],
    missing_data: list[str],
    evidence: dict[str, Any],
    context: dict[str, Any] | None,
) -> tuple[int, str, str, str, list[str], list[str], list[str], dict[str, Any]]:
    if not context:
        return confidence, label, side, quick_reason, drivers, risks, missing_data, evidence
    adjustments = context.get("context_adjustments") or {}
    availability = context.get("availability") or {}
    status = availability.get("player_status")
    adjusted_confidence = max(5, min(95, confidence + int(adjustments.get("confidence") or 0)))
    next_drivers = [*drivers]
    next_risks = [*risks]
    next_missing = [*missing_data]
    for note in adjustments.get("notes") or []:
        if note not in next_drivers:
            next_drivers.append(note)
    for risk in adjustments.get("risks") or []:
        if risk not in next_risks:
            next_risks.append(risk)
    if availability.get("freshness_status") in {"stale", "missing"}:
        warning = f"Availability data is {availability.get('freshness_status')}."
        if warning not in next_missing:
            next_missing.append(warning)
    next_label = label
    next_side = side
    next_reason = quick_reason
    if status in {"out", "inactive"}:
        next_label = "AVOID"
        next_side = "NONE"
        next_reason = "Player is unavailable; projection is not actionable."
    elif status in {"questionable", "doubtful"} and label == "PLAY":
        next_label = "LEAN"
        next_reason = "Player-history edge is downgraded by unresolved availability."
    evidence = {**evidence, **context, "context_adjustments": adjustments}
    return adjusted_confidence, next_label, next_side, next_reason, next_drivers, next_risks, next_missing, evidence


def _apply_calibration(
    *,
    prop_type: str,
    probability_more: float,
    probability_less: float,
    confidence: int,
    label: str,
    side: str,
    quick_reason: str,
    risks: list[str],
    missing_data: list[str],
    evidence: dict[str, Any],
    model_version: str,
) -> tuple[int, str, str, str, list[str], dict[str, Any]]:
    calibration = calibrate_recommendation(
        projection={
            "recommendation": label,
            "recommended_side": side,
            "confidence": confidence,
            "probability_more": probability_more,
            "probability_less": probability_less,
            "model_version": model_version,
            "missing_data": missing_data,
        },
        prop_type=prop_type,
        availability=evidence.get("availability"),
        context_review=evidence.get("context_review"),
        match=evidence.get("match_provenance"),
        readiness=evidence.get("readiness"),
        role_matchup_context=evidence.get("role_matchup_context"),
        game_context=evidence.get("game_context"),
        missing_data=missing_data,
        model_version=model_version,
    )
    raw_model = {
        "recommendation": label,
        "side": side,
        "confidence": confidence,
        "probability_more": probability_more,
        "probability_less": probability_less,
    }
    next_confidence = int(calibration.get("calibrated_confidence") or confidence)
    next_label = str(calibration.get("calibrated_label") or label)
    next_side = str(calibration.get("calibrated_side") or side)
    next_reason = quick_reason
    next_risks = [*risks]
    if calibration.get("changed"):
        next_reason = f"{quick_reason} Calibrated by confidence guardrails."
    for reason in calibration.get("reasons") or []:
        if reason not in next_risks:
            next_risks.append(reason)
    evidence = {
        **evidence,
        "raw_model": raw_model,
        "calibrated_model": {
            "recommendation": next_label,
            "side": next_side,
            "confidence": next_confidence,
            "probability_more": probability_more,
            "probability_less": probability_less,
        },
        "calibration": calibration,
    }
    return next_confidence, next_label, next_side, next_reason, next_risks, evidence


def _recent_logs_for_player(player_id: int) -> list[dict[str, Any]]:
    return player_logs(player_id, limit=20)


def _project_with_history(snapshot: dict, context: dict[str, Any] | None = None) -> ProjectionResult | None:
    if not snapshot.get("player_id"):
        return None
    player_id = int(snapshot["player_id"])
    logs = _recent_logs_for_player(player_id)
    if not logs:
        return None

    prop_type = snapshot["prop_type"]
    stat_key = prop_type_to_stat_key(prop_type)
    line = float(snapshot["line_value"])
    splits = player_splits(player_id)
    stat_splits = splits["stats"].get(stat_key)
    if not stat_splits:
        return None

    minutes = splits["minutes"]
    projected_minutes = _weighted_average(
        [
            (minutes.get("last_5_avg"), 0.45),
            (minutes.get("last_10_avg"), 0.25),
            (minutes.get("season_avg"), 0.20),
            (minutes.get("last_game"), 0.10),
        ]
    )
    season_rate = stat_splits["season"].get("per_minute")
    last5_rate = stat_splits["last5"].get("per_minute")
    last10_rate = stat_splits["last10"].get("per_minute")
    noisy = is_noisy_stat(stat_key)
    if noisy:
        projected_rate = _weighted_average([(season_rate, 0.60), (last10_rate, 0.25), (last5_rate, 0.15)])
    else:
        projected_rate = _weighted_average([(last10_rate, 0.50), (season_rate, 0.30), (last5_rate, 0.20)])

    missing_data: list[str] = []
    if len(logs) < 3:
        missing_data.append("Fewer than 3 player game logs are available.")
    if len(logs) < 5:
        missing_data.append("Last 5 sample is incomplete.")
    if projected_minutes is None:
        missing_data.append("Projected minutes could not be calculated.")
    if projected_rate is None:
        missing_data.append(f"Projected {stat_key} rate could not be calculated.")
    if projected_minutes is None or projected_rate is None:
        return None

    projected_mean = max(0.0, projected_minutes * projected_rate)
    if stat_key in {"double_double", "triple_double"}:
        event_rate = stat_splits["season"].get("average") or 0
        projected_mean = max(0.0, min(1.0, event_rate))
        missing_data.append("Milestone projection is a limited v0.2 event-rate proxy.")

    probability_more = _prob_more(projected_mean, line, logs, stat_key, noisy)
    probability_less = 1.0 - probability_more

    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    edge = abs(max(probability_more, probability_less) - 0.5)
    confidence = int(round(50 + edge * 180 + min(len(logs), 10) * 2))
    if noisy:
        confidence -= 8
    if len(logs) < 5:
        confidence -= 10
    if missing_data:
        confidence -= min(18, len(missing_data) * 5)
    confidence = max(20, min(88, confidence))

    label, side, quick_reason = _recommendation(
        probability_more,
        probability_less,
        confidence,
        noisy,
        missing_data,
        market_more,
        market_less,
    )
    drivers = [
        f"Projected minutes from recent history: {projected_minutes:.1f}.",
        f"Projected {stat_key} rate: {projected_rate:.4f} per minute.",
        "Projection uses player logs as the source of truth.",
    ]
    risks = []
    if noisy:
        risks.append("High-volatility prop type uses stricter thresholds.")
    if missing_data:
        risks.extend(missing_data)

    evidence = {
        "model_version": PLAYER_MODEL_VERSION,
        "minutes": {
            "projected": round(projected_minutes, 3),
            "season_avg": minutes.get("season_avg"),
            "last_5_avg": minutes.get("last_5_avg"),
            "last_10_avg": minutes.get("last_10_avg"),
            "volatility": minutes.get("volatility"),
        },
        "rates": {
            "season_per_min": season_rate,
            "last_5_per_min": last5_rate,
            "last_10_per_min": last10_rate,
            "projected_per_min": round(projected_rate, 6),
            "stat_key": stat_key,
        },
        "recent_logs": logs[:10],
        "fantasy_scoring": FANTASY_SCORING_NOTE if stat_key == "fantasy_points" else None,
    }
    confidence, label, side, quick_reason, drivers, risks, missing_data, evidence = _apply_context(
        confidence,
        label,
        side,
        quick_reason,
        drivers,
        risks,
        missing_data,
        evidence,
        context,
    )
    confidence, label, side, quick_reason, risks, evidence = _apply_calibration(
        prop_type=prop_type,
        probability_more=probability_more,
        probability_less=probability_less,
        confidence=confidence,
        label=label,
        side=side,
        quick_reason=quick_reason,
        risks=risks,
        missing_data=missing_data,
        evidence=evidence,
        model_version=PLAYER_MODEL_VERSION,
    )
    inputs_hash = hashlib.sha256(
        json.dumps(
            {
                "model_version": PLAYER_MODEL_VERSION,
                "prop_snapshot_id": snapshot.get("id"),
                "player_id": player_id,
                "prop_type": prop_type,
                "line": line,
                "logs": [(log.get("source_game_id"), log.get("updated_at")) for log in logs[:10]],
                "context": evidence.get("context_adjustments"),
            },
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    return ProjectionResult(
        projected_mean=round(projected_mean, 3),
        projected_median=round(projected_mean, 3),
        prob_over=round(probability_more, 4),
        prob_under=round(probability_less, 4),
        fair_line=round(projected_mean, 3),
        confidence=confidence,
        label=label,
        side=side,
        quick_reason=quick_reason,
        drivers=drivers,
        risks=risks,
        inputs_hash=inputs_hash,
        model_version=PLAYER_MODEL_VERSION,
        projected_minutes=round(projected_minutes, 3),
        season_rate=season_rate,
        last5_rate=last5_rate,
        last10_rate=last10_rate,
        probability_more=round(probability_more, 4),
        probability_less=round(probability_less, 4),
        missing_data=missing_data,
        evidence=evidence,
    )


def _fallback_projection(snapshot: dict, missing_data: list[str] | None = None, context: dict[str, Any] | None = None) -> ProjectionResult:
    line = float(snapshot["line_value"])
    prop_type = snapshot["prop_type"]
    over_price = snapshot.get("over_price")
    under_price = snapshot.get("under_price")
    prob_over, prob_under = no_vig_probabilities(over_price, under_price)
    selected_side = "MORE" if prob_over >= prob_under else "LESS"
    selected_prob = max(prob_over, prob_under)
    edge = abs(selected_prob - 0.5)
    stat_key = prop_type_to_stat_key(prop_type)
    noisy = is_noisy_stat(stat_key)

    direction = 1 if selected_side == "MORE" else -1
    volatility_scale = 1.0 if not noisy else 0.65
    projected_mean = max(0.0, line + direction * edge * 2.4 * volatility_scale)

    confidence = int(round(45 + edge * 180))
    if noisy:
        confidence -= 12
    if over_price is None or under_price is None:
        confidence -= 8
    confidence = max(20, min(62, confidence))

    missing = missing_data or ["No player game logs available; using market proxy fallback."]
    drivers = ["Market price is used only because player-history data is missing."]
    risks = ["Fallback projection is lower confidence than player_history_v1."] + missing
    label, side, quick_reason = _recommendation(prob_over, prob_under, confidence, noisy, missing, prob_over, prob_under)
    if label == "PLAY":
        label = "LEAN"
        quick_reason = "Fallback model has an apparent edge, but it is capped below PLAY."

    inputs_hash = hashlib.sha256(
        json.dumps(
            {
                "model_version": FALLBACK_MODEL_VERSION,
                "prop_type": prop_type,
                "line": line,
                "over_price": over_price,
                "under_price": under_price,
                "bookmaker": snapshot.get("bookmaker"),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    evidence = {
        "model_version": FALLBACK_MODEL_VERSION,
        "minutes": {"projected": None, "season_avg": None, "last_5_avg": None, "last_10_avg": None, "volatility": None},
        "rates": {"season_per_min": None, "last_5_per_min": None, "last_10_per_min": None, "stat_key": stat_key},
        "recent_logs": [],
    }
    confidence, label, side, quick_reason, drivers, risks, missing, evidence = _apply_context(
        confidence,
        label,
        side,
        quick_reason,
        drivers,
        risks,
        missing,
        evidence,
        context,
    )
    confidence, label, side, quick_reason, risks, evidence = _apply_calibration(
        prop_type=prop_type,
        probability_more=prob_over,
        probability_less=prob_under,
        confidence=confidence,
        label=label,
        side=side,
        quick_reason=quick_reason,
        risks=risks,
        missing_data=missing,
        evidence=evidence,
        model_version=FALLBACK_MODEL_VERSION,
    )
    return ProjectionResult(
        projected_mean=round(projected_mean, 3),
        projected_median=round(projected_mean, 3),
        prob_over=round(prob_over, 4),
        prob_under=round(prob_under, 4),
        fair_line=round(projected_mean, 3),
        confidence=confidence,
        label=label,
        side=side,
        quick_reason=quick_reason,
        drivers=drivers,
        risks=risks,
        inputs_hash=inputs_hash,
        model_version=FALLBACK_MODEL_VERSION,
        probability_more=round(prob_over, 4),
        probability_less=round(prob_under, 4),
        missing_data=missing,
        evidence=evidence,
    )


def project_prop(snapshot: dict, context: dict[str, Any] | None = None) -> ProjectionResult:
    history = _project_with_history(snapshot, context=context)
    if history is not None:
        return history
    return _fallback_projection(snapshot, context=context)


def distribution_stub(mean: float, line: float, prop_type: str) -> dict:
    stat_key = prop_type_to_stat_key(prop_type)
    spread = max(1.0, math.sqrt(max(abs(mean), abs(line), 1.0)))
    if is_noisy_stat(stat_key):
        spread *= 1.4
    return {
        "kind": "normal_proxy",
        "mean": mean,
        "stdev_proxy": round(spread, 3),
        "note": "v0.2 distribution proxy based on historical samples when available.",
    }
