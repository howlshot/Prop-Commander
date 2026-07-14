from __future__ import annotations

import math
from statistics import mean
from typing import Any

from .model_v3_2_quality import (
    _bootstrap_interval,
    _cluster_primary,
    _evaluation_rows,
    _environment_shock,
    _game_review_rows,
    _metric,
    _minutes_mae,
    _paired_rows,
    _row_metrics,
)
from .projection_v3_3 import PLAYER_MODEL_V3_3_VERSION


def _probability_source_metrics(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sources = {
        "analytical": "analytical_more",
        "simulated": "simulated_more",
        "blended": "blended_more",
    }
    output = []
    for label, key in sources.items():
        values = []
        for row in rows:
            actual = float(row["actual_value"])
            line = float(row["line_value"])
            if actual == line:
                continue
            probability = (row.get("shadow_evidence") or {}).get("probability_model", {}).get(key)
            if probability is None:
                continue
            probability = min(1 - 1e-6, max(1e-6, float(probability)))
            outcome = 1.0 if actual > line else 0.0
            values.append(
                {
                    "brier": (probability - outcome) ** 2,
                    "log_loss": -(outcome * math.log(probability) + (1 - outcome) * math.log(1 - probability)),
                }
            )
        output.append(
            {
                "source": label,
                "count": len(values),
                "brier": round(mean(item["brier"] for item in values), 6) if values else None,
                "log_loss": round(mean(item["log_loss"] for item in values), 6) if values else None,
            }
        )
    return output


def v3_3_validation() -> dict[str, Any]:
    rows = _paired_rows(shadow_version=PLAYER_MODEL_V3_3_VERSION)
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
                "shadow_v3_3": family_shadow,
                "mae_regression": round(regression, 6) if regression is not None else None,
            }
        )
    mae_improvement = (
        (float(active["mae"]) - float(shadow["mae"])) / float(active["mae"])
        if active.get("mae") and shadow.get("mae") is not None else None
    )
    brier_improvement = (
        float(active["brier"]) - float(shadow["brier"])
        if active.get("brier") is not None and shadow.get("brier") is not None else None
    )
    gates = {
        "prospective_samples_200": len(prospective) >= 200,
        "t60_game_dates_20": len({row.get("game_date") for row in prospective}) >= 20,
        "aggregate_mae_improves_3pct": bool(mae_improvement is not None and mae_improvement >= 0.03),
        "brier_improves_0_005": bool(brier_improvement is not None and brier_improvement >= 0.005),
        "log_loss_non_regression": bool(active.get("log_loss") is not None and shadow.get("log_loss") is not None and shadow["log_loss"] <= active["log_loss"]),
        "minutes_mae_non_regression": bool(active_minutes is not None and shadow_minutes is not None and shadow_minutes <= active_minutes),
        "major_market_family_regression_within_5pct": family_gate and bool(family_rows),
        "no_pick_volume_threshold_change": True,
    }
    return {
        "model_version": PLAYER_MODEL_V3_3_VERSION,
        "status": "shadow_only",
        "paired_offer_count": len(rows),
        "cluster_primary_count": len(grouped),
        "prospective_t60_count": len(prospective),
        "prospective_t60_game_date_count": len({row.get("game_date") for row in prospective}),
        "prospective": {
            "active_v3": {**active, "minutes_mae": active_minutes},
            "shadow_v3_3": {**shadow, "minutes_mae": shadow_minutes},
            "mae_improvement": round(mae_improvement, 6) if mae_improvement is not None else None,
            "brier_improvement": round(brier_improvement, 6) if brier_improvement is not None else None,
            "mae_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "mae"),
            "brier_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "brier"),
        },
        "retrospective_observational": {
            "active_v3": _metric(grouped, "active"),
            "shadow_v3_3": _metric(grouped, "shadow"),
        },
        "by_market_family": family_rows,
        "probability_sources": _probability_source_metrics(grouped),
        "environment_segments": [
            {
                "classification": classification,
                "game_count": len([game for game in _game_review_rows(grouped) if game["classification"] == classification]),
                "active_v3": _metric([row for row in grouped if _environment_shock(row)["classification"] == classification], "active"),
                "shadow_v3_3": _metric([row for row in grouped if _environment_shock(row)["classification"] == classification], "shadow"),
            }
            for classification in ("normal", "elevated", "extreme", "unknown")
            if any(_environment_shock(row)["classification"] == classification for row in grouped)
        ],
        "activation_gates": gates,
        "activation_eligible": all(gates.values()),
        "warnings": [
            "v3.3 is shadow-only and cannot affect production recommendations.",
            "Retrospective rows are diagnostic only; activation gates use prospective T-60 cluster-primary samples.",
        ],
    }


def game_environment_reliability() -> dict[str, Any]:
    rows = _cluster_primary(_evaluation_rows())
    v3_3_map = {
        int(row["prop_snapshot_id"]): row
        for row in _evaluation_rows(shadow_version=PLAYER_MODEL_V3_3_VERSION)
        if row.get("shadow_mean") is not None
    }
    games = _game_review_rows(rows, v3_3_map)
    segments = []
    for classification in ("normal", "elevated", "extreme", "unknown"):
        game_ids = {game["game_id"] for game in games if game["classification"] == classification}
        selected = [row for row in rows if int(row["game_id"]) in game_ids]
        if selected:
            segments.append(
                {
                    "classification": classification,
                    "game_count": len(game_ids),
                    "active_v3": _metric(selected, "active"),
                    "shadow_v3_3": _metric(
                        [v3_3_map[int(row["prop_snapshot_id"])] for row in selected if int(row["prop_snapshot_id"]) in v3_3_map],
                        "shadow",
                    ),
                }
            )
    return {
        "summary": {
            "game_count": len(games),
            "cluster_primary_count": len(rows),
            "normal_games": sum(game["classification"] == "normal" for game in games),
            "elevated_games": sum(game["classification"] == "elevated" for game in games),
            "extreme_games": sum(game["classification"] == "extreme" for game in games),
        },
        "segments": segments,
        "games": sorted(
            games,
            key=lambda row: max(abs(float(row.get("total_error") or 0)), abs(float(row.get("margin_error") or 0))),
            reverse=True,
        ),
        "warnings": [
            "Environment diagnostics use the spread and total frozen in each active projection's evidence.",
            "Game-level correlated results are descriptive and must not be treated as independent samples.",
        ],
    }
