from __future__ import annotations

from statistics import mean
from typing import Any


def _num(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _signal(name: str, label: str, direction: str, strength: str, score: int, reason: str, data_points: dict[str, Any] | None = None, warnings: list[str] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "label": label,
        "direction": direction,
        "strength": strength,
        "score": score,
        "reason": reason,
        "data_points": data_points or {},
        "warnings": warnings or [],
    }


def _support_for_side(side: str | None, supports_more: bool) -> str:
    if side == "MORE":
        return "supports_more" if supports_more else "conflicting"
    if side == "LESS":
        return "supports_less" if not supports_more else "conflicting"
    return "neutral"


def _directional_score(direction: str, strength: str) -> int:
    if direction == "conflicting":
        return {"weak": -5, "moderate": -10, "strong": -15}.get(strength, 0)
    if direction.startswith("supports"):
        return {"weak": 4, "moderate": 8, "strong": 12}.get(strength, 0)
    return 0


def build_signals(evidence: dict[str, Any], market_vs_model: dict[str, Any]) -> list[dict[str, Any]]:
    projection = evidence.get("projection") or {}
    minutes = evidence.get("minutes") or {}
    rates = evidence.get("rates") or {}
    logs = evidence.get("recent_logs") or []
    availability = evidence.get("availability") or {}
    teammate = evidence.get("teammate_context") or {}
    opponent = evidence.get("opponent_context") or {}
    role_matchup = evidence.get("role_matchup_context") or {}
    game = evidence.get("game_context") or {}
    readiness = evidence.get("readiness") or {}
    side = market_vs_model.get("model_side")
    signals: list[dict[str, Any]] = []

    projected_minutes = _num(minutes.get("projected"))
    baseline_minutes = _num(minutes.get("season_avg")) or _num(minutes.get("last_10_avg"))
    if projected_minutes is None or baseline_minutes is None:
        signals.append(_signal("minutes", "Minutes", "missing", "none", -8, "Minutes baseline is incomplete.", minutes, ["Projected or baseline minutes missing."]))
    else:
        diff = projected_minutes - baseline_minutes
        if abs(diff) < 1.5:
            signals.append(_signal("minutes", "Minutes", "neutral", "none", 0, "Projected minutes are close to baseline.", {"projected": projected_minutes, "baseline": baseline_minutes}))
        else:
            strength = "strong" if abs(diff) >= 4 else "moderate" if abs(diff) >= 2.5 else "weak"
            direction = _support_for_side(side, diff > 0)
            signals.append(_signal("minutes", "Minutes", direction, strength, _directional_score(direction, strength), "Projected minutes differ from season/recent baseline.", {"projected": projected_minutes, "baseline": baseline_minutes, "diff": round(diff, 2)}))

    projected_rate = _num(rates.get("projected_per_min"))
    season_rate = _num(rates.get("season_per_min"))
    last5_rate = _num(rates.get("last_5_per_min"))
    last10_rate = _num(rates.get("last_10_per_min"))
    if projected_rate is None or season_rate is None:
        signals.append(_signal("rate", "Rate", "missing", "none", -8, "Per-minute rate evidence is incomplete.", rates))
    else:
        recent_values = [value for value in [last5_rate, last10_rate] if value is not None]
        recent_rate = mean(recent_values) if recent_values else season_rate
        spread = projected_rate - season_rate
        recent_support = recent_rate >= season_rate
        if abs(spread) < max(0.015, abs(season_rate) * 0.08):
            direction = "neutral"
            strength = "none"
            score = 0
            reason = "Projected rate is near season baseline."
        else:
            direction = _support_for_side(side, spread > 0)
            strength = "moderate" if abs(spread) >= max(0.04, abs(season_rate) * 0.18) else "weak"
            score = _directional_score(direction, strength)
            reason = "Weighted rate differs from season baseline."
            if spread > 0 and not recent_support:
                direction = "conflicting"
                strength = "weak"
                score = -5
                reason = "Projected rate is elevated but recent rate does not clearly support it."
        signals.append(_signal("rate", "Rate", direction, strength, score, reason, {"projected_per_min": projected_rate, "season_per_min": season_rate, "last5_per_min": last5_rate, "last10_per_min": last10_rate}))

    if not logs:
        signals.append(_signal("recent_role", "Recent Role", "missing", "none", -8, "No recent logs are available for role trend.", {}, ["No player logs."]))
    else:
        recent_minutes = [_num(log.get("minutes")) for log in logs[:5]]
        recent_minutes = [value for value in recent_minutes if value is not None]
        if len(recent_minutes) < 3:
            signals.append(_signal("recent_role", "Recent Role", "missing", "none", -5, "Recent role sample is limited.", {"logs": len(logs)}))
        else:
            trend = recent_minutes[0] - recent_minutes[-1]
            if abs(trend) < 2:
                signals.append(_signal("recent_role", "Recent Role", "neutral", "none", 0, "Recent minutes trend is stable.", {"last_games_minutes": recent_minutes}))
            else:
                direction = _support_for_side(side, trend > 0)
                signals.append(_signal("recent_role", "Recent Role", direction, "weak", _directional_score(direction, "weak"), "Recent minutes trend moved higher or lower relative to the prior game sample.", {"last_games_minutes": recent_minutes, "trend": round(trend, 2)}))

    opponent_notes = opponent.get("notes") or []
    if opponent_notes:
        signals.append(_signal("opponent_context", "Opponent Context", "neutral", "weak", 2, str(opponent_notes[0]) + " Team-level context only.", {"notes": opponent_notes[:3]}))
    else:
        signals.append(_signal("opponent_context", "Opponent Context", "missing", "none", -3, "Opponent context is unavailable or too broad.", {}, ["No team-level opponent note."]))

    role_rating = role_matchup.get("rating")
    role_direction = role_matchup.get("direction")
    if role_rating in {"favorable", "tough", "neutral"}:
        supports_model = (side == "MORE" and role_direction == "supports_more") or (side == "LESS" and role_direction == "supports_less")
        conflicts_model = (side == "MORE" and role_direction == "supports_less") or (side == "LESS" and role_direction == "supports_more")
        direction = "neutral"
        score = 1
        strength = "weak"
        if supports_model:
            direction = str(role_direction)
            score = 4
        elif conflicts_model:
            direction = "conflicting"
            score = -5
        signals.append(
            _signal(
                "role_matchup_context",
                "Role Matchup",
                direction,
                strength,
                score,
                str(role_matchup.get("fact") or "Role matchup context is available."),
                {
                    "rating": role_rating,
                    "role": (role_matchup.get("player_role") or {}).get("label"),
                    "allowance": role_matchup.get("allowance"),
                },
                list(role_matchup.get("warnings") or [])[:3],
            )
        )
    else:
        signals.append(
            _signal(
                "role_matchup_context",
                "Role Matchup",
                "missing",
                "none",
                -3,
                str(role_matchup.get("fact") or "Role matchup context is unavailable."),
                {},
                list(role_matchup.get("warnings") or [])[:3],
            )
        )

    if game.get("spread") is None or game.get("total") is None:
        signals.append(_signal("game_environment", "Game Environment", "missing", "none", -8, "Spread/total game context is missing.", game))
    else:
        signals.append(_signal("game_environment", "Game Environment", "neutral", "weak", 2, "Spread/total context is available but used conservatively.", {"spread": game.get("spread"), "total": game.get("total"), "team_implied_total": game.get("team_implied_total")}))

    teammate_notes = teammate.get("notes") or []
    if teammate.get("out_teammates") or teammate.get("questionable_teammates"):
        signals.append(_signal("teammate_context", "Teammate Context", "conflicting", "weak", -5, "Impact teammate status changes role context but no on/off effect is claimed.", {"notes": teammate_notes[:3]}))
    elif teammate_notes:
        signals.append(_signal("teammate_context", "Teammate Context", "neutral", "weak", 0, str(teammate_notes[0]), {"notes": teammate_notes[:3]}))
    else:
        signals.append(_signal("teammate_context", "Teammate Context", "missing", "none", -3, "No actionable teammate availability context.", {}))

    status = availability.get("player_status")
    freshness = availability.get("freshness_status")
    if status in {"out", "inactive"}:
        signals.append(_signal("availability", "Availability", "conflicting", "strong", -15, f"Player is {status}; prop is not actionable.", availability))
    elif status in {None, "unknown"}:
        signals.append(_signal("availability", "Availability", "missing", "none", -8, "Availability is unknown.", availability))
    elif freshness not in {"fresh", "policy_default"}:
        signals.append(_signal("availability", "Availability", "missing", "none", -8, f"Availability freshness is {freshness or 'missing'}.", availability))
    elif status in {"questionable", "doubtful"}:
        signals.append(_signal("availability", "Availability", "conflicting", "moderate", -10, f"Player status is unresolved: {status}.", availability))
    elif freshness == "policy_default":
        signals.append(_signal("availability", "Availability", "neutral", "weak", 1, "No explicit injury status found; assumed available by policy.", availability, ["Availability is policy-default, not independently verified."]))
    else:
        signals.append(_signal("availability", "Availability", "neutral", "weak", 4, f"Availability is {status} and fresh.", availability))

    signals.append(_signal("market_movement", "Market Movement", "missing", "none", -3, "No active watchlist/opening movement history is available for this prop.", {}))
    signals.append(_signal("h2h_or_opponent_history", "H2H/Opponent History", "missing", "none", -3, "No reliable opponent-specific player sample is available.", {}, ["H2H is not weighted unless sample size is meaningful."]))

    if readiness.get("status") == "ready":
        signals.append(_signal("readiness", "Readiness", "neutral", "weak", 4, "Existing readiness gate marks this prop actionable.", readiness))
    elif readiness.get("reasons"):
        signals.append(_signal("readiness", "Readiness", "missing", "none", -8, "Existing readiness gate has blockers.", readiness))
    return signals


def score_corroboration(signals: list[dict[str, Any]]) -> dict[str, Any]:
    score = max(0, min(100, 50 + sum(int(signal.get("score") or 0) for signal in signals)))
    supporting = [s for s in signals if str(s.get("direction")).startswith("supports")]
    conflicting = [s for s in signals if s.get("direction") == "conflicting"]
    missing = [s for s in signals if s.get("direction") == "missing"]
    neutral = [s for s in signals if s.get("direction") == "neutral"]
    known_gaps = []
    for signal in missing:
        reason = str(signal.get("reason") or "")
        if reason and reason not in known_gaps:
            known_gaps.append(reason)
    for gap in ["No play-by-play rotation data.", "No defender assignment data."]:
        if gap not in known_gaps:
            known_gaps.append(gap)
    return {
        "score": score,
        "signals": signals,
        "supporting_count": len(supporting),
        "conflicting_count": len(conflicting),
        "missing_count": len(missing),
        "neutral_count": len(neutral),
        "primary_supporting_signals": supporting[:3],
        "primary_conflicting_signals": conflicting[:3],
        "known_gaps": known_gaps[:8],
    }


def corroboration_for_evidence(evidence: dict[str, Any], market_vs_model: dict[str, Any]) -> dict[str, Any]:
    return score_corroboration(build_signals(evidence, market_vs_model))
