from __future__ import annotations

from typing import Any

from .projections import american_to_implied_probability
from .stat_math import is_noisy_stat, prop_type_to_stat_key


def _round(value: float | None, digits: int = 4) -> float | None:
    return round(value, digits) if value is not None else None


def _side(value: str | None) -> str | None:
    normalized = str(value or "").upper()
    if normalized in {"MORE", "OVER"}:
        return "MORE"
    if normalized in {"LESS", "UNDER"}:
        return "LESS"
    return None


def _edge_strength(edge: float | None, prop_type: str | None) -> str:
    if edge is None or edge < 0.02:
        return "none"
    thresholds = (0.04, 0.07, 0.10) if is_noisy_stat(prop_type_to_stat_key(str(prop_type or ""))) else (0.02, 0.05, 0.08)
    if edge < thresholds[1]:
        return "small"
    if edge < thresholds[2]:
        return "moderate"
    return "strong"


def market_probabilities(over_price: int | None, under_price: int | None) -> dict[str, Any]:
    implied_over = american_to_implied_probability(over_price)
    implied_under = american_to_implied_probability(under_price)
    quality = "unavailable"
    no_vig_over = None
    no_vig_under = None
    if implied_over is not None and implied_under is not None:
        total = implied_over + implied_under
        if total > 0:
            no_vig_over = implied_over / total
            no_vig_under = implied_under / total
            quality = "complete"
    elif implied_over is not None:
        no_vig_over = implied_over
        no_vig_under = None
        quality = "partial"
    elif implied_under is not None:
        no_vig_over = None
        no_vig_under = implied_under
        quality = "partial"
    return {
        "over_price": over_price,
        "under_price": under_price,
        "implied_over_probability": _round(implied_over),
        "implied_under_probability": _round(implied_under),
        "no_vig_over_probability": _round(no_vig_over),
        "no_vig_under_probability": _round(no_vig_under),
        "market_quality": quality,
    }


def calculate_market_vs_model(market: dict[str, Any], projection: dict[str, Any]) -> dict[str, Any]:
    prop_type = str(market.get("prop_type") or "")
    line_value = market.get("line_value")
    projected_mean = projection.get("projected_mean")
    prob_more = projection.get("probability_more")
    if prob_more is None:
        prob_more = projection.get("prob_more")
    prob_less = projection.get("probability_less")
    if prob_less is None:
        prob_less = projection.get("prob_less")
    try:
        line = float(line_value) if line_value is not None else None
    except (TypeError, ValueError):
        line = None
    try:
        mean = float(projected_mean) if projected_mean is not None else None
    except (TypeError, ValueError):
        mean = None
    try:
        model_more = float(prob_more) if prob_more is not None else None
    except (TypeError, ValueError):
        model_more = None
    try:
        model_less = float(prob_less) if prob_less is not None else None
    except (TypeError, ValueError):
        model_less = None

    market_probs = market_probabilities(market.get("over_price"), market.get("under_price"))
    selected_side = _side(projection.get("side") or projection.get("recommended_side"))
    if selected_side is None and model_more is not None and model_less is not None:
        selected_side = "MORE" if model_more >= model_less else "LESS"

    model_probability = model_more if selected_side == "MORE" else model_less if selected_side == "LESS" else None
    market_probability = (
        market_probs["no_vig_over_probability"]
        if selected_side == "MORE"
        else market_probs["no_vig_under_probability"]
        if selected_side == "LESS"
        else None
    )
    raw_edge = None
    if model_probability is not None and market_probability is not None:
        raw_edge = float(model_probability) - float(market_probability)

    line_edge = None
    if mean is not None and line is not None:
        if selected_side == "LESS":
            line_edge = line - mean
        elif selected_side == "MORE":
            line_edge = mean - line
        else:
            line_edge = abs(mean - line)

    edge_direction = "none"
    if selected_side == "MORE":
        edge_direction = "more"
    elif selected_side == "LESS":
        edge_direction = "less"
    return {
        **market_probs,
        "model_probability_more": _round(model_more),
        "model_probability_less": _round(model_less),
        "model_probability": _round(model_probability),
        "market_probability": _round(market_probability),
        "market_baseline_probability": _round(market_probability),
        "raw_probability_edge": _round(raw_edge),
        "edge_percentage_points": _round(raw_edge * 100 if raw_edge is not None else None, 2),
        "line_edge": _round(line_edge, 3),
        "projected_mean": _round(mean, 3),
        "line_value": line,
        "fair_line": projection.get("fair_line"),
        "model_side": selected_side,
        "edge_direction": edge_direction,
        "edge_strength": _edge_strength(abs(raw_edge) if raw_edge is not None else None, prop_type),
        "warnings": [] if market_probs["market_quality"] == "complete" else ["Market probability is partial or unavailable."],
    }
