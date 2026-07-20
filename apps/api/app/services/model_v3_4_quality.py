from __future__ import annotations

from collections import defaultdict
from typing import Any

from .model_v3_2_quality import (
    _bootstrap_interval,
    _cluster_primary,
    _environment_shock,
    _evaluation_rows,
    _metric,
    _minutes_mae,
    _paired_rows,
)
from .model_v3_3_quality import _probability_source_metrics
from .projection_v3_4 import PLAYER_MODEL_V3_4_VERSION


def _game_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[int(row["game_id"])].append(row)
    output: list[dict[str, Any]] = []
    for game_id, selected in sorted(grouped.items()):
        first = selected[0]
        environment = (first.get("shadow_evidence") or {}).get("game_environment") or {}
        output.append(
            {
                "game_id": game_id,
                "game_date": first.get("game_date"),
                "matchup": f"{first.get('away_team')} @ {first.get('home_team')}",
                **_environment_shock(first),
                "cluster_primary_count": len(selected),
                "active_v3": _metric(selected, "active"),
                "shadow_v3_4": _metric(selected, "shadow"),
                "environment_status": environment.get("status"),
                "market_residual_sample_size": environment.get("market_residual_sample_size"),
                "game_shock_factor": (environment.get("factors") or {}).get("game_shock_multiplier"),
                "environment_warnings": environment.get("warnings") or [],
            }
        )
    return output


def v3_4_validation() -> dict[str, Any]:
    rows = _paired_rows(shadow_version=PLAYER_MODEL_V3_4_VERSION)
    grouped = _cluster_primary(rows)
    prospective = [row for row in grouped if row["prospective_t60"]]
    active = _metric(prospective, "active")
    shadow = _metric(prospective, "shadow")
    active_minutes = _minutes_mae(prospective, "active")
    shadow_minutes = _minutes_mae(prospective, "shadow")
    family_rows = []
    family_gate = True
    for family in sorted({str(row["market_family"]) for row in prospective}):
        selected = [row for row in prospective if row["market_family"] == family]
        family_active = _metric(selected, "active")
        family_shadow = _metric(selected, "shadow")
        regression = None
        if family_active.get("mae"):
            regression = (float(family_shadow["mae"]) - float(family_active["mae"])) / float(family_active["mae"])
            family_gate = family_gate and regression <= 0.05
        family_rows.append(
            {
                "market_family": family,
                "active_v3": family_active,
                "shadow_v3_4": family_shadow,
                "mae_regression": round(regression, 6) if regression is not None else None,
            }
        )
    mae_improvement = (
        (float(active["mae"]) - float(shadow["mae"])) / float(active["mae"])
        if active.get("mae") and shadow.get("mae") is not None
        else None
    )
    brier_improvement = (
        float(active["brier"]) - float(shadow["brier"])
        if active.get("brier") is not None and shadow.get("brier") is not None
        else None
    )
    gates = {
        "prospective_samples_200": len(prospective) >= 200,
        "t60_game_dates_20": len({row.get("game_date") for row in prospective}) >= 20,
        "aggregate_mae_improves_3pct": bool(mae_improvement is not None and mae_improvement >= 0.03),
        "brier_improves_0_005": bool(brier_improvement is not None and brier_improvement >= 0.005),
        "log_loss_non_regression": bool(
            active.get("log_loss") is not None
            and shadow.get("log_loss") is not None
            and shadow["log_loss"] <= active["log_loss"]
        ),
        "minutes_mae_non_regression": bool(
            active_minutes is not None and shadow_minutes is not None and shadow_minutes <= active_minutes
        ),
        "major_market_family_regression_within_5pct": family_gate and bool(family_rows),
        "no_pick_volume_threshold_change": True,
    }
    return {
        "model_version": PLAYER_MODEL_V3_4_VERSION,
        "status": "shadow_only",
        "paired_offer_count": len(rows),
        "cluster_primary_count": len(grouped),
        "prospective_t60_count": len(prospective),
        "prospective_t60_game_date_count": len({row.get("game_date") for row in prospective}),
        "prospective": {
            "active_v3": {**active, "minutes_mae": active_minutes},
            "shadow_v3_4": {**shadow, "minutes_mae": shadow_minutes},
            "mae_improvement": round(mae_improvement, 6) if mae_improvement is not None else None,
            "brier_improvement": round(brier_improvement, 6) if brier_improvement is not None else None,
            "mae_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "mae"),
            "brier_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "brier"),
        },
        "retrospective_observational": {
            "active_v3": _metric(grouped, "active"),
            "shadow_v3_4": _metric(grouped, "shadow"),
        },
        "by_market_family": family_rows,
        "probability_sources": _probability_source_metrics(grouped),
        "environment_segments": [
            {
                "classification": classification,
                "active_v3": _metric(
                    [row for row in grouped if _environment_shock(row)["classification"] == classification],
                    "active",
                ),
                "shadow_v3_4": _metric(
                    [row for row in grouped if _environment_shock(row)["classification"] == classification],
                    "shadow",
                ),
            }
            for classification in ("normal", "elevated", "extreme", "unknown")
            if any(_environment_shock(row)["classification"] == classification for row in grouped)
        ],
        "activation_gates": gates,
        "activation_eligible": all(gates.values()),
        "warnings": [
            "v3.4 is shadow-only and cannot affect production recommendations.",
            "Retrospective rows are diagnostic only; activation gates use prospective T-60 cluster-primary samples.",
        ],
    }


def game_shock_reliability() -> dict[str, Any]:
    rows = _cluster_primary(_evaluation_rows(shadow_version=PLAYER_MODEL_V3_4_VERSION))
    games = _game_rows(rows)
    return {
        "summary": {
            "game_count": len(games),
            "cluster_primary_count": len(rows),
            "active_environment_games": sum(game.get("environment_status") == "active" for game in games),
            "normal_games": sum(game.get("classification") == "normal" for game in games),
            "elevated_games": sum(game.get("classification") == "elevated" for game in games),
            "extreme_games": sum(game.get("classification") == "extreme" for game in games),
        },
        "games": sorted(
            games,
            key=lambda row: max(abs(float(row.get("total_error") or 0)), abs(float(row.get("margin_error") or 0))),
            reverse=True,
        ),
        "warnings": [
            "Empirical game shocks use only linked finals that occurred before each projection cutoff.",
            "Game-level outcomes are correlated and are not treated as independent validation samples.",
        ],
    }
