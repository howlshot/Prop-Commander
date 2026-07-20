from __future__ import annotations

import hashlib
import json
import math
import random
from statistics import mean
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .game_environment_distribution import game_environment_distribution
from .player_splits import player_logs, player_splits
from .projection_v3_2 import (
    SHOOTING_PRIORS,
    _build_opportunity_projection,
    _league_baseline,
    _opportunity_vector,
    _player_position,
    _stat_from_components,
    _stochastic_count,
)
from .projections import (
    ProjectionResult,
    _apply_calibration,
    _apply_context,
    _minutes_projection_v3,
    _minutes_scenarios,
    _prob_more,
    _recommendation,
    no_vig_probabilities,
)
from .stat_math import FANTASY_SCORING_NOTE, prop_type_to_stat_key, safe_float


PLAYER_MODEL_V3_3_VERSION = "player_history_v3_3"
FEATURE_SET_VERSION = "opportunity_game_environment_v1"
SIMULATION_DRAWS = 4_000


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _binomial(rng: random.Random, trials: int, probability: float) -> int:
    return rng.binomialvariate(max(0, trials), _clamp(probability, 0.0, 1.0))


def _analytical_prior(prop_type: str, stat_key: str) -> float:
    if stat_key in {"three_pointers_made", "steals", "blocks"}:
        return 20.0
    if prop_type in {
        "player_points_rebounds_assists",
        "player_points_rebounds",
        "player_points_assists",
        "player_rebounds_assists",
        "player_fantasy_points",
    }:
        return 15.0
    return 10.0


def _blend_probability(
    *,
    analytical_more: float,
    simulated_more: float,
    simulated_less: float,
    simulated_push: float,
    sample_size: int,
    prior_observations: float,
) -> dict[str, float]:
    decisive_mass = max(0.0, simulated_more + simulated_less)
    simulated_conditional = simulated_more / decisive_mass if decisive_mass else 0.5
    simulation_weight = sample_size / (sample_size + prior_observations)
    conditional_more = simulation_weight * simulated_conditional + (1.0 - simulation_weight) * analytical_more
    non_push_mass = max(0.0, 1.0 - simulated_push)
    probability_more = non_push_mass * conditional_more
    probability_less = non_push_mass * (1.0 - conditional_more)
    return {
        "probability_more": probability_more,
        "probability_less": probability_less,
        "probability_push": simulated_push,
        "conditional_more": conditional_more,
        "simulation_weight": simulation_weight,
        "analytical_prior_observations": prior_observations,
    }


def _simulate_distribution(
    *,
    logs: list[dict[str, Any]],
    opportunity: dict[str, Any],
    minutes_projection: dict[str, Any],
    minutes_scenarios: dict[str, Any],
    environment: dict[str, Any],
    player_side: str | None,
    stat_key: str,
    line: float,
    seed: int,
    league_three_pct: float,
    scoring_coherence_multiplier: float = 1.0,
    distribution_kind: str = "deterministic_shared_game_environment_bootstrap",
) -> dict[str, Any]:
    rng = random.Random(seed)
    recent_minutes = [safe_float(log.get("minutes")) for log in logs if safe_float(log.get("minutes")) > 0]
    minutes_center = mean(recent_minutes) if recent_minutes else float(minutes_projection.get("projected") or 0.0)
    normal = minutes_scenarios.get("normal_rotation") or {}
    blowout = minutes_scenarios.get("blowout_rotation") or {}
    projected_rates = opportunity["rates"]
    shooting = opportunity["shooting"]
    totals = {key: sum(_opportunity_vector(log)[key] for log in logs) for key in _opportunity_vector(logs[0])}
    three_alpha = totals["three_point_makes"] + league_three_pct * SHOOTING_PRIORS["three"]
    three_beta = max(0.1, totals["three_point_attempts"] - totals["three_point_makes"] + (1.0 - league_three_pct) * SHOOTING_PRIORS["three"])
    values: list[float] = []
    component_rows: list[dict[str, float]] = []
    environment_draws = environment["draws"]
    for draw_index in range(SIMULATION_DRAWS):
        environment_draw = environment_draws[draw_index]
        historical = logs[rng.randrange(len(logs))]
        historical_minutes = max(1.0, safe_float(historical.get("minutes")))
        use_blowout = bool(environment_draw.get("blowout_state")) and bool(minutes_scenarios.get("active"))
        scenario_minutes = float(
            blowout.get("minutes") if use_blowout else normal.get("minutes") or minutes_center
        )
        sampled_minutes = _clamp(scenario_minutes + (historical_minutes - minutes_center), 0.0, 48.0)
        historical_vector = _opportunity_vector(historical)
        pace_multiplier = float(environment_draw.get("pace_multiplier") or 1.0)
        if player_side in {"home", "away"}:
            opportunity_multiplier = float(environment_draw.get(f"{player_side}_opportunity_multiplier") or 1.0)
            conversion_multiplier = float(environment_draw.get(f"{player_side}_conversion_multiplier") or 1.0)
        else:
            opportunity_multiplier = pace_multiplier
            conversion_multiplier = 1.0

        def sampled_count(key: str, multiplier: float) -> int:
            historical_rate = historical_vector[key] / historical_minutes
            target_rate = float(projected_rates[key]["projected_per_minute"])
            blended_rate = 0.60 * historical_rate + 0.40 * target_rate
            return _stochastic_count(rng, sampled_minutes * blended_rate * multiplier)

        scoring_multiplier = opportunity_multiplier * scoring_coherence_multiplier
        two_attempts = sampled_count("two_point_attempts", scoring_multiplier)
        three_attempts = sampled_count("three_point_attempts", scoring_multiplier)
        ft_attempts = sampled_count("free_throw_attempts", scoring_multiplier)
        two_pct = _clamp(float(shooting["two_point_pct"]) * conversion_multiplier, 0.15, 0.80)
        three_pct = _clamp(rng.betavariate(three_alpha, three_beta) * conversion_multiplier, 0.02, 0.75)
        ft_pct = _clamp(float(shooting["free_throw_pct"]) * conversion_multiplier, 0.30, 0.98)
        two_makes = _binomial(rng, two_attempts, two_pct)
        three_makes = _binomial(rng, three_attempts, three_pct)
        ft_makes = _binomial(rng, ft_attempts, ft_pct)
        components = {
            "points": float(2 * two_makes + 3 * three_makes + ft_makes),
            "threes": float(three_makes),
            "rebounds": float(
                sampled_count("offensive_rebounds", pace_multiplier)
                + sampled_count("defensive_rebounds", pace_multiplier)
            ),
            "assists": float(sampled_count("assists", opportunity_multiplier)),
            "steals": float(sampled_count("steals", pace_multiplier)),
            "blocks": float(sampled_count("blocks", pace_multiplier)),
            "turnovers": float(sampled_count("turnovers", opportunity_multiplier)),
        }
        component_rows.append(components)
        values.append(_stat_from_components(components, stat_key))
    ordered = sorted(values)
    more = sum(value > line for value in values) / len(values)
    less = sum(value < line for value in values) / len(values)
    push = max(0.0, 1.0 - more - less)
    point_mean = mean(row["points"] for row in component_rows)
    rebound_mean = mean(row["rebounds"] for row in component_rows)
    return {
        "kind": distribution_kind,
        "draws": len(values),
        "seed": seed,
        "mean": mean(values),
        "median": ordered[len(ordered) // 2],
        "lower_bound": ordered[int(len(ordered) * 0.10)],
        "upper_bound": ordered[int(len(ordered) * 0.90)],
        "probability_more": more,
        "probability_less": less,
        "probability_push": push,
        "zero_rate": sum(value == 0 for value in values) / len(values),
        "points_rebounds_covariance": mean(
            (row["points"] - point_mean) * (row["rebounds"] - rebound_mean) for row in component_rows
        ),
        "three_point_beta_posterior": {"alpha": round(three_alpha, 6), "beta": round(three_beta, 6)},
    }


def _team_scoring_coherence(
    logs: list[dict[str, Any]],
    opportunity: dict[str, Any],
    *,
    enabled: bool,
) -> dict[str, Any]:
    neutral = {
        "status": "inactive",
        "sample_size": 0,
        "historical_player_share": None,
        "historical_team_points": None,
        "target_player_points": None,
        "raw_component_points": opportunity.get("component_means", {}).get("points"),
        "multiplier": 1.0,
        "warnings": [],
    }
    if not enabled:
        return neutral
    game_team_pairs = {
        (int(log["game_id"]), int(log["team_id"]))
        for log in logs
        if log.get("game_id") and log.get("team_id")
    }
    if not game_team_pairs:
        return {**neutral, "warnings": ["Team scoring history is unavailable; coherence remains neutral."]}
    clauses = " OR ".join("(game_id=? AND team_id=?)" for _ in game_team_pairs)
    params = [value for pair in sorted(game_team_pairs) for value in pair]
    with connect() as conn:
        team_rows = rows_to_dicts(
            conn.execute(
                f"SELECT game_id,team_id,SUM(points) AS team_points FROM player_game_logs WHERE {clauses} GROUP BY game_id,team_id",
                params,
            ).fetchall()
        )
    totals = {(int(row["game_id"]), int(row["team_id"])): float(row.get("team_points") or 0.0) for row in team_rows}
    shares: list[float] = []
    team_points: list[float] = []
    for log in logs:
        if not log.get("game_id") or not log.get("team_id"):
            continue
        total = totals.get((int(log["game_id"]), int(log["team_id"])), 0.0)
        if total <= 0:
            continue
        shares.append(float(log.get("points") or 0.0) / total)
        team_points.append(total)
    if len(shares) < 5:
        return {
            **neutral,
            "sample_size": len(shares),
            "warnings": ["Fewer than five prior team scoring shares are available; coherence remains neutral."],
        }
    share = mean(shares)
    team_mean = mean(team_points)
    target = share * team_mean
    raw_points = float(opportunity.get("component_means", {}).get("points") or 0.0)
    ratio = target / raw_points if raw_points > 0 else 1.0
    multiplier = _clamp(1.0 + 0.25 * (ratio - 1.0), 0.92, 1.08)
    return {
        "status": "active",
        "sample_size": len(shares),
        "historical_player_share": round(share, 6),
        "historical_team_points": round(team_mean, 4),
        "target_player_points": round(target, 4),
        "raw_component_points": round(raw_points, 4),
        "multiplier": round(multiplier, 6),
        "warnings": [],
    }


def project_prop_v3_3(
    snapshot: dict[str, Any],
    context: dict[str, Any] | None = None,
    *,
    model_version: str = PLAYER_MODEL_V3_3_VERSION,
    feature_set_version: str = FEATURE_SET_VERSION,
    environment_builder=game_environment_distribution,
    scoring_coherence: bool = False,
) -> ProjectionResult | None:
    if not snapshot.get("player_id") or not snapshot.get("game_id"):
        return None
    player_id = int(snapshot["player_id"])
    game_id = int(snapshot["game_id"])
    context = context or {}
    provenance = context.get("projection_provenance") or {}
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
    role = ((context.get("role_matchup_context") or {}).get("player_role") or {}).get("role")
    league = _league_baseline(cutoff, position)
    opportunity = _build_opportunity_projection(logs, projected_minutes, league)
    team_coherence = _team_scoring_coherence(logs, opportunity, enabled=scoring_coherence)
    stat_key = prop_type_to_stat_key(str(snapshot["prop_type"]))
    line = float(snapshot["line_value"])
    game_environment = environment_builder(
        game_id,
        cutoff=cutoff,
        game_context=context.get("game_context") or {},
        draw_count=SIMULATION_DRAWS,
    )
    input_payload = {
        "version": model_version,
        "snapshot": snapshot.get("id"),
        "player": player_id,
        "game": game_id,
        "prop_type": snapshot.get("prop_type"),
        "line": line,
        "cutoff": cutoff,
        "logs": [(log.get("source_game_id"), log.get("updated_at")) for log in logs],
        "opportunity": opportunity,
        "minutes": minutes_scenarios,
        "game_environment": game_environment["summary"]["input_hash"],
        "team_scoring_coherence": team_coherence,
    }
    inputs_hash = hashlib.sha256(json.dumps(input_payload, sort_keys=True, default=str).encode()).hexdigest()
    seed = int(inputs_hash[:16], 16)
    distribution = _simulate_distribution(
        logs=logs,
        opportunity=opportunity,
        minutes_projection=minutes_projection,
        minutes_scenarios=minutes_scenarios,
        environment=game_environment,
        player_side=(context.get("game_context") or {}).get("home_away"),
        stat_key=stat_key,
        line=line,
        seed=seed,
        league_three_pct=float(league["three_point_pct"]),
        scoring_coherence_multiplier=float(team_coherence["multiplier"]),
        distribution_kind=(
            "deterministic_heavy_tail_game_environment_bootstrap"
            if model_version != PLAYER_MODEL_V3_3_VERSION
            else "deterministic_shared_game_environment_bootstrap"
        ),
    )
    projected_mean = float(distribution["mean"])
    analytical_more = _prob_more(
        projected_mean,
        line,
        logs,
        stat_key,
        stat_key in {"three_pointers_made", "steals", "blocks"},
    )
    prior = _analytical_prior(str(snapshot["prop_type"]), stat_key)
    blended = _blend_probability(
        analytical_more=analytical_more,
        simulated_more=float(distribution["probability_more"]),
        simulated_less=float(distribution["probability_less"]),
        simulated_push=float(distribution["probability_push"]),
        sample_size=len(logs),
        prior_observations=prior,
    )
    probability_more = float(blended["probability_more"])
    probability_less = float(blended["probability_less"])
    selected_probability = max(probability_more, probability_less)
    edge = abs(selected_probability - 0.5)
    confidence = max(20, min(88, int(round(50 + edge * 160 + min(len(logs), 10) * 1.5))))
    if any(regime.get("detected") and not regime.get("confirmed") for regime in opportunity["rate_regimes"].values()):
        confidence -= 6
    environment_warnings = list(game_environment["summary"].get("warnings") or [])
    if environment_warnings:
        confidence -= 4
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
        f"Shadow {model_version.replace('player_history_', '')} samples shared game pace and team efficiency before player outcomes.",
        f"Projected minutes: {projected_minutes:.1f}.",
        f"Simulated environment-adjusted mean: {projected_mean:.2f}.",
    ]
    risks = ["Shadow projection is not used for live picks."]
    missing_data = list(environment_warnings)
    missing_data.extend(team_coherence.get("warnings") or [])
    if len(logs) < 8:
        missing_data.append("Fewer than eight prior logs; rate-regime detection is inactive.")
    probability_model = {
        "analytical_more": round(analytical_more, 6),
        "analytical_less": round(1.0 - analytical_more, 6),
        "simulated_more": round(float(distribution["probability_more"]), 6),
        "simulated_less": round(float(distribution["probability_less"]), 6),
        "simulated_push": round(float(distribution["probability_push"]), 6),
        "blended_more": round(probability_more, 6),
        "blended_less": round(probability_less, 6),
        "blended_push": round(float(blended["probability_push"]), 6),
        "simulation_weight": round(float(blended["simulation_weight"]), 6),
        "analytical_prior_observations": prior,
        "market_more": round(market_more, 6) if market_more is not None else None,
        "market_less": round(market_less, 6) if market_less is not None else None,
        "model_market_edge": round(
            (probability_less - market_less) if side == "LESS" and market_less is not None
            else (probability_more - market_more) if market_more is not None
            else 0.0,
            6,
        ) if market_more is not None or market_less is not None else None,
    }
    evidence = {
        "model_version": model_version,
        "feature_set_version": feature_set_version,
        "projection_provenance": provenance,
        "minutes_projection": minutes_projection,
        "minutes_scenarios": minutes_scenarios,
        "opportunity_projection": opportunity,
        "component_projection": {
            "kind": "shared_game_environment_component_simulation",
            "mean": round(projected_mean, 4),
            "base_components": opportunity["component_means"],
        },
        "role_usage_context": {"player_role": role, "position": position},
        "game_environment": game_environment["summary"],
        "team_scoring_coherence": team_coherence,
        "probability_model": probability_model,
        "distribution": distribution,
        "projection_diagnostics": {
            "opportunity_model_active": True,
            "shared_game_environment_active": game_environment["summary"]["status"] == "active",
            "team_scoring_coherence_active": team_coherence["status"] == "active",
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
        model_version=model_version,
    )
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
        model_version=model_version,
        projected_minutes=round(projected_minutes, 3),
        probability_more=round(probability_more, 4),
        probability_less=round(probability_less, 4),
        raw_probability_more=round(analytical_more, 4),
        raw_probability_less=round(1.0 - analytical_more, 4),
        empirical_probability_more=round(probability_more, 4),
        empirical_probability_less=round(probability_less, 4),
        calibrated_probability_more=round(probability_more, 4),
        calibrated_probability_less=round(probability_less, 4),
        missing_data=missing_data,
        evidence=evidence,
    )


def store_v3_3_shadow(prop_snapshot_id: int, result: ProjectionResult | None, *, conn=None) -> None:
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
                PLAYER_MODEL_V3_3_VERSION,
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
                json_dumps({"inputs_hash": result.inputs_hash, "game_environment_input_hash": (result.evidence.get("game_environment") or {}).get("input_hash")}),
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


def rebuild_v3_3_shadows(*, dry_run: bool = True) -> dict[str, Any]:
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
        result = project_prop_v3_3(snapshot, context=context)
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
                    (prop_snapshot_id, PLAYER_MODEL_V3_3_VERSION),
                )
                store_v3_3_shadow(prop_snapshot_id, result, conn=conn)
    return {
        "model_version": PLAYER_MODEL_V3_3_VERSION,
        "dry_run": dry_run,
        "candidate_rows": len(rows),
        "projected_rows": len(projected),
        "written": 0 if dry_run else len(projected),
        "skipped_count": len(skipped),
        "skipped": skipped[:50],
        "provider_calls": 0,
        "feature_set_version": FEATURE_SET_VERSION,
    }
