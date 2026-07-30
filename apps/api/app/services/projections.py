from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from statistics import mean, pstdev
from typing import Any

from ..db import connect
from .calibration import calibrate_recommendation
from .context_adjustment_profiles import active_context_adjustments
from .probability_calibration import calibrated_probability
from .player_splits import player_logs, player_splits
from .stat_math import FANTASY_SCORING_NOTE, is_noisy_stat, prop_type_to_stat_key, safe_float, stat_value


PLAYER_MODEL_VERSION = "player_history_v3"
PLAYER_MODEL_V3_1_VERSION = "player_history_v3_1"
# Shadow only. Moves the teammate-absence effect out of the mean and into minutes,
# where it physically operates, and sizes it from box-score history instead of the
# flat percentage v3 applies.
PLAYER_MODEL_V3_6_VERSION = "player_history_v3_6"
PLAYER_MODEL_V2_VERSION = "player_history_v2"
PLAYER_MODEL_V1_VERSION = "player_history_v1"
FALLBACK_MODEL_VERSION = "fallback_market_proxy_v0"
MODEL_VERSION = FALLBACK_MODEL_VERSION

COMPONENT_STATS = ("points", "rebounds", "assists")
COMBO_COMPONENTS = {
    "pra": ("points", "rebounds", "assists"),
    "pr": ("points", "rebounds"),
    "pa": ("points", "assists"),
    "ra": ("rebounds", "assists"),
}
EMPIRICAL_PROBABILITY_PRIOR_WEIGHT = 20.0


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
    raw_probability_more: float | None = None
    raw_probability_less: float | None = None
    empirical_probability_more: float | None = None
    empirical_probability_less: float | None = None
    calibrated_probability_more: float | None = None
    calibrated_probability_less: float | None = None
    probability_calibration_profile_id: int | None = None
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


def _prob_more(
    mean: float,
    line: float,
    logs: list[dict[str, Any]],
    stat_key: str,
    noisy: bool,
    uncertainty_scale: float = 1.0,
) -> float:
    values = [stat_value(log, stat_key) for log in logs[:10]]
    if len(values) > 1:
        stdev = max(0.75, pstdev(values))
    else:
        stdev = max(1.0, math.sqrt(max(abs(mean), 1.0)))
    if noisy:
        stdev *= 1.35
    stdev *= max(0.75, uncertainty_scale)
    return max(0.01, min(0.99, 1.0 - _normal_cdf((line - mean) / stdev)))


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _avg(values: list[float]) -> float | None:
    clean = [value for value in values if value is not None]
    return mean(clean) if clean else None


def _minutes_projection_v2(
    logs: list[dict[str, Any]],
    minutes: dict[str, Any],
    context: dict[str, Any] | None,
    *,
    deterministic_blowout: bool = True,
) -> dict[str, Any]:
    projected = _weighted_average(
        [
            (minutes.get("season_avg"), 0.25),
            (minutes.get("last_10_avg"), 0.30),
            (minutes.get("last_5_avg"), 0.25),
            (minutes.get("last_3_avg"), 0.15),
            (minutes.get("last_game"), 0.05),
        ]
    )
    values = [safe_float(log.get("minutes")) for log in logs[:10] if log.get("minutes") is not None]
    volatility = float(minutes.get("volatility") or (pstdev(values) if len(values) > 1 else 0.0))
    volatility_score = int(round(_clamp((volatility / 8.0) * 100, 0, 100)))
    last_game = minutes.get("last_game")
    last5 = minutes.get("last_5_avg")
    trend = None
    warnings: list[str] = []
    adjustments: list[dict[str, Any]] = []
    if len(values) >= 3:
        trend = round(values[0] - _avg(values[:5]) if _avg(values[:5]) is not None else 0.0, 3)
    if last_game is not None and last5 is not None and abs(float(last_game) - float(last5)) > max(6.0, volatility * 1.5):
        warnings.append("Last-game minutes look like an outlier; v2 limits last-game weight.")
    minutes_floor = max(0.0, min(values) - 2.0) if values else None
    minutes_ceiling = max(values) + 2.0 if values else None
    if projected is not None and minutes_floor is not None and minutes_ceiling is not None:
        projected = _clamp(projected, minutes_floor, minutes_ceiling)

    game = (context or {}).get("game_context") or {}
    spread = game.get("spread")
    if deterministic_blowout and projected is not None and spread is not None and abs(float(spread)) >= 10 and projected >= 26:
        pct = -0.06 if abs(float(spread)) >= 14 else -0.03
        before = projected
        projected = projected * (1 + pct)
        adjustments.append({"type": "blowout_minutes", "percent": pct, "before": round(before, 3), "after": round(projected, 3)})

    teammate = (context or {}).get("teammate_context") or {}
    if teammate.get("questionable_teammates"):
        warnings.append("Impact teammate status is unresolved; minutes confidence is reduced.")
    if teammate.get("out_teammates"):
        adjustments.append({"type": "teammate_out_role_context", "percent": 0.0, "note": "Confirmed teammate absence is handled in bounded mean adjustments."})

    confidence = 90 - int(volatility_score * 0.35)
    if teammate.get("questionable_teammates"):
        confidence -= 8
    if warnings:
        confidence -= min(12, 4 * len(warnings))
    return {
        "projected": projected,
        "season_avg": minutes.get("season_avg"),
        "last_game": minutes.get("last_game"),
        "last_3_avg": minutes.get("last_3_avg"),
        "last_5_avg": minutes.get("last_5_avg"),
        "last_10_avg": minutes.get("last_10_avg"),
        "volatility": volatility,
        "volatility_score": volatility_score,
        "minutes_floor": round(minutes_floor, 3) if minutes_floor is not None else None,
        "minutes_ceiling": round(minutes_ceiling, 3) if minutes_ceiling is not None else None,
        "minutes_confidence": max(20, min(95, confidence)),
        "recent_trend": trend,
        "adjustments": adjustments,
        "warnings": warnings,
    }


def _minutes_projection_v3(
    logs: list[dict[str, Any]],
    minutes: dict[str, Any],
    context: dict[str, Any] | None,
    *,
    deterministic_blowout: bool = True,
) -> dict[str, Any]:
    result = _minutes_projection_v2(logs, minutes, context, deterministic_blowout=deterministic_blowout)
    baseline = result.get("projected")
    recent = [safe_float(log.get("minutes")) for log in logs[:3] if log.get("minutes") is not None]
    prior = [safe_float(log.get("minutes")) for log in logs[3:8] if log.get("minutes") is not None]
    recent_starts = [bool(log.get("started")) for log in logs[:3]]
    prior_starts = [bool(log.get("started")) for log in logs[3:8]]
    regime = {
        "detected": False,
        "confirmed": False,
        "direction": None,
        "recent_average": round(mean(recent), 3) if recent else None,
        "prior_average": round(mean(prior), 3) if prior else None,
        "difference": None,
        "start_rate_change": None,
        "adjustment": 0.0,
        "reason": "At least eight logs are required for minutes regime detection.",
    }
    if len(logs) >= 8 and len(recent) == 3 and len(prior) == 5:
        difference = mean(recent) - mean(prior)
        recent_start_rate = sum(recent_starts) / len(recent_starts)
        prior_start_rate = sum(prior_starts) / len(prior_starts)
        start_rate_change = recent_start_rate - prior_start_rate
        direction_consistent = (
            difference >= 5 and sum(1 for value in recent if value >= mean(prior) + 3) >= 2
        ) or (
            difference <= -5 and sum(1 for value in recent if value <= mean(prior) - 3) >= 2
        )
        starts_consistent = abs(start_rate_change) >= 0.4 or recent_start_rate in {0.0, 1.0}
        detected = abs(difference) >= 5
        confirmed = detected and direction_consistent and starts_consistent
        adjustment = _clamp(difference * 0.35, -4.0, 4.0) if confirmed else 0.0
        regime.update(
            {
                "detected": detected,
                "confirmed": confirmed,
                "direction": "up" if difference > 0 else "down" if difference < 0 else None,
                "difference": round(difference, 3),
                "start_rate_change": round(start_rate_change, 3),
                "adjustment": round(adjustment, 3),
                "reason": (
                    "Recent minutes and starting pattern confirm a rotation change."
                    if confirmed
                    else "Recent minutes changed, but the starting/rotation pattern is not consistent enough to move the mean."
                    if detected
                    else "Recent minutes remain within the established rotation range."
                ),
            }
        )
        if confirmed and baseline is not None:
            result["projected_before_regime"] = baseline
            result["projected"] = _clamp(
                float(baseline) + adjustment,
                float(result.get("minutes_floor") or 0.0),
                float(result.get("minutes_ceiling") or 48.0),
            )
            result["adjustments"] = [
                *(result.get("adjustments") or []),
                {
                    "type": "minutes_regime",
                    "minutes": round(adjustment, 3),
                    "before": round(float(baseline), 3),
                    "after": round(float(result["projected"]), 3),
                },
            ]
        elif detected:
            result["minutes_confidence"] = max(20, int(result.get("minutes_confidence") or 75) - 8)
            result["warnings"] = [
                *(result.get("warnings") or []),
                "Recent minutes suggest an unconfirmed rotation change; uncertainty is increased.",
            ]
    result["regime"] = regime
    return result


def _minutes_scenarios(minutes_projection: dict[str, Any], context: dict[str, Any] | None) -> dict[str, Any]:
    normal = float(minutes_projection.get("projected") or 0.0)
    spread = ((context or {}).get("game_context") or {}).get("spread")
    weight = 0.0
    reduction = 0.0
    if spread is not None and normal >= 26:
        absolute = abs(float(spread))
        if absolute >= 16:
            weight, reduction = 0.25, 7.0
        elif absolute >= 12:
            weight, reduction = 0.18, 5.0
        elif absolute >= 8:
            weight, reduction = 0.10, 3.0
    floor = float(minutes_projection.get("minutes_floor") or 0.0)
    blowout = max(floor, normal - reduction) if weight else normal
    expected = (1.0 - weight) * normal + weight * blowout
    return {
        "active": weight > 0,
        "spread": float(spread) if spread is not None else None,
        "normal_rotation": {"weight": round(1.0 - weight, 3), "minutes": round(normal, 3)},
        "blowout_rotation": {"weight": round(weight, 3), "minutes": round(blowout, 3), "reduction": round(reduction, 3)},
        "expected_minutes": round(expected, 3),
        "method": "deterministic_two_scenario_mixture" if weight else "single_normal_rotation",
    }


def _hybrid_empirical_probability(
    mean_value: float,
    line: float,
    logs: list[dict[str, Any]],
    stat_key: str,
    analytical_more: float,
) -> dict[str, Any]:
    values = [float(stat_value(log, stat_key)) for log in logs[:20]]
    if len(values) < 8:
        return {
            "probability_more": analytical_more,
            "probability_less": 1.0 - analytical_more,
            "sample_size": len(values),
            "active": False,
            "method": "analytical_fallback",
            "warning": "At least eight logs are required for empirical probability blending.",
        }
    observed_mean = mean(values)
    residual_more = sum(1 for value in values if mean_value + (value - observed_mean) > line)
    empirical_more = residual_more / len(values)
    blended_more = (
        residual_more + EMPIRICAL_PROBABILITY_PRIOR_WEIGHT * analytical_more
    ) / (len(values) + EMPIRICAL_PROBABILITY_PRIOR_WEIGHT)
    return {
        "probability_more": max(0.01, min(0.99, blended_more)),
        "probability_less": max(0.01, min(0.99, 1.0 - blended_more)),
        "empirical_more": round(empirical_more, 6),
        "sample_size": len(values),
        "active": True,
        "method": "centered_empirical_with_analytical_prior",
        "prior_weight": int(EMPIRICAL_PROBABILITY_PRIOR_WEIGHT),
        "warning": None,
    }


def _split_rate(splits: dict[str, Any], key: str, window: str) -> float | None:
    block = (splits.get("stats") or {}).get(key) or {}
    value = (block.get(window) or {}).get("per_minute")
    return float(value) if value is not None else None


def _project_rate_v2(splits: dict[str, Any], stat_key: str, noisy: bool) -> dict[str, Any]:
    if noisy:
        parts = [(_split_rate(splits, stat_key, "season"), 0.55), (_split_rate(splits, stat_key, "last10"), 0.30), (_split_rate(splits, stat_key, "last5"), 0.15)]
    else:
        parts = [(_split_rate(splits, stat_key, "season"), 0.35), (_split_rate(splits, stat_key, "last10"), 0.35), (_split_rate(splits, stat_key, "last5"), 0.20), (_split_rate(splits, stat_key, "last3"), 0.10)]
    return {
        "stat_key": stat_key,
        "projected_per_minute": _weighted_average(parts),
        "season_per_minute": _split_rate(splits, stat_key, "season"),
        "last_10_per_minute": _split_rate(splits, stat_key, "last10"),
        "last_5_per_minute": _split_rate(splits, stat_key, "last5"),
        "last_3_per_minute": _split_rate(splits, stat_key, "last3"),
    }


def _three_projection_v2(logs: list[dict[str, Any]], splits: dict[str, Any], projected_minutes: float) -> dict[str, Any]:
    attempts_rate = _project_rate_v2(splits, "three_pointers_attempted", noisy=False)
    made = sum(safe_float(log.get("three_pointers_made")) for log in logs[:20])
    attempts = sum(safe_float(log.get("three_pointers_attempted")) for log in logs[:20])
    make_rate = (made / attempts) if attempts > 0 else None
    attempts_mean = projected_minutes * float(attempts_rate.get("projected_per_minute") or 0.0)
    mean_value = attempts_mean * (make_rate if make_rate is not None else 0.34)
    return {
        "kind": "three_attempts_make_rate",
        "components": {
            "three_point_attempts": round(attempts_mean, 3),
            "make_rate": round(make_rate, 4) if make_rate is not None else None,
        },
        "mean": mean_value,
        "projected_per_minute": (mean_value / projected_minutes) if projected_minutes > 0 else None,
    }


def _component_projection_v2(prop_type: str, stat_key: str, logs: list[dict[str, Any]], splits: dict[str, Any], projected_minutes: float) -> dict[str, Any] | None:
    if stat_key == "three_pointers_made":
        return _three_projection_v2(logs, splits, projected_minutes)
    if stat_key in COMBO_COMPONENTS:
        components: dict[str, Any] = {}
        total = 0.0
        for key in COMBO_COMPONENTS[stat_key]:
            rate = _project_rate_v2(splits, key, noisy=False)
            value = projected_minutes * float(rate.get("projected_per_minute") or 0.0)
            components[key] = {"mean": round(value, 3), **rate}
            total += value
        return {"kind": "component_sum", "components": components, "mean": total, "projected_per_minute": total / projected_minutes if projected_minutes > 0 else None}
    if stat_key == "fantasy_points":
        components = {}
        total = 0.0
        weights = {"points": 1.0, "rebounds": 1.2, "assists": 1.5, "steals": 3.0, "blocks": 3.0, "turnovers": -1.0}
        for key, weight in weights.items():
            rate = _project_rate_v2(splits, key, noisy=is_noisy_stat(key))
            value = projected_minutes * float(rate.get("projected_per_minute") or 0.0)
            components[key] = {"mean": round(value, 3), "weight": weight, **rate}
            total += value * weight
        return {"kind": "fantasy_component_sum", "components": components, "mean": total, "projected_per_minute": total / projected_minutes if projected_minutes > 0 else None}
    rate = _project_rate_v2(splits, stat_key, noisy=is_noisy_stat(stat_key))
    if rate.get("projected_per_minute") is None:
        return None
    return {"kind": "single_stat_rate", "components": {stat_key: rate}, "mean": projected_minutes * float(rate["projected_per_minute"]), "projected_per_minute": rate["projected_per_minute"]}


def _bounded_mean_adjustments(
    projected_mean: float,
    prop_type: str,
    stat_key: str,
    context: dict[str, Any] | None,
    model_version: str,
) -> tuple[float, list[dict[str, Any]], list[str]]:
    if not context:
        return projected_mean, [], []
    adjustments: list[dict[str, Any]] = []
    warnings: list[str] = []
    adjusted = projected_mean

    def apply_adjustment(kind: str, pct: float, reason: str) -> None:
        nonlocal adjusted
        pct = _clamp(pct, -0.06, 0.06)
        before = adjusted
        adjusted = max(0.0, adjusted * (1 + pct))
        adjustments.append({"type": kind, "percent": round(pct, 4), "before": round(before, 3), "after": round(adjusted, 3), "reason": reason})

    if model_version == PLAYER_MODEL_V3_1_VERSION:
        for profile in active_context_adjustments(PLAYER_MODEL_VERSION, prop_type, context):
            apply_adjustment(
                f"learned_{profile['factor']}",
                float(profile["adjustment_percent"]),
                f"Learned {profile['factor']}={profile['segment']} residual adjustment from {profile['sample_count']} samples.",
            )
        teammate = context.get("teammate_context") or {}
        if teammate.get("out_teammates") and stat_key in {"points", "assists", "pra", "pa", "pr", "ra", "fantasy_points"}:
            apply_adjustment("confirmed_teammate_out", 0.02, "Confirmed impact teammate absence adds a bounded role adjustment.")
        elif teammate.get("questionable_teammates"):
            warnings.append("Unresolved impact teammate status increases uncertainty but does not change mean.")
        if not adjustments:
            warnings.append("Context adjustment profiles are shadow-only or below activation thresholds; context changes uncertainty only.")
        return adjusted, adjustments, warnings

    role = context.get("role_matchup_context") or {}
    sample = int((role.get("allowance") or {}).get("season_sample_size") or 0)
    if sample >= 8 and role.get("rating") in {"favorable", "tough"}:
        apply_adjustment(
            "role_matchup",
            0.04 if role.get("rating") == "favorable" else -0.04,
            role.get("fact") or f"Role matchup is {role.get('rating')}.",
        )
    elif role.get("rating") in {"favorable", "tough"}:
        warnings.append("Role matchup sample is too small for a mean adjustment.")

    game = context.get("game_context") or {}
    implied = game.get("team_implied_total")
    if implied is not None and stat_key in {"points", "pra", "pr", "pa", "fantasy_points"}:
        if float(implied) >= 84:
            apply_adjustment("game_environment", 0.03, "Team implied total is elevated.")
        elif float(implied) <= 76:
            apply_adjustment("game_environment", -0.03, "Team implied total is low.")

    teammate = context.get("teammate_context") or {}
    if teammate.get("out_teammates") and model_version != PLAYER_MODEL_V3_6_VERSION:
        # v3.6 carries teammate absence through projected minutes instead. Applying
        # the mean bump as well would count the same effect twice, and it applies to
        # every stat rather than only the volume-sensitive ones listed here.
        if stat_key in {"points", "assists", "pra", "pa", "pr", "ra", "fantasy_points"}:
            pct = 0.04 if stat_key in {"points", "assists"} else 0.03
            apply_adjustment("teammate_out", pct, "Confirmed impact teammate absence may increase available role volume.")
    if teammate.get("questionable_teammates"):
        warnings.append("Unresolved impact teammate status increases uncertainty but does not change mean.")

    return adjusted, adjustments, warnings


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
    market_probability_for_model = market_more if model_side == "MORE" else market_less
    model_market_edge = selected_prob - market_probability_for_model
    market_side = "MORE" if market_more >= market_less else "LESS"
    model_prob_for_market = probability_more if market_side == "MORE" else probability_less
    severe_missing = len(missing_data) >= 3

    if model_prob_for_market < 0.48 and confidence >= 60:
        return "AVOID", market_side, "Model disagrees with the market-preferred side."
    if severe_missing:
        return "PASS", "NONE", "Too much missing data for an actionable recommendation."
    if model_market_edge <= 0:
        return "PASS", "NONE", "Model probability does not clear the no-vig market probability."

    if noisy:
        if selected_prob >= 0.60 and confidence >= 68:
            return "PLAY", model_side, f"Noisy market clears model thresholds with a {model_market_edge:+.1%} no-vig edge."
        if selected_prob >= 0.56 and confidence >= 58:
            return "LEAN", model_side, f"Noisy market has a {model_market_edge:+.1%} no-vig edge but needs caution."
    else:
        if selected_prob >= 0.57 and confidence >= 65:
            return "PLAY", model_side, f"Player-history projection shows a {model_market_edge:+.1%} no-vig edge."
        if selected_prob >= 0.54 and confidence >= 55:
            return "LEAN", model_side, f"Player-history projection shows a modest {model_market_edge:+.1%} no-vig edge."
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


def _recent_logs_for_player(player_id: int, as_of: str | None = None) -> list[dict[str, Any]]:
    return player_logs(player_id, limit=20, as_of=as_of)


def _project_with_history(
    snapshot: dict,
    context: dict[str, Any] | None = None,
    model_version: str = PLAYER_MODEL_VERSION,
) -> ProjectionResult | None:
    if not snapshot.get("player_id"):
        return None
    player_id = int(snapshot["player_id"])
    provenance = (context or {}).get("projection_provenance") or {}
    as_of = provenance.get("feature_cutoff") or provenance.get("as_of")
    logs = _recent_logs_for_player(player_id, as_of=as_of)
    if not logs:
        return None

    prop_type = snapshot["prop_type"]
    stat_key = prop_type_to_stat_key(prop_type)
    line = float(snapshot["line_value"])
    splits = player_splits(player_id, as_of=as_of)
    stat_splits = splits["stats"].get(stat_key)
    if not stat_splits and stat_key not in COMBO_COMPONENTS and stat_key != "fantasy_points":
        return None

    minutes = splits["minutes"]
    history_v3 = model_version in {PLAYER_MODEL_VERSION, PLAYER_MODEL_V3_1_VERSION, PLAYER_MODEL_V3_6_VERSION}
    minutes_projection = (
        _minutes_projection_v3(logs, minutes, context, deterministic_blowout=model_version != PLAYER_MODEL_V3_1_VERSION)
        if history_v3
        else _minutes_projection_v2(logs, minutes, context)
    )
    minutes_scenarios = _minutes_scenarios(minutes_projection, context) if model_version == PLAYER_MODEL_V3_1_VERSION else {
        "active": False,
        "normal_rotation": {"weight": 1.0, "minutes": minutes_projection.get("projected")},
        "blowout_rotation": {"weight": 0.0, "minutes": minutes_projection.get("projected"), "reduction": 0.0},
        "expected_minutes": minutes_projection.get("projected"),
        "method": "legacy_single_projection",
    }
    projected_minutes = minutes_scenarios.get("expected_minutes")
    absence_context: dict[str, Any] = {}
    if model_version == PLAYER_MODEL_V3_6_VERSION and projected_minutes is not None and snapshot.get("game_id"):
        from .minutes_absence import team_absence_context

        absence_context = team_absence_context(player_id, int(snapshot["game_id"]), as_of=as_of)
        delta = float(absence_context.get("minutes_delta") or 0.0)
        if delta:
            before = float(projected_minutes)
            # Deliberately applied on top of minutes_ceiling. That ceiling is the
            # player's observed rotation range, but with teammates out they can
            # legitimately play more than they ever have; clamping to it would
            # discard the whole effect exactly when it is largest.
            projected_minutes = min(48.0, before + delta)
            absence_context["minutes_before"] = round(before, 3)
            absence_context["minutes_after"] = round(float(projected_minutes), 3)
    noisy = is_noisy_stat(stat_key)
    rate_projection = _project_rate_v2(splits, stat_key, noisy) if stat_splits else {}
    season_rate = rate_projection.get("season_per_minute")
    last5_rate = rate_projection.get("last_5_per_minute")
    last10_rate = rate_projection.get("last_10_per_minute")

    missing_data: list[str] = []
    if len(logs) < 3:
        missing_data.append("Fewer than 3 player game logs are available.")
    if len(logs) < 5:
        missing_data.append("Last 5 sample is incomplete.")
    if projected_minutes is None:
        missing_data.append("Projected minutes could not be calculated.")
    if projected_minutes is None:
        return None

    component_projection = _component_projection_v2(prop_type, stat_key, logs, splits, float(projected_minutes))
    if component_projection is None:
        missing_data.append(f"Projected {stat_key} components could not be calculated.")
        return None

    projected_rate = component_projection.get("projected_per_minute")
    projected_mean = max(0.0, float(component_projection["mean"]))
    if stat_key in {"double_double", "triple_double"}:
        event_rate = stat_splits["season"].get("average") or 0
        projected_mean = max(0.0, min(1.0, event_rate))
        missing_data.append("Milestone projection is a limited v0.2 event-rate proxy.")

    scenario_components: dict[str, Any] = {}
    if model_version == PLAYER_MODEL_V3_1_VERSION and minutes_scenarios.get("active"):
        normal_component = _component_projection_v2(prop_type, stat_key, logs, splits, float(minutes_scenarios["normal_rotation"]["minutes"]))
        blowout_component = _component_projection_v2(prop_type, stat_key, logs, splits, float(minutes_scenarios["blowout_rotation"]["minutes"]))
        if normal_component and blowout_component:
            scenario_components = {"normal_rotation": normal_component, "blowout_rotation": blowout_component}
            projected_mean = (
                float(minutes_scenarios["normal_rotation"]["weight"]) * float(normal_component["mean"])
                + float(minutes_scenarios["blowout_rotation"]["weight"]) * float(blowout_component["mean"])
            )
            component_projection = {**component_projection, "kind": f"{component_projection.get('kind')}_scenario_mixture", "mean": projected_mean, "scenarios": scenario_components}

    unadjusted_mean = projected_mean
    adjusted_mean, mean_adjustments, mean_adjustment_warnings = _bounded_mean_adjustments(
        projected_mean,
        prop_type,
        stat_key,
        context,
        model_version,
    )
    for warning in mean_adjustment_warnings:
        if warning.startswith("Context adjustment profiles are shadow-only"):
            continue
        if warning not in missing_data:
            missing_data.append(warning)
    projected_mean = adjusted_mean

    uncertainty_scale = 1.0
    uncertainty_scale += float(minutes_projection.get("volatility_score") or 0) / 180.0
    if int(minutes_projection.get("minutes_confidence") or 75) < 65:
        uncertainty_scale += 0.12
    if noisy:
        uncertainty_scale += 0.10
    if mean_adjustment_warnings:
        uncertainty_scale += 0.08
    uncertainty_scale = min(1.85, max(0.9, uncertainty_scale))

    if scenario_components:
        adjustment_ratio = projected_mean / unadjusted_mean if unadjusted_mean else 1.0
        normal_probability = _prob_more(float(scenario_components["normal_rotation"]["mean"]) * adjustment_ratio, line, logs, stat_key, noisy, uncertainty_scale=uncertainty_scale)
        blowout_probability = _prob_more(float(scenario_components["blowout_rotation"]["mean"]) * adjustment_ratio, line, logs, stat_key, noisy, uncertainty_scale=uncertainty_scale)
        raw_probability_more = (
            float(minutes_scenarios["normal_rotation"]["weight"]) * normal_probability
            + float(minutes_scenarios["blowout_rotation"]["weight"]) * blowout_probability
        )
    else:
        raw_probability_more = _prob_more(projected_mean, line, logs, stat_key, noisy, uncertainty_scale=uncertainty_scale)
    raw_probability_less = 1.0 - raw_probability_more
    empirical = (
        _hybrid_empirical_probability(projected_mean, line, logs, stat_key, raw_probability_more)
        if history_v3
        else {
            "probability_more": raw_probability_more,
            "probability_less": raw_probability_less,
            "sample_size": len(logs),
            "active": False,
            "method": "player_history_v2_analytical",
            "warning": None,
        }
    )
    empirical_probability_more = float(empirical["probability_more"])
    empirical_probability_less = float(empirical["probability_less"])
    selected_side = "MORE" if empirical_probability_more >= empirical_probability_less else "LESS"
    selected_probability = empirical_probability_more if selected_side == "MORE" else empirical_probability_less
    profile = (
        calibrated_probability(model_version, prop_type, selected_side, selected_probability, as_of=as_of)
        if history_v3
        else {
            "probability": selected_probability,
            "profile_id": None,
            "scope_key": None,
            "sample_count": 0,
            "active": False,
            "warning": "Shadow v2 projection does not apply v3 calibration profiles.",
        }
    )
    calibrated_selected = float(profile["probability"])
    if selected_side == "MORE":
        probability_more = calibrated_selected
        probability_less = 1.0 - calibrated_selected
    else:
        probability_less = calibrated_selected
        probability_more = 1.0 - calibrated_selected

    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    edge = abs(max(probability_more, probability_less) - 0.5)
    confidence = int(round(50 + edge * 180 + min(len(logs), 10) * 2))
    confidence = int(round(confidence * (0.78 + (int(minutes_projection.get("minutes_confidence") or 75) / 100) * 0.22)))
    confidence -= int(round((uncertainty_scale - 1.0) * 18))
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
        f"Projected minutes {model_version}: {projected_minutes:.1f} (confidence {minutes_projection.get('minutes_confidence')}).",
        f"Component projection {model_version}: {component_projection.get('kind')}.",
        "Projection uses player logs, component rates, and bounded context adjustments.",
    ]
    if projected_rate is not None:
        drivers.append(f"Projected {stat_key} rate: {float(projected_rate):.4f} per minute.")
    for adjustment in mean_adjustments:
        drivers.append(f"Mean adjustment {adjustment.get('type')}: {adjustment.get('percent'):+.1%}.")
    risks = []
    if noisy:
        risks.append("High-volatility prop type uses stricter thresholds.")
    if minutes_projection.get("volatility_score", 0) >= 65:
        risks.append("Projected minutes are volatile.")
    for warning in minutes_projection.get("warnings") or []:
        risks.append(warning)
    if missing_data:
        risks.extend(missing_data)

    evidence = {
        "model_version": model_version,
        "projection_provenance": provenance,
        "minutes": {
            "projected": round(projected_minutes, 3),
            "season_avg": minutes.get("season_avg"),
            "last_5_avg": minutes.get("last_5_avg"),
            "last_10_avg": minutes.get("last_10_avg"),
            "volatility": minutes.get("volatility"),
        },
        "minutes_projection": minutes_projection,
        "minutes_scenarios": minutes_scenarios,
        "minutes_absence": absence_context or None,
        "rates": {
            "season_per_min": season_rate,
            "last_5_per_min": last5_rate,
            "last_10_per_min": last10_rate,
            "projected_per_min": round(float(projected_rate), 6) if projected_rate is not None else None,
            "stat_key": stat_key,
        },
        "component_projection": component_projection,
        "role_usage_context": {
            "player_role": ((context or {}).get("role_matchup_context") or {}).get("player_role"),
            "teammate_notes": ((context or {}).get("teammate_context") or {}).get("notes") or [],
        },
        "mean_adjustments": mean_adjustments,
        "uncertainty": {
            "scale": round(uncertainty_scale, 3),
            "minutes_confidence": minutes_projection.get("minutes_confidence"),
            "minutes_volatility_score": minutes_projection.get("volatility_score"),
            "stat_family_noisy": noisy,
        },
        "probability_model": {
            "analytical_more": round(raw_probability_more, 6),
            "analytical_less": round(raw_probability_less, 6),
            "empirical_hybrid_more": round(empirical_probability_more, 6),
            "empirical_hybrid_less": round(empirical_probability_less, 6),
            "calibrated_more": round(probability_more, 6),
            "calibrated_less": round(probability_less, 6),
            "empirical": empirical,
            "calibration": profile,
        },
        "projection_diagnostics": {
            "warnings": [*(minutes_projection.get("warnings") or []), *mean_adjustment_warnings],
            "minutes_volatility_score": minutes_projection.get("volatility_score"),
            "component_kind": component_projection.get("kind"),
            "adjustment_count": len(mean_adjustments),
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
        model_version=model_version,
    )
    inputs_hash = hashlib.sha256(
        json.dumps(
            {
                "model_version": model_version,
                "prop_snapshot_id": snapshot.get("id"),
                "player_id": player_id,
                "prop_type": prop_type,
                "line": line,
                "logs": [(log.get("source_game_id"), log.get("updated_at")) for log in logs[:10]],
                "context": evidence.get("context_adjustments"),
                "minutes_projection": evidence.get("minutes_projection"),
                "component_projection": evidence.get("component_projection"),
                "mean_adjustments": evidence.get("mean_adjustments"),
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
        model_version=model_version,
        projected_minutes=round(projected_minutes, 3),
        season_rate=season_rate,
        last5_rate=last5_rate,
        last10_rate=last10_rate,
        probability_more=round(probability_more, 4),
        probability_less=round(probability_less, 4),
        raw_probability_more=round(raw_probability_more, 4),
        raw_probability_less=round(raw_probability_less, 4),
        empirical_probability_more=round(empirical_probability_more, 4),
        empirical_probability_less=round(empirical_probability_less, 4),
        calibrated_probability_more=round(probability_more, 4),
        calibrated_probability_less=round(probability_less, 4),
        probability_calibration_profile_id=profile.get("profile_id"),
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
    risks = ["Fallback projection is lower confidence than player-history models."] + missing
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
    history = _project_with_history(snapshot, context=context, model_version=PLAYER_MODEL_VERSION)
    if history is not None:
        return history
    return _fallback_projection(snapshot, context=context)


def project_prop_v2(snapshot: dict, context: dict[str, Any] | None = None) -> ProjectionResult | None:
    return _project_with_history(snapshot, context=context, model_version=PLAYER_MODEL_V2_VERSION)


def project_prop_v3_1(snapshot: dict, context: dict[str, Any] | None = None) -> ProjectionResult | None:
    return _project_with_history(snapshot, context=context, model_version=PLAYER_MODEL_V3_1_VERSION)


def project_prop_v3_6(snapshot: dict, context: dict[str, Any] | None = None) -> ProjectionResult | None:
    """Shadow: teammate absence expressed through minutes rather than the mean."""
    return _project_with_history(snapshot, context=context, model_version=PLAYER_MODEL_V3_6_VERSION)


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
