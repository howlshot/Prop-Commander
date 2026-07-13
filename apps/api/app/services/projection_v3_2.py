from __future__ import annotations

import hashlib
import json
import math
import os
import random
from functools import lru_cache
from statistics import mean
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .player_splits import player_logs, player_splits
from .projections import (
    COMBO_COMPONENTS,
    ProjectionResult,
    _apply_calibration,
    _apply_context,
    _minutes_projection_v3,
    _minutes_scenarios,
    _prob_more,
    _recommendation,
    no_vig_probabilities,
)
from .stat_math import FANTASY_SCORING, FANTASY_SCORING_NOTE, prop_type_to_stat_key, safe_float


PLAYER_MODEL_V3_2_VERSION = "player_history_v3_2"
FEATURE_SET_VERSION = "opportunity_rates_v1"
SIMULATION_DRAWS = 4_000
RATE_PRIOR_GAMES = 8.0
SHOOTING_PRIORS = {"two": 20.0, "three": 25.0, "free_throw": 15.0}


def _db_cache_key() -> str:
    return os.getenv("PROP_COMMANDER_DB", "data/app.db")


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    index = fraction * (len(ordered) - 1)
    lower = int(math.floor(index))
    upper = int(math.ceil(index))
    if lower == upper:
        return ordered[lower]
    weight = index - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _winsorized(values: list[float]) -> list[float]:
    if len(values) < 4:
        return list(values)
    low = _percentile(values, 0.10)
    high = _percentile(values, 0.90)
    return [_clamp(value, low, high) for value in values]


def _window_average(values: list[float], size: int | None) -> float | None:
    selected = values if size is None else values[:size]
    return mean(selected) if selected else None


def _robust_weighted_rate(logs: list[dict[str, Any]], value_fn) -> dict[str, Any]:
    raw = [value_fn(log) / safe_float(log.get("minutes")) for log in logs if safe_float(log.get("minutes")) > 0]
    values = _winsorized(raw)
    windows = {
        "season": _window_average(values, None),
        "last10": _window_average(values, 10),
        "last5": _window_average(values, 5),
        "last3": _window_average(values, 3),
    }
    parts = [(windows["season"], 0.40), (windows["last10"], 0.30), (windows["last5"], 0.20), (windows["last3"], 0.10)]
    available = [(value, weight) for value, weight in parts if value is not None]
    weight = sum(item[1] for item in available)
    projected = sum(float(value) * part_weight for value, part_weight in available) / weight if weight else 0.0
    return {
        "projected_per_minute": projected,
        "windows": {key: round(value, 6) if value is not None else None for key, value in windows.items()},
        "raw_sample_size": len(raw),
        "winsor_low": round(_percentile(raw, 0.10), 6) if raw else None,
        "winsor_high": round(_percentile(raw, 0.90), 6) if raw else None,
    }


def _opportunity_vector(log: dict[str, Any]) -> dict[str, float]:
    three_attempts = safe_float(log.get("three_pointers_attempted"))
    three_makes = safe_float(log.get("three_pointers_made"))
    field_attempts = safe_float(log.get("field_goals_attempted"))
    field_makes = safe_float(log.get("field_goals_made"))
    return {
        "two_point_attempts": max(0.0, field_attempts - three_attempts),
        "two_point_makes": max(0.0, field_makes - three_makes),
        "three_point_attempts": three_attempts,
        "three_point_makes": three_makes,
        "free_throw_attempts": safe_float(log.get("free_throws_attempted")),
        "free_throw_makes": safe_float(log.get("free_throws_made")),
        "offensive_rebounds": safe_float(log.get("offensive_rebounds")),
        "defensive_rebounds": safe_float(log.get("defensive_rebounds")),
        "assists": safe_float(log.get("assists")),
        "steals": safe_float(log.get("steals")),
        "blocks": safe_float(log.get("blocks")),
        "turnovers": safe_float(log.get("turnovers")),
    }


def _player_position(player_id: int) -> str:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COALESCE(p.position_abbreviation, linked.position_abbreviation) AS position
            FROM players p
            LEFT JOIN players linked
              ON linked.normalized_name=p.normalized_name
             AND linked.position_abbreviation IS NOT NULL
            WHERE p.id=?
            ORDER BY CASE WHEN linked.source='espn' THEN 0 ELSE 1 END, linked.id DESC
            LIMIT 1
            """,
            (player_id,),
        ).fetchone()
    return str(row["position"] or "ALL").upper() if row else "ALL"


@lru_cache(maxsize=512)
def _league_baseline_cached(db_key: str, cutoff_date: str, position: str) -> dict[str, float]:
    position_clause = "AND UPPER(COALESCE(p.position_abbreviation,''))=?" if position != "ALL" else ""
    params: list[Any] = [cutoff_date]
    if position != "ALL":
        params.append(position)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT pgl.*
                FROM player_game_logs pgl
                JOIN players p ON p.id=pgl.player_id
                WHERE pgl.game_date < ?
                  AND pgl.minutes > 0
                  {position_clause}
                """,
                params,
            ).fetchall()
        )
    if len(rows) < 40 and position != "ALL":
        return _league_baseline_cached(db_key, cutoff_date, "ALL")
    total_minutes = sum(safe_float(row.get("minutes")) for row in rows)
    vectors = [_opportunity_vector(row) for row in rows]
    totals = {key: sum(vector[key] for vector in vectors) for key in vectors[0]} if vectors else {}
    two_attempts = totals.get("two_point_attempts", 0.0)
    three_attempts = totals.get("three_point_attempts", 0.0)
    ft_attempts = totals.get("free_throw_attempts", 0.0)
    return {
        "two_point_pct": totals.get("two_point_makes", 0.0) / two_attempts if two_attempts else 0.50,
        "three_point_pct": totals.get("three_point_makes", 0.0) / three_attempts if three_attempts else 0.34,
        "free_throw_pct": totals.get("free_throw_makes", 0.0) / ft_attempts if ft_attempts else 0.78,
        "offensive_rebounds_per_minute": totals.get("offensive_rebounds", 0.0) / total_minutes if total_minutes else 0.0,
        "defensive_rebounds_per_minute": totals.get("defensive_rebounds", 0.0) / total_minutes if total_minutes else 0.0,
        "assists_per_minute": totals.get("assists", 0.0) / total_minutes if total_minutes else 0.0,
        "steals_per_minute": totals.get("steals", 0.0) / total_minutes if total_minutes else 0.0,
        "blocks_per_minute": totals.get("blocks", 0.0) / total_minutes if total_minutes else 0.0,
        "turnovers_per_minute": totals.get("turnovers", 0.0) / total_minutes if total_minutes else 0.0,
        "sample_games": float(len(rows)),
    }


def _league_baseline(cutoff: str | None, position: str) -> dict[str, float]:
    cutoff_date = str(cutoff or "9999-12-31")[:10]
    return _league_baseline_cached(_db_cache_key(), cutoff_date, position)


def _posterior_rate(player_rate: float, games: int, league_rate: float) -> float:
    weight = games / (games + RATE_PRIOR_GAMES)
    return player_rate * weight + league_rate * (1 - weight)


def _posterior_pct(makes: float, attempts: float, league_pct: float, prior_attempts: float) -> float:
    return (makes + league_pct * prior_attempts) / (attempts + prior_attempts) if attempts + prior_attempts else league_pct


def _rate_regime(logs: list[dict[str, Any]], value_fn) -> dict[str, Any]:
    result = {
        "detected": False,
        "confirmed": False,
        "direction": None,
        "recent_rate": None,
        "prior_rate": None,
        "relative_change": None,
        "adjustment_factor": 1.0,
        "reason": "At least eight logs are required for opportunity-rate regime detection.",
    }
    if len(logs) < 8:
        return result
    recent = [value_fn(log) / safe_float(log.get("minutes")) for log in logs[:3] if safe_float(log.get("minutes")) > 0]
    prior = [value_fn(log) / safe_float(log.get("minutes")) for log in logs[3:8] if safe_float(log.get("minutes")) > 0]
    if len(recent) != 3 or len(prior) != 5:
        return result
    recent_rate = mean(recent)
    prior_rate = mean(prior)
    relative = (recent_rate - prior_rate) / max(abs(prior_rate), 0.01)
    detected = abs(relative) >= 0.20
    direction_count = sum(value >= prior_rate if relative > 0 else value <= prior_rate for value in recent)
    confirmed = detected and direction_count >= 2
    adjustment = 1.0 + _clamp(relative * 0.30, -0.12, 0.12) if confirmed else 1.0
    return {
        "detected": detected,
        "confirmed": confirmed,
        "direction": "up" if relative > 0 else "down" if relative < 0 else None,
        "recent_rate": round(recent_rate, 6),
        "prior_rate": round(prior_rate, 6),
        "relative_change": round(relative, 6),
        "adjustment_factor": round(adjustment, 6),
        "reason": (
            "Recent opportunity volume confirms a bounded rate change."
            if confirmed
            else "Recent opportunity volume changed, but the pattern is not consistent enough to move the mean."
            if detected
            else "Recent opportunity volume remains within the established range."
        ),
    }


def _build_opportunity_projection(
    logs: list[dict[str, Any]],
    projected_minutes: float,
    league: dict[str, float],
) -> dict[str, Any]:
    vector_fns = {
        "two_point_attempts": lambda row: _opportunity_vector(row)["two_point_attempts"],
        "three_point_attempts": lambda row: safe_float(row.get("three_pointers_attempted")),
        "free_throw_attempts": lambda row: safe_float(row.get("free_throws_attempted")),
        "offensive_rebounds": lambda row: safe_float(row.get("offensive_rebounds")),
        "defensive_rebounds": lambda row: safe_float(row.get("defensive_rebounds")),
        "assists": lambda row: safe_float(row.get("assists")),
        "steals": lambda row: safe_float(row.get("steals")),
        "blocks": lambda row: safe_float(row.get("blocks")),
        "turnovers": lambda row: safe_float(row.get("turnovers")),
    }
    rates: dict[str, Any] = {}
    games = len(logs)
    for key, fn in vector_fns.items():
        rate = _robust_weighted_rate(logs, fn)
        league_key = f"{key}_per_minute"
        if key in {"offensive_rebounds", "defensive_rebounds", "assists", "steals", "blocks", "turnovers"}:
            rate["unshrunk_per_minute"] = rate["projected_per_minute"]
            rate["projected_per_minute"] = _posterior_rate(
                float(rate["projected_per_minute"]), games, float(league.get(league_key) or 0.0)
            )
        rates[key] = rate

    scoring_opportunities = lambda row: safe_float(row.get("field_goals_attempted")) + 0.44 * safe_float(row.get("free_throws_attempted"))
    rebound_opportunities = lambda row: safe_float(row.get("offensive_rebounds")) + safe_float(row.get("defensive_rebounds"))
    regimes = {
        "scoring": _rate_regime(logs, scoring_opportunities),
        "rebounds": _rate_regime(logs, rebound_opportunities),
        "assists": _rate_regime(logs, lambda row: safe_float(row.get("assists"))),
        "threes": _rate_regime(logs, lambda row: safe_float(row.get("three_pointers_attempted"))),
    }
    scoring_factor = float(regimes["scoring"]["adjustment_factor"])
    rebound_factor = float(regimes["rebounds"]["adjustment_factor"])
    rates["two_point_attempts"]["projected_per_minute"] *= scoring_factor
    rates["three_point_attempts"]["projected_per_minute"] *= float(regimes["threes"]["adjustment_factor"])
    rates["free_throw_attempts"]["projected_per_minute"] *= scoring_factor
    rates["offensive_rebounds"]["projected_per_minute"] *= rebound_factor
    rates["defensive_rebounds"]["projected_per_minute"] *= rebound_factor
    rates["assists"]["projected_per_minute"] *= float(regimes["assists"]["adjustment_factor"])

    totals = {key: sum(_opportunity_vector(log)[key] for log in logs) for key in _opportunity_vector(logs[0])}
    shooting = {
        "two_point_pct": _posterior_pct(totals["two_point_makes"], totals["two_point_attempts"], league["two_point_pct"], SHOOTING_PRIORS["two"]),
        "three_point_pct": _posterior_pct(totals["three_point_makes"], totals["three_point_attempts"], league["three_point_pct"], SHOOTING_PRIORS["three"]),
        "free_throw_pct": _posterior_pct(totals["free_throw_makes"], totals["free_throw_attempts"], league["free_throw_pct"], SHOOTING_PRIORS["free_throw"]),
    }
    means = {key: float(rate["projected_per_minute"]) * projected_minutes for key, rate in rates.items()}
    components = {
        "points": 2 * means["two_point_attempts"] * shooting["two_point_pct"] + 3 * means["three_point_attempts"] * shooting["three_point_pct"] + means["free_throw_attempts"] * shooting["free_throw_pct"],
        "threes": means["three_point_attempts"] * shooting["three_point_pct"],
        "rebounds": means["offensive_rebounds"] + means["defensive_rebounds"],
        "assists": means["assists"],
        "steals": means["steals"],
        "blocks": means["blocks"],
        "turnovers": means["turnovers"],
    }
    return {
        "kind": "opportunity_components",
        "rates": rates,
        "shooting": {key: round(value, 6) for key, value in shooting.items()},
        "projected_opportunities": {key: round(value, 4) for key, value in means.items()},
        "component_means": {key: round(value, 4) for key, value in components.items()},
        "rate_regimes": regimes,
    }


def _stat_from_components(components: dict[str, float], stat_key: str) -> float:
    if stat_key == "points":
        return components["points"]
    if stat_key == "three_pointers_made":
        return components["threes"]
    if stat_key in components:
        return components[stat_key]
    if stat_key in COMBO_COMPONENTS:
        return sum(components[key] for key in COMBO_COMPONENTS[stat_key])
    if stat_key == "fantasy_points":
        return sum(components[key] * weight for key, weight in FANTASY_SCORING.items())
    return components.get(stat_key, 0.0)


def _stochastic_count(rng: random.Random, value: float) -> int:
    whole = int(math.floor(max(0.0, value)))
    return whole + (1 if rng.random() < value - whole else 0)


def _binomial(rng: random.Random, trials: int, probability: float) -> int:
    return rng.binomialvariate(max(0, trials), _clamp(probability, 0.0, 1.0))


def _simulate_distribution(
    *,
    logs: list[dict[str, Any]],
    opportunity: dict[str, Any],
    minutes_projection: dict[str, Any],
    minutes_scenarios: dict[str, Any],
    stat_key: str,
    line: float,
    seed: int,
) -> dict[str, Any]:
    rng = random.Random(seed)
    recent_minutes = [safe_float(log.get("minutes")) for log in logs if safe_float(log.get("minutes")) > 0]
    minutes_center = mean(recent_minutes) if recent_minutes else float(minutes_projection.get("projected") or 0.0)
    normal = minutes_scenarios.get("normal_rotation") or {}
    blowout = minutes_scenarios.get("blowout_rotation") or {}
    blowout_weight = float(blowout.get("weight") or 0.0)
    projected_rates = opportunity["rates"]
    shooting = opportunity["shooting"]
    values: list[float] = []
    component_rows: list[dict[str, float]] = []
    for _ in range(SIMULATION_DRAWS):
        historical = logs[rng.randrange(len(logs))]
        historical_minutes = max(1.0, safe_float(historical.get("minutes")))
        scenario_minutes = float(blowout.get("minutes") if rng.random() < blowout_weight else normal.get("minutes") or minutes_center)
        sampled_minutes = _clamp(scenario_minutes + (historical_minutes - minutes_center), 0.0, 48.0)
        historical_vector = _opportunity_vector(historical)

        def sampled_count(key: str) -> int:
            historical_rate = historical_vector[key] / historical_minutes
            target_rate = float(projected_rates[key]["projected_per_minute"])
            return _stochastic_count(rng, sampled_minutes * (0.60 * historical_rate + 0.40 * target_rate))

        two_attempts = sampled_count("two_point_attempts")
        three_attempts = sampled_count("three_point_attempts")
        ft_attempts = sampled_count("free_throw_attempts")
        two_makes = _binomial(rng, two_attempts, float(shooting["two_point_pct"]))
        three_makes = _binomial(rng, three_attempts, float(shooting["three_point_pct"]))
        ft_makes = _binomial(rng, ft_attempts, float(shooting["free_throw_pct"]))
        components = {
            "points": float(2 * two_makes + 3 * three_makes + ft_makes),
            "threes": float(three_makes),
            "rebounds": float(sampled_count("offensive_rebounds") + sampled_count("defensive_rebounds")),
            "assists": float(sampled_count("assists")),
            "steals": float(sampled_count("steals")),
            "blocks": float(sampled_count("blocks")),
            "turnovers": float(sampled_count("turnovers")),
        }
        component_rows.append(components)
        values.append(_stat_from_components(components, stat_key))
    ordered = sorted(values)
    more = sum(value > line for value in values) / len(values)
    less = sum(value < line for value in values) / len(values)
    push = max(0.0, 1.0 - more - less)
    covariance = 0.0
    if component_rows:
        point_mean = mean(row["points"] for row in component_rows)
        rebound_mean = mean(row["rebounds"] for row in component_rows)
        covariance = mean((row["points"] - point_mean) * (row["rebounds"] - rebound_mean) for row in component_rows)
    return {
        "kind": "deterministic_opportunity_bootstrap",
        "draws": len(values),
        "seed": seed,
        "mean": mean(values),
        "median": ordered[len(ordered) // 2],
        "lower_bound": ordered[int(len(ordered) * 0.10)],
        "upper_bound": ordered[int(len(ordered) * 0.90)],
        "probability_more": more,
        "probability_less": less,
        "probability_push": push,
        "points_rebounds_covariance": covariance,
    }


def project_prop_v3_2(snapshot: dict[str, Any], context: dict[str, Any] | None = None) -> ProjectionResult | None:
    if not snapshot.get("player_id"):
        return None
    player_id = int(snapshot["player_id"])
    provenance = (context or {}).get("projection_provenance") or {}
    cutoff = provenance.get("feature_cutoff") or provenance.get("as_of")
    logs = player_logs(player_id, limit=80, as_of=cutoff)
    if len(logs) < 5:
        return None
    splits = player_splits(player_id, as_of=cutoff)
    minutes_projection = _minutes_projection_v3(logs, splits["minutes"], context, deterministic_blowout=False)
    minutes_scenarios = _minutes_scenarios(minutes_projection, context)
    projected_minutes = float(minutes_scenarios.get("expected_minutes") or 0.0)
    if projected_minutes <= 0:
        return None
    position = _player_position(player_id)
    role = (((context or {}).get("role_matchup_context") or {}).get("player_role") or {}).get("role")
    league = _league_baseline(cutoff, position)
    opportunity = _build_opportunity_projection(logs, projected_minutes, league)
    stat_key = prop_type_to_stat_key(str(snapshot["prop_type"]))
    line = float(snapshot["line_value"])
    component_mean = _stat_from_components(opportunity["component_means"], stat_key)
    input_payload = {
        "version": PLAYER_MODEL_V3_2_VERSION,
        "snapshot": snapshot.get("id"),
        "player": player_id,
        "prop_type": snapshot.get("prop_type"),
        "line": line,
        "cutoff": cutoff,
        "logs": [(log.get("source_game_id"), log.get("updated_at")) for log in logs],
        "opportunity": opportunity,
        "minutes": minutes_scenarios,
    }
    inputs_hash = hashlib.sha256(json.dumps(input_payload, sort_keys=True, default=str).encode()).hexdigest()
    seed = int(inputs_hash[:16], 16)
    distribution = _simulate_distribution(
        logs=logs,
        opportunity=opportunity,
        minutes_projection=minutes_projection,
        minutes_scenarios=minutes_scenarios,
        stat_key=stat_key,
        line=line,
        seed=seed,
    )
    probability_more = float(distribution["probability_more"])
    probability_less = float(distribution["probability_less"])
    probability_push = float(distribution["probability_push"])
    analytical_more = _prob_more(component_mean, line, logs, stat_key, stat_key in {"three_pointers_made", "steals", "blocks"})
    selected_probability = max(probability_more, probability_less)
    edge = abs(selected_probability - 0.5)
    confidence = max(20, min(88, int(round(50 + edge * 160 + min(len(logs), 10) * 1.5))))
    if any(regime.get("detected") and not regime.get("confirmed") for regime in opportunity["rate_regimes"].values()):
        confidence -= 6
    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    label, side, quick_reason = _recommendation(
        probability_more,
        probability_less,
        confidence,
        stat_key in {"three_pointers_made", "steals", "blocks"},
        [],
        market_more,
        market_less,
    )
    drivers = [
        "Shadow v3.2 projects stat opportunities before shooting or conversion outcomes.",
        f"Projected minutes: {projected_minutes:.1f}.",
        f"Opportunity component mean: {component_mean:.2f}.",
    ]
    risks = ["Shadow projection is not used for live picks."]
    missing_data: list[str] = []
    if len(logs) < 8:
        missing_data.append("Fewer than eight prior logs; rate-regime detection is inactive.")
    evidence = {
        "model_version": PLAYER_MODEL_V3_2_VERSION,
        "feature_set_version": FEATURE_SET_VERSION,
        "projection_provenance": provenance,
        "minutes_projection": minutes_projection,
        "minutes_scenarios": minutes_scenarios,
        "opportunity_projection": opportunity,
        "component_projection": {
            "kind": "opportunity_component_simulation",
            "mean": round(component_mean, 4),
            "components": opportunity["component_means"],
        },
        "role_usage_context": {"player_role": role, "position": position},
        "probability_model": {
            "analytical_more": round(analytical_more, 6),
            "analytical_less": round(1 - analytical_more, 6),
            "simulated_more": round(probability_more, 6),
            "simulated_less": round(probability_less, 6),
            "simulated_push": round(probability_push, 6),
            "market_more": round(market_more, 6) if market_more is not None else None,
            "market_less": round(market_less, 6) if market_less is not None else None,
            "model_market_edge": round(
                (probability_less - market_less) if side == "LESS" and market_less is not None
                else (probability_more - market_more) if market_more is not None
                else 0.0,
                6,
            ) if market_more is not None or market_less is not None else None,
        },
        "distribution": distribution,
        "projection_diagnostics": {
            "opportunity_model_active": True,
            "sample_size": len(logs),
            "rate_regime_confirmed": any(regime.get("confirmed") for regime in opportunity["rate_regimes"].values()),
        },
        "recent_logs": logs[:10],
        "fantasy_scoring": FANTASY_SCORING_NOTE if stat_key == "fantasy_points" else None,
    }
    confidence, label, side, quick_reason, drivers, risks, missing_data, evidence = _apply_context(
        confidence, label, side, quick_reason, drivers, risks, missing_data, evidence, context
    )
    confidence, label, side, quick_reason, risks, evidence = _apply_calibration(
        prop_type=str(snapshot["prop_type"]),
        probability_more=probability_more,
        probability_less=probability_less,
        confidence=confidence,
        label=label,
        side=side,
        quick_reason=quick_reason,
        risks=risks,
        missing_data=missing_data,
        evidence=evidence,
        model_version=PLAYER_MODEL_V3_2_VERSION,
    )
    return ProjectionResult(
        projected_mean=round(component_mean, 3),
        projected_median=round(float(distribution["median"]), 3),
        prob_over=round(probability_more, 4),
        prob_under=round(probability_less, 4),
        fair_line=round(component_mean, 3),
        confidence=confidence,
        label=label,
        side=side,
        quick_reason=quick_reason,
        drivers=drivers,
        risks=risks,
        inputs_hash=inputs_hash,
        model_version=PLAYER_MODEL_V3_2_VERSION,
        projected_minutes=round(projected_minutes, 3),
        probability_more=round(probability_more, 4),
        probability_less=round(probability_less, 4),
        raw_probability_more=round(analytical_more, 4),
        raw_probability_less=round(1 - analytical_more, 4),
        empirical_probability_more=round(probability_more, 4),
        empirical_probability_less=round(probability_less, 4),
        calibrated_probability_more=round(probability_more, 4),
        calibrated_probability_less=round(probability_less, 4),
        missing_data=missing_data,
        evidence=evidence,
    )


def store_v3_2_shadow(prop_snapshot_id: int, result: ProjectionResult | None, *, conn=None) -> None:
    if result is None:
        return
    owns_connection = conn is None
    connection = conn or connect()
    try:
        distribution = result.evidence.get("distribution") or {}
        probability = result.evidence.get("probability_model") or {}
        connection.execute(
            """
            INSERT INTO shadow_projection_snapshots(
              prop_snapshot_id,model_version,projected_mean,projected_median,lower_bound,upper_bound,
              probability_more,probability_less,probability_push,confidence,label,side,
              market_probability_more,market_probability_less,model_market_edge,
              distribution_json,feature_snapshot_json,evidence_json,as_of_time,feature_set_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                prop_snapshot_id,
                PLAYER_MODEL_V3_2_VERSION,
                result.projected_mean,
                result.projected_median,
                distribution.get("lower_bound"),
                distribution.get("upper_bound"),
                result.probability_more,
                result.probability_less,
                distribution.get("probability_push") or 0.0,
                result.confidence,
                result.label,
                result.side,
                probability.get("market_more"),
                probability.get("market_less"),
                probability.get("model_market_edge"),
                json_dumps(distribution),
                json_dumps({"inputs_hash": result.inputs_hash}),
                json_dumps(result.evidence),
                (result.evidence.get("projection_provenance") or {}).get("as_of"),
                FEATURE_SET_VERSION,
            ),
        )
        if owns_connection:
            connection.commit()
    finally:
        if owns_connection:
            connection.close()


def rebuild_v3_2_shadows(*, dry_run: bool = True) -> dict[str, Any]:
    from .prop_context import prop_context

    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_projection AS (
                  SELECT MAX(id) AS projection_id, prop_snapshot_id
                  FROM prop_projections
                  WHERE model_version='player_history_v3'
                  GROUP BY prop_snapshot_id
                )
                SELECT pps.*, pp.context_snapshot_json, pp.as_of_time, pp.feature_cutoff_time,
                       pp.empirical_probability_more AS active_empirical_more,
                       pp.empirical_probability_less AS active_empirical_less
                FROM latest_projection lp
                JOIN prop_projections pp ON pp.id=lp.projection_id
                JOIN player_prop_snapshots pps ON pps.id=lp.prop_snapshot_id
                JOIN games g ON g.id=pps.game_id
                WHERE datetime(COALESCE(pps.ingested_at,pps.source_updated_at)) <= datetime(g.commence_time)
                ORDER BY pps.id
                """
            ).fetchall()
        )
    projected: list[tuple[int, ProjectionResult]] = []
    skipped: list[dict[str, Any]] = []
    for snapshot in rows:
        try:
            context = json.loads(str(snapshot.get("context_snapshot_json") or "{}"))
        except json.JSONDecodeError:
            context = {}
        if not context:
            cutoff = snapshot.get("feature_cutoff_time") or snapshot.get("as_of_time")
            context = prop_context(snapshot, as_of=cutoff)
        result = project_prop_v3_2(snapshot, context=context)
        if result is None:
            skipped.append({"prop_snapshot_id": snapshot["id"], "reason": "projection_unavailable"})
            continue
        probability = result.evidence.setdefault("probability_model", {})
        probability["current_empirical_hybrid_more"] = snapshot.get("active_empirical_more")
        probability["current_empirical_hybrid_less"] = snapshot.get("active_empirical_less")
        projected.append((int(snapshot["id"]), result))
    if not dry_run:
        with connect() as conn:
            for prop_snapshot_id, result in projected:
                conn.execute(
                    "DELETE FROM shadow_projection_snapshots WHERE prop_snapshot_id=? AND model_version=?",
                    (prop_snapshot_id, PLAYER_MODEL_V3_2_VERSION),
                )
                store_v3_2_shadow(prop_snapshot_id, result, conn=conn)
    return {
        "model_version": PLAYER_MODEL_V3_2_VERSION,
        "dry_run": dry_run,
        "candidate_rows": len(rows),
        "projected_rows": len(projected),
        "written": 0 if dry_run else len(projected),
        "skipped_count": len(skipped),
        "skipped": skipped[:50],
        "provider_calls": 0,
        "feature_set_version": FEATURE_SET_VERSION,
    }
