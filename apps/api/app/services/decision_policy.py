from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class ReliabilityResult:
    score: int
    label: str
    factors: dict[str, Any]
    warnings: list[str]


@dataclass(frozen=True)
class MarketDecision:
    label: str
    side: str
    model_probability: float | None
    market_probability: float | None
    model_market_edge: float | None
    reliability: ReliabilityResult
    reason: str

    def as_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["reliability"] = asdict(self.reliability)
        return payload


def reliability_from_uncertainty(
    *,
    sample_count: int,
    minutes_confidence: float | None,
    uncertainty_scale: float,
    availability_freshness: str | None,
    context_complete: bool,
    role_matchup_available: bool,
    identity_verified: bool,
) -> ReliabilityResult:
    sample_score = min(25.0, max(0.0, sample_count) * 2.5)
    minutes_score = max(0.0, min(25.0, float(minutes_confidence or 0) * 0.25))
    context_score = 15.0 if context_complete else 5.0
    matchup_score = 10.0 if role_matchup_available else 3.0
    identity_score = 15.0 if identity_verified else 7.0
    availability_score = 10.0 if availability_freshness == "fresh" else 6.0 if availability_freshness == "policy_default" else 0.0
    uncertainty_penalty = max(0.0, float(uncertainty_scale) - 1.0) * 25.0
    score = int(round(max(0.0, min(100.0, sample_score + minutes_score + context_score + matchup_score + identity_score + availability_score - uncertainty_penalty))))
    label = "high" if score >= 80 else "medium" if score >= 60 else "low" if score >= 40 else "blocked"
    warnings: list[str] = []
    if sample_count < 8:
        warnings.append("Fewer than eight prior games are available.")
    if availability_freshness == "policy_default":
        warnings.append("Availability is assumed by policy rather than explicitly confirmed.")
    elif availability_freshness != "fresh":
        warnings.append("Availability is not fresh.")
    if not context_complete:
        warnings.append("Spread/total context is incomplete.")
    if not role_matchup_available:
        warnings.append("Role matchup context is unavailable.")
    if not identity_verified:
        warnings.append("Player identity is not manually/source verified.")
    return ReliabilityResult(
        score=score,
        label=label,
        factors={
            "sample_count": sample_count,
            "sample_score": round(sample_score, 3),
            "minutes_confidence": minutes_confidence,
            "minutes_score": round(minutes_score, 3),
            "uncertainty_scale": round(float(uncertainty_scale), 4),
            "uncertainty_penalty": round(uncertainty_penalty, 3),
            "context_complete": context_complete,
            "role_matchup_available": role_matchup_available,
            "identity_verified": identity_verified,
            "availability_freshness": availability_freshness,
        },
        warnings=warnings,
    )


def market_edge_decision(
    *,
    probability_more: float | None,
    probability_less: float | None,
    market_probability_more: float | None,
    market_probability_less: float | None,
    reliability: ReliabilityResult,
    noisy_market: bool,
) -> MarketDecision:
    if probability_more is None or probability_less is None:
        return MarketDecision("PASS", "NONE", None, None, None, reliability, "Model probability is unavailable.")
    side = "MORE" if probability_more >= probability_less else "LESS"
    model_probability = probability_more if side == "MORE" else probability_less
    market_probability = market_probability_more if side == "MORE" else market_probability_less
    if market_probability is None:
        return MarketDecision("PASS", "NONE", model_probability, None, None, reliability, "No-vig market probability is unavailable.")
    edge = float(model_probability) - float(market_probability)
    if edge <= 0:
        return MarketDecision("PASS", "NONE", model_probability, market_probability, edge, reliability, "Selected side has no positive no-vig edge.")
    if reliability.label == "blocked":
        return MarketDecision("PASS", "NONE", model_probability, market_probability, edge, reliability, "Data reliability is blocked.")
    play_edge = 0.07 if noisy_market else 0.05
    lean_edge = 0.04 if noisy_market else 0.025
    if edge >= play_edge and reliability.score >= 70:
        return MarketDecision("PLAY", side, model_probability, market_probability, edge, reliability, "Positive no-vig edge clears the reliability-aware play policy.")
    if edge >= lean_edge and reliability.score >= 55:
        return MarketDecision("LEAN", side, model_probability, market_probability, edge, reliability, "Positive no-vig edge clears the reliability-aware lean policy.")
    return MarketDecision("PASS", "NONE", model_probability, market_probability, edge, reliability, "Edge or reliability is below the action policy.")
