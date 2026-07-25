from __future__ import annotations

import hashlib
import json
import math
import random
from statistics import mean
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .entity_matching import normalize_name
from .player_splits import player_logs
from .projection_v3_2 import _league_baseline, _player_position, _winsorized
from .projection_v3_3 import _blend_probability
from .projection_v3_4 import project_prop_v3_4
from .projections import ProjectionResult, _prob_more, _recommendation, no_vig_probabilities
from .stat_math import safe_float


PLAYER_MODEL_V3_5_VERSION = "player_history_v3_5"
FEATURE_SET_VERSION = "rebound_missed_shot_opportunity_v1"
SIMULATION_DRAWS = 4_000
CAPTURE_PRIOR_OPPORTUNITIES = 24.0


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _stochastic_count(rng: random.Random, value: float) -> int:
    value = max(0.0, value)
    whole = int(math.floor(value))
    return whole + (1 if rng.random() < value - whole else 0)


def _binomial(rng: random.Random, trials: int, probability: float) -> int:
    return rng.binomialvariate(max(0, trials), _clamp(probability, 0.0, 1.0))


def _missed_shot_opportunities(row: dict[str, Any]) -> float:
    missed_field_goals = max(0.0, safe_float(row.get("field_goals_attempted")) - safe_float(row.get("field_goals_made")))
    missed_free_throws = max(0.0, safe_float(row.get("free_throws_attempted")) - safe_float(row.get("free_throws_made")))
    return missed_field_goals + 0.44 * missed_free_throws


def _weighted_rate(values: list[float]) -> float | None:
    if not values:
        return None
    clean = _winsorized(values)
    windows = ((clean, 0.40), (clean[:10], 0.30), (clean[:5], 0.20), (clean[:3], 0.10))
    available = [(mean(window), weight) for window, weight in windows if window]
    total_weight = sum(weight for _, weight in available)
    return sum(value * weight for value, weight in available) / total_weight if total_weight else None


def _team_totals(game_ids: list[int]) -> dict[tuple[int, int], dict[str, Any]]:
    if not game_ids:
        return {}
    placeholders = ",".join("?" for _ in game_ids)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT game_id,team_id,
                       SUM(field_goals_made) AS field_goals_made,
                       SUM(field_goals_attempted) AS field_goals_attempted,
                       SUM(free_throws_made) AS free_throws_made,
                       SUM(free_throws_attempted) AS free_throws_attempted
                FROM player_game_logs
                WHERE game_id IN ({placeholders}) AND team_id IS NOT NULL
                GROUP BY game_id,team_id
                """,
                game_ids,
            ).fetchall()
        )
    return {(int(row["game_id"]), int(row["team_id"])): row for row in rows}


def _player_rebound_history(logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    totals = _team_totals(sorted({int(log["game_id"]) for log in logs if log.get("game_id")}))
    rows: list[dict[str, Any]] = []
    for log in logs:
        if not log.get("game_id") or not log.get("team_id") or not log.get("opponent_team_id"):
            continue
        team = totals.get((int(log["game_id"]), int(log["team_id"])))
        opponent = totals.get((int(log["game_id"]), int(log["opponent_team_id"])))
        minutes = safe_float(log.get("minutes"))
        if not team or not opponent or minutes <= 0:
            continue
        own_misses = _missed_shot_opportunities(team)
        opponent_misses = _missed_shot_opportunities(opponent)
        if own_misses <= 0 or opponent_misses <= 0:
            continue
        rows.append(
            {
                "game_id": int(log["game_id"]),
                "game_date": log.get("game_date"),
                "minutes": minutes,
                "team_id": int(log["team_id"]),
                "opponent_team_id": int(log["opponent_team_id"]),
                "offensive_rebounds": safe_float(log.get("offensive_rebounds")),
                "defensive_rebounds": safe_float(log.get("defensive_rebounds")),
                "rebounds": safe_float(log.get("rebounds")),
                "own_misses": own_misses,
                "opponent_misses": opponent_misses,
                "oreb_capture_per_48": safe_float(log.get("offensive_rebounds")) / own_misses * 48.0 / minutes,
                "dreb_capture_per_48": safe_float(log.get("defensive_rebounds")) / opponent_misses * 48.0 / minutes,
            }
        )
    return rows


def _team_miss_series(team_id: int, *, allowed: bool, cutoff: str | None) -> list[float]:
    team_column = "opponent_team_id" if allowed else "team_id"
    cutoff_clause = "AND game_date < ?" if cutoff else ""
    params: list[Any] = [team_id]
    if cutoff:
        params.append(str(cutoff)[:10])
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT game_id,team_id,MAX(game_date) AS game_date,
                       SUM(field_goals_made) AS field_goals_made,
                       SUM(field_goals_attempted) AS field_goals_attempted,
                       SUM(free_throws_made) AS free_throws_made,
                       SUM(free_throws_attempted) AS free_throws_attempted
                FROM player_game_logs
                WHERE {team_column}=? {cutoff_clause}
                GROUP BY game_id,team_id
                ORDER BY game_date DESC,game_id DESC
                LIMIT 20
                """,
                params,
            ).fetchall()
        )
    return [_missed_shot_opportunities(row) for row in rows if _missed_shot_opportunities(row) > 0]


def _current_team_ids(snapshot: dict[str, Any], history: list[dict[str, Any]]) -> tuple[int | None, int | None, list[str]]:
    warnings: list[str] = []
    player_team_id = int(history[0]["team_id"]) if history else None
    if not player_team_id:
        return None, None, ["Current player team is unavailable; target rebound opportunities use player history only."]
    with connect() as conn:
        player_team = conn.execute("SELECT name FROM teams WHERE id=?", (player_team_id,)).fetchone()
        game = conn.execute("SELECT home_team,away_team FROM games WHERE id=?", (snapshot.get("game_id"),)).fetchone()
    player_team_name = str(player_team["name"] or "") if player_team else ""
    home_team = str(game["home_team"] or "") if game else ""
    away_team = str(game["away_team"] or "") if game else ""
    opponent_name = None
    if normalize_name(player_team_name) == normalize_name(home_team):
        opponent_name = away_team
    elif normalize_name(player_team_name) == normalize_name(away_team):
        opponent_name = home_team
    else:
        warnings.append("Player team does not match the current game; opponent rebound opportunities remain neutral.")
    opponent_team_id = None
    if opponent_name:
        with connect() as conn:
            row = conn.execute(
                "SELECT id FROM teams WHERE normalized_name=? OR name=? ORDER BY id LIMIT 1",
                (normalize_name(opponent_name), opponent_name),
            ).fetchone()
        opponent_team_id = int(row["id"]) if row else None
        if opponent_team_id is None:
            warnings.append("Current opponent could not be linked to ESPN team history.")
    return player_team_id, opponent_team_id, warnings


def _target_opportunities(
    snapshot: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    cutoff: str | None,
) -> dict[str, Any]:
    player_team_id, opponent_team_id, warnings = _current_team_ids(snapshot, history)
    historical_own = [float(row["own_misses"]) for row in history]
    historical_opponent = [float(row["opponent_misses"]) for row in history]
    team_offense = _team_miss_series(player_team_id, allowed=False, cutoff=cutoff) if player_team_id else []
    team_defense = _team_miss_series(player_team_id, allowed=True, cutoff=cutoff) if player_team_id else []
    opponent_offense = _team_miss_series(opponent_team_id, allowed=False, cutoff=cutoff) if opponent_team_id else []
    opponent_defense = _team_miss_series(opponent_team_id, allowed=True, cutoff=cutoff) if opponent_team_id else []

    own_inputs = [value for value in (_weighted_rate(team_offense), _weighted_rate(opponent_defense)) if value is not None]
    opponent_inputs = [value for value in (_weighted_rate(opponent_offense), _weighted_rate(team_defense)) if value is not None]
    expected_own = mean(own_inputs) if own_inputs else _weighted_rate(historical_own)
    expected_opponent = mean(opponent_inputs) if opponent_inputs else _weighted_rate(historical_opponent)
    if len(own_inputs) < 2 or len(opponent_inputs) < 2:
        warnings.append("Full team/opponent missed-shot history is incomplete; the shadow uses a partially neutral opportunity target.")
    return {
        "expected_own_misses": expected_own,
        "expected_opponent_misses": expected_opponent,
        "own_miss_series": team_offense or historical_own,
        "opponent_miss_series": opponent_offense or historical_opponent,
        "team_offense_sample": len(team_offense),
        "team_defense_sample": len(team_defense),
        "opponent_offense_sample": len(opponent_offense),
        "opponent_defense_sample": len(opponent_defense),
        "player_team_id": player_team_id,
        "opponent_team_id": opponent_team_id,
        "warnings": warnings,
    }


def _teammate_rebound_factor(context: dict[str, Any]) -> dict[str, Any]:
    teammate = context.get("teammate_context") or {}
    out_ids = {int(row["player_id"]) for row in teammate.get("out_teammates") or [] if row.get("player_id")}
    affected = [
        row for row in teammate.get("impact_teammates") or []
        if row.get("player_id") and int(row["player_id"]) in out_ids
    ]
    rebound_volume = sum(safe_float(row.get("rebounds")) for row in affected)
    factor = 1.0 + min(0.06, rebound_volume * 0.006)
    return {
        "factor": round(factor, 6),
        "confirmed_out_rebounders": [row.get("player_name") for row in affected],
        "confirmed_out_rebound_volume": round(rebound_volume, 3),
        "unresolved_teammate_count": len(teammate.get("questionable_teammates") or []),
        "warning": (
            "Unresolved teammate availability widens uncertainty but does not change the rebound mean."
            if teammate.get("questionable_teammates") else None
        ),
    }


def _pace_range(base: ProjectionResult) -> tuple[float, float, float]:
    factors = ((base.evidence.get("game_environment") or {}).get("factors") or {}).get("pace_multiplier") or {}
    center = _clamp(safe_float(factors.get("mean"), 1.0), 0.94, 1.06)
    low = _clamp(safe_float(factors.get("p10"), center), 0.90, center)
    high = _clamp(safe_float(factors.get("p90"), center), center, 1.10)
    return low, center, high


def _sample_centered(rng: random.Random, values: list[float], target: float) -> float:
    if not values:
        return target
    return max(1.0, target + rng.choice(values) - mean(values))


def _simulate_rebounds(
    *,
    history: list[dict[str, Any]],
    target: dict[str, Any],
    minutes_scenarios: dict[str, Any],
    position_rates: dict[str, float],
    teammate_factor: float,
    pace_range: tuple[float, float, float],
    line: float,
    seed: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    projected_minutes = safe_float(minutes_scenarios.get("expected_minutes"))
    normal = minutes_scenarios.get("normal_rotation") or {}
    blowout = minutes_scenarios.get("blowout_rotation") or {}
    blowout_weight = safe_float(blowout.get("weight"))
    historical_minutes = mean(float(row["minutes"]) for row in history)
    expected_own = safe_float(target.get("expected_own_misses"))
    expected_opponent = safe_float(target.get("expected_opponent_misses"))
    own_average = max(expected_own, mean(float(row["own_misses"]) for row in history))
    opponent_average = max(expected_opponent, mean(float(row["opponent_misses"]) for row in history))

    player_oreb = sum(float(row["offensive_rebounds"]) for row in history)
    player_dreb = sum(float(row["defensive_rebounds"]) for row in history)
    oreb_exposure = sum(float(row["own_misses"]) * float(row["minutes"]) / 48.0 for row in history)
    dreb_exposure = sum(float(row["opponent_misses"]) * float(row["minutes"]) / 48.0 for row in history)
    prior_oreb = _clamp(safe_float(position_rates.get("offensive_rebounds_per_minute")) * 48.0 / own_average, 0.005, 0.45)
    prior_dreb = _clamp(safe_float(position_rates.get("defensive_rebounds_per_minute")) * 48.0 / opponent_average, 0.01, 0.65)
    oreb_alpha = player_oreb + prior_oreb * CAPTURE_PRIOR_OPPORTUNITIES
    oreb_beta = max(0.1, oreb_exposure - player_oreb + (1.0 - prior_oreb) * CAPTURE_PRIOR_OPPORTUNITIES)
    dreb_alpha = player_dreb + prior_dreb * CAPTURE_PRIOR_OPPORTUNITIES
    dreb_beta = max(0.1, dreb_exposure - player_dreb + (1.0 - prior_dreb) * CAPTURE_PRIOR_OPPORTUNITIES)

    opportunity_weight = min(0.75, len(history) / (len(history) + 6.0))
    rng = random.Random(seed)
    values: list[float] = []
    offensive_values: list[float] = []
    defensive_values: list[float] = []
    pace_low, pace_center, pace_high = pace_range
    for _ in range(SIMULATION_DRAWS):
        use_blowout = bool(minutes_scenarios.get("active")) and rng.random() < blowout_weight
        scenario_minutes = safe_float(blowout.get("minutes") if use_blowout else normal.get("minutes"), projected_minutes)
        historical = rng.choice(history)
        sampled_minutes = _clamp(scenario_minutes + float(historical["minutes"]) - historical_minutes, 0.0, 48.0)
        pace = rng.triangular(pace_low, pace_high, pace_center)
        own_misses = _stochastic_count(rng, _sample_centered(rng, target.get("own_miss_series") or [], expected_own) * pace)
        opponent_misses = _stochastic_count(rng, _sample_centered(rng, target.get("opponent_miss_series") or [], expected_opponent) * pace)
        minutes_share = sampled_minutes / 48.0
        oreb_probability = _clamp(rng.betavariate(oreb_alpha, oreb_beta) * minutes_share * teammate_factor, 0.0, 0.75)
        dreb_probability = _clamp(rng.betavariate(dreb_alpha, dreb_beta) * minutes_share * teammate_factor, 0.0, 0.85)
        opportunity_oreb = _binomial(rng, own_misses, oreb_probability)
        opportunity_dreb = _binomial(rng, opponent_misses, dreb_probability)
        historical_rebounds = _stochastic_count(
            rng,
            float(historical["rebounds"]) * sampled_minutes / max(float(historical["minutes"]), 1.0),
        )
        if rng.random() < opportunity_weight:
            oreb = float(opportunity_oreb)
            dreb = float(opportunity_dreb)
            value = oreb + dreb
        else:
            historical_share = (
                float(historical["offensive_rebounds"]) / max(float(historical["rebounds"]), 1.0)
                if float(historical["rebounds"]) > 0 else 0.25
            )
            oreb = float(round(historical_rebounds * historical_share))
            dreb = float(historical_rebounds) - oreb
            value = float(historical_rebounds)
        offensive_values.append(oreb)
        defensive_values.append(dreb)
        values.append(value)

    ordered = sorted(values)
    more = sum(value > line for value in values) / len(values)
    less = sum(value < line for value in values) / len(values)
    push = max(0.0, 1.0 - more - less)
    distribution = {
        "kind": "deterministic_rebound_opportunity_mixture",
        "draws": len(values),
        "seed": seed,
        "mean": mean(values),
        "median": ordered[len(ordered) // 2],
        "lower_bound": ordered[int(len(ordered) * 0.10)],
        "upper_bound": ordered[int(len(ordered) * 0.90)],
        "probability_more": more,
        "probability_less": less,
        "probability_push": push,
        "offensive_rebound_mean": mean(offensive_values),
        "defensive_rebound_mean": mean(defensive_values),
    }
    posterior = {
        "oreb_alpha": round(oreb_alpha, 6),
        "oreb_beta": round(oreb_beta, 6),
        "dreb_alpha": round(dreb_alpha, 6),
        "dreb_beta": round(dreb_beta, 6),
        "position_oreb_prior": round(prior_oreb, 6),
        "position_dreb_prior": round(prior_dreb, 6),
        "opportunity_weight": round(opportunity_weight, 6),
    }
    return distribution, posterior


def project_prop_v3_5(
    snapshot: dict[str, Any],
    context: dict[str, Any] | None = None,
    *,
    base_result: ProjectionResult | None = None,
) -> ProjectionResult | None:
    if snapshot.get("prop_type") != "player_rebounds" or not snapshot.get("player_id") or not snapshot.get("game_id"):
        return None
    context = context or {}
    provenance = context.get("projection_provenance") or {}
    cutoff = provenance.get("feature_cutoff") or provenance.get("as_of")
    logs = player_logs(int(snapshot["player_id"]), limit=80, as_of=cutoff)
    history = _player_rebound_history(logs)
    if len(history) < 5:
        return None
    base = base_result or project_prop_v3_4(snapshot, context=context)
    if base is None:
        return None
    minutes_scenarios = base.evidence.get("minutes_scenarios") or {}
    if safe_float(minutes_scenarios.get("expected_minutes")) <= 0:
        return None
    position = _player_position(int(snapshot["player_id"]))
    position_rates = _league_baseline(cutoff, position)
    target = _target_opportunities(snapshot, history, cutoff=cutoff)
    if not target.get("expected_own_misses") or not target.get("expected_opponent_misses"):
        return None
    teammate = _teammate_rebound_factor(context)
    input_payload = {
        "version": PLAYER_MODEL_V3_5_VERSION,
        "prop_snapshot_id": snapshot.get("id"),
        "player_id": snapshot.get("player_id"),
        "game_id": snapshot.get("game_id"),
        "line": snapshot.get("line_value"),
        "cutoff": cutoff,
        "history": history,
        "target": target,
        "minutes": minutes_scenarios,
        "position": position,
        "teammate": teammate,
        "base_inputs_hash": base.inputs_hash,
    }
    inputs_hash = hashlib.sha256(json.dumps(input_payload, sort_keys=True, default=str).encode()).hexdigest()
    distribution, posterior = _simulate_rebounds(
        history=history,
        target=target,
        minutes_scenarios=minutes_scenarios,
        position_rates=position_rates,
        teammate_factor=float(teammate["factor"]),
        pace_range=_pace_range(base),
        line=float(snapshot["line_value"]),
        seed=int(inputs_hash[:16], 16),
    )
    projected_mean = float(distribution["mean"])
    analytical_more = _prob_more(projected_mean, float(snapshot["line_value"]), logs, "rebounds", False)
    blended = _blend_probability(
        analytical_more=analytical_more,
        simulated_more=float(distribution["probability_more"]),
        simulated_less=float(distribution["probability_less"]),
        simulated_push=float(distribution["probability_push"]),
        sample_size=len(history),
        prior_observations=12.0,
    )
    probability_more = float(blended["probability_more"])
    probability_less = float(blended["probability_less"])
    selected_probability = max(probability_more, probability_less)
    confidence = max(20, min(84, int(round(50 + abs(selected_probability - 0.5) * 150 + min(len(history), 10)))))
    if target.get("warnings"):
        confidence -= 4
    if teammate.get("unresolved_teammate_count"):
        confidence -= 4
    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    label, side, quick_reason = _recommendation(
        probability_more,
        probability_less,
        confidence,
        False,
        [],
        market_more,
        market_less,
    )
    warnings = [*target.get("warnings", [])]
    if teammate.get("warning"):
        warnings.append(str(teammate["warning"]))
    evidence = {
        **base.evidence,
        "model_version": PLAYER_MODEL_V3_5_VERSION,
        "feature_set_version": FEATURE_SET_VERSION,
        "shadow_only": True,
        "rebound_opportunity": {
            "status": "active",
            "history_sample_size": len(history),
            "position": position,
            "expected_own_misses": round(float(target["expected_own_misses"]), 4),
            "expected_opponent_misses": round(float(target["expected_opponent_misses"]), 4),
            "offensive_rebound_mean": round(float(distribution["offensive_rebound_mean"]), 4),
            "defensive_rebound_mean": round(float(distribution["defensive_rebound_mean"]), 4),
            "team_offense_sample": target.get("team_offense_sample"),
            "team_defense_sample": target.get("team_defense_sample"),
            "opponent_offense_sample": target.get("opponent_offense_sample"),
            "opponent_defense_sample": target.get("opponent_defense_sample"),
            "capture_posterior": posterior,
            "teammate_context": teammate,
            "warnings": warnings,
        },
        "probability_model": {
            "analytical_more": round(analytical_more, 6),
            "analytical_less": round(1.0 - analytical_more, 6),
            "simulated_more": round(float(distribution["probability_more"]), 6),
            "simulated_less": round(float(distribution["probability_less"]), 6),
            "simulated_push": round(float(distribution["probability_push"]), 6),
            "blended_more": round(probability_more, 6),
            "blended_less": round(probability_less, 6),
            "blended_push": round(float(blended["probability_push"]), 6),
            "simulation_weight": round(float(blended["simulation_weight"]), 6),
            "analytical_prior_observations": 12.0,
            "selected_market_more": round(market_more, 6),
            "selected_market_less": round(market_less, 6),
            "model_market_edge": round(
                probability_less - market_less if side == "LESS" else probability_more - market_more,
                6,
            ),
            "consensus_note": "Consensus price and line are evaluated after all same-sync offers are stored; they never affect the rebound mean.",
        },
        "distribution": distribution,
        "projection_diagnostics": {
            "rebound_opportunity_model_active": True,
            "history_sample_size": len(history),
            "position_shrinkage_active": True,
            "teammate_mean_adjustment": round(float(teammate["factor"]) - 1.0, 6),
            "production_impact": False,
        },
    }
    drivers = [
        "Shadow v3.5 models offensive and defensive rebound chances from missed-shot opportunities.",
        f"Expected missed-shot opportunities: {float(target['expected_own_misses']):.1f} own and {float(target['expected_opponent_misses']):.1f} opponent.",
        f"Simulated rebound mean: {projected_mean:.2f}.",
    ]
    risks = ["Shadow projection is not used for live picks.", *warnings]
    return ProjectionResult(
        projected_mean=round(projected_mean, 3),
        projected_median=round(float(distribution["median"]), 3),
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
        model_version=PLAYER_MODEL_V3_5_VERSION,
        projected_minutes=base.projected_minutes,
        probability_more=round(probability_more, 4),
        probability_less=round(probability_less, 4),
        raw_probability_more=round(analytical_more, 4),
        raw_probability_less=round(1.0 - analytical_more, 4),
        empirical_probability_more=round(probability_more, 4),
        empirical_probability_less=round(probability_less, 4),
        calibrated_probability_more=round(probability_more, 4),
        calibrated_probability_less=round(probability_less, 4),
        missing_data=warnings,
        evidence=evidence,
    )


def store_v3_5_shadow(prop_snapshot_id: int, result: ProjectionResult | None, *, conn=None) -> None:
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
                PLAYER_MODEL_V3_5_VERSION,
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
                probability.get("selected_market_more"),
                probability.get("selected_market_less"),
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


def rebuild_v3_5_shadows(*, dry_run: bool = True) -> dict[str, Any]:
    from .prop_context import prop_context

    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_projection AS (
                  SELECT MAX(id) AS projection_id,prop_snapshot_id
                  FROM prop_projections
                  WHERE model_version='player_history_v3'
                  GROUP BY prop_snapshot_id
                )
                SELECT pps.*,pp.context_snapshot_json,pp.as_of_time,pp.feature_cutoff_time,
                       pp.empirical_probability_more AS active_empirical_more,
                       pp.empirical_probability_less AS active_empirical_less
                FROM latest_projection lp
                JOIN prop_projections pp ON pp.id=lp.projection_id
                JOIN player_prop_snapshots pps ON pps.id=lp.prop_snapshot_id
                JOIN games g ON g.id=pps.game_id
                WHERE pps.prop_type='player_rebounds'
                  AND datetime(COALESCE(pps.ingested_at,pps.source_updated_at)) <= datetime(g.commence_time)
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
        result = project_prop_v3_5(snapshot, context=context)
        if result is None:
            skipped.append({"prop_snapshot_id": snapshot["id"], "reason": "rebound_opportunity_unavailable"})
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
                    (prop_snapshot_id, PLAYER_MODEL_V3_5_VERSION),
                )
                store_v3_5_shadow(prop_snapshot_id, result, conn=conn)
    return {
        "model_version": PLAYER_MODEL_V3_5_VERSION,
        "dry_run": dry_run,
        "candidate_rows": len(rows),
        "projected_rows": len(projected),
        "written": 0 if dry_run else len(projected),
        "skipped_count": len(skipped),
        "skipped": skipped[:50],
        "provider_calls": 0,
        "feature_set_version": FEATURE_SET_VERSION,
        "scope": "player_rebounds_only",
    }
