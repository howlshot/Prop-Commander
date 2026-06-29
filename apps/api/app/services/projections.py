from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

from ..markets import NOISY_MARKETS


MODEL_VERSION = "v0_market_minutes_proxy"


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


def project_prop(snapshot: dict) -> ProjectionResult:
    line = float(snapshot["line_value"])
    prop_type = snapshot["prop_type"]
    over_price = snapshot.get("over_price")
    under_price = snapshot.get("under_price")
    prob_over, prob_under = no_vig_probabilities(over_price, under_price)
    selected_side = "MORE" if prob_over >= prob_under else "LESS"
    selected_prob = max(prob_over, prob_under)
    edge = abs(selected_prob - 0.5)
    noisy = prop_type in NOISY_MARKETS

    direction = 1 if selected_side == "MORE" else -1
    volatility_scale = 1.0 if not noisy else 0.65
    projected_mean = max(0.0, line + direction * edge * 2.4 * volatility_scale)
    projected_median = projected_mean
    fair_line = projected_mean

    confidence = int(round(52 + edge * 220))
    if noisy:
        confidence -= 12
    if over_price is None or under_price is None:
        confidence -= 8
    confidence = max(25, min(82, confidence))

    risks = []
    drivers = []
    if noisy:
        risks.append("High-volatility market; v0 requires a stronger edge.")
    if over_price is None or under_price is None:
        risks.append("One side of the market is missing, so probability is less stable.")
    if edge < 0.035:
        risks.append("Market-implied edge is thin.")
    else:
        drivers.append("Market price implies a modest side preference.")
    drivers.append("Line and price were snapshotted before projection.")

    if noisy and not risks:
        risks.append("Conservative handling applied for this stat family.")

    label = "PASS"
    if noisy:
        if selected_prob >= 0.60 and confidence >= 70 and not any("missing" in r for r in risks):
            label = "PLAY"
        elif selected_prob >= 0.56 and confidence >= 55:
            label = "LEAN"
    else:
        if selected_prob >= 0.57 and confidence >= 65 and not any("missing" in r for r in risks):
            label = "PLAY"
        elif selected_prob >= 0.54 or 55 <= confidence <= 64:
            label = "LEAN"

    if selected_prob < 0.515 and confidence < 55:
        label = "PASS"
        selected_side = "NONE"

    if label == "PLAY":
        quick_reason = "Meaningful price edge with acceptable v0 confidence."
    elif label == "LEAN":
        quick_reason = "Interesting angle, but not strong enough for a top label."
    else:
        quick_reason = "Projection is close to the line or uncertainty is too high."

    inputs_hash = hashlib.sha256(
        json.dumps(
            {
                "model_version": MODEL_VERSION,
                "prop_type": prop_type,
                "line": line,
                "over_price": over_price,
                "under_price": under_price,
                "bookmaker": snapshot.get("bookmaker"),
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    return ProjectionResult(
        projected_mean=round(projected_mean, 3),
        projected_median=round(projected_median, 3),
        prob_over=round(prob_over, 4),
        prob_under=round(prob_under, 4),
        fair_line=round(fair_line, 3),
        confidence=confidence,
        label=label,
        side=selected_side,
        quick_reason=quick_reason,
        drivers=drivers,
        risks=risks,
        inputs_hash=inputs_hash,
    )


def distribution_stub(mean: float, line: float, prop_type: str) -> dict:
    spread = max(1.0, math.sqrt(max(abs(mean), abs(line), 1.0)))
    if prop_type in NOISY_MARKETS:
        spread *= 1.4
    return {
        "kind": "normal_proxy",
        "mean": mean,
        "stdev_proxy": round(spread, 3),
        "note": "v0 distribution proxy until player historical logs are ingested.",
    }
