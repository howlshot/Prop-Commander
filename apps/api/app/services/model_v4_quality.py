from __future__ import annotations

import json
import math
from collections import defaultdict
from statistics import mean
from typing import Any

import numpy as np

from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .calibration import market_family
from .projection_v4 import MODEL_VERSION, latest_training_run


MIN_PROSPECTIVE_SAMPLES = 200
MIN_PROSPECTIVE_DATES = 20
MIN_BRIER_IMPROVEMENT = 0.005


def _probability(row: dict[str, Any], prefix: str) -> float | None:
    side = str(row.get(f"{prefix}_side") or "").upper()
    value = row.get(f"{prefix}_probability_more") if side == "MORE" else row.get(f"{prefix}_probability_less")
    return float(value) if value is not None and side in {"MORE", "LESS"} else None


def _hit(row: dict[str, Any], prefix: str) -> int | None:
    side = str(row.get(f"{prefix}_side") or "").upper()
    if side not in {"MORE", "LESS"}:
        return None
    actual = float(row["actual_value"])
    line = float(row["line_value"])
    if actual == line:
        return None
    return int(actual > line) if side == "MORE" else int(actual < line)


def _metric(rows: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    errors = [float(row["actual_value"]) - float(row[f"{prefix}_projected_mean"]) for row in rows if row.get(f"{prefix}_projected_mean") is not None]
    pairs = [
        (probability, hit)
        for row in rows
        if (probability := _probability(row, prefix)) is not None and (hit := _hit(row, prefix)) is not None
    ]
    return {
        "count": len(rows),
        "mae": round(mean(abs(value) for value in errors), 6) if errors else None,
        "bias": round(mean(errors), 6) if errors else None,
        "brier": round(mean((probability - hit) ** 2 for probability, hit in pairs), 6) if pairs else None,
        "log_loss": round(mean(-(hit * math.log(max(probability, 1e-9)) + (1 - hit) * math.log(max(1 - probability, 1e-9))) for probability, hit in pairs), 6) if pairs else None,
        "hit_rate": round(mean(hit for _, hit in pairs), 6) if pairs else None,
    }


def _comparison_rows() -> list[dict[str, Any]]:
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                """
                WITH latest_v4 AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM shadow_projection_snapshots
                  WHERE model_version='player_history_v4'
                  GROUP BY prop_snapshot_id
                ), latest_v3 AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM prop_projections
                  WHERE model_version='player_history_v3'
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pps.id AS prop_snapshot_id, pps.prop_type, pps.line_value,
                  COALESCE(eg.game_date,g.game_date,SUBSTR(g.commence_time,1,10)) AS game_date,
                  o.actual_value,
                  v3.projected_mean AS v3_projected_mean,
                  pd.probability_more AS v3_probability_more,
                  pd.probability_less AS v3_probability_less,
                  pd.side AS v3_side,
                  v4.projected_mean AS v4_projected_mean,
                  v4.probability_more AS v4_probability_more,
                  v4.probability_less AS v4_probability_less,
                  v4.side AS v4_side
                FROM latest_v4 lv4
                JOIN shadow_projection_snapshots v4 ON v4.id=lv4.id
                JOIN latest_v3 lv3 ON lv3.prop_snapshot_id=lv4.prop_snapshot_id
                JOIN prop_projections v3 ON v3.id=lv3.id
                JOIN recommendations r ON r.projection_id=v3.id
                JOIN player_prop_snapshots pps ON pps.id=lv4.prop_snapshot_id
                JOIN model_evaluation_samples mes
                  ON mes.prop_snapshot_id=pps.id AND mes.projection_id=v3.id
                 AND mes.recommendation_id=r.id
                JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
                JOIN outcomes o ON o.prop_snapshot_id=pps.id
                JOIN games g ON g.id=pps.game_id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id=g.id AND gsl.deleted_at IS NULL
                LEFT JOIN games eg ON eg.id=gsl.espn_game_id
                WHERE o.actual_value IS NOT NULL
                  AND mes.sample_mode='prospective' AND mes.t60_qualified=1
                  AND mes.pregame_eligible=1 AND mes.prediction_decision_id IS NOT NULL
                  AND mes.learning_eligible=1 AND mes.cluster_primary=1
                """
            ).fetchall()
        )


def _date_bootstrap(rows: list[dict[str, Any]], prefix: str, iterations: int = 500) -> dict[str, Any]:
    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_date[str(row.get("game_date") or "unknown")].append(row)
    dates = sorted(by_date)
    if len(dates) < 2:
        return {"dates": len(dates), "mae_95_interval": None, "warning": "At least two game dates are required."}
    rng = np.random.default_rng(42)
    values = []
    for _ in range(iterations):
        selected_dates = rng.choice(dates, size=len(dates), replace=True)
        selected = [row for date in selected_dates for row in by_date[str(date)]]
        metric = _metric(selected, prefix)
        if metric["mae"] is not None:
            values.append(metric["mae"])
    return {
        "dates": len(dates),
        "mae_95_interval": [round(float(np.quantile(values, 0.025)), 6), round(float(np.quantile(values, 0.975)), 6)] if values else None,
        "warning": None,
    }


def v3_v4_comparison() -> dict[str, Any]:
    rows = _comparison_rows()
    by_family = []
    families: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        families[market_family(row.get("prop_type"))].append(row)
    for family, selected in sorted(families.items()):
        by_family.append({"market_family": family, "v3": _metric(selected, "v3"), "v4": _metric(selected, "v4")})
    return {
        "summary": {"v3": _metric(rows, "v3"), "v4": _metric(rows, "v4")},
        "game_date_count": len({row.get("game_date") for row in rows if row.get("game_date")}),
        "by_market_family": by_family,
        "bootstrap": {"v3": _date_bootstrap(rows, "v3"), "v4": _date_bootstrap(rows, "v4")},
        "warnings": [] if rows else ["No graded v3/v4 shadow overlap exists yet."],
    }


def v4_validation() -> dict[str, Any]:
    run = latest_training_run()
    metrics = {}
    if run and run.get("metrics_json"):
        try:
            metrics = json.loads(str(run["metrics_json"]))
        except json.JSONDecodeError:
            metrics = {}
    comparison = v3_v4_comparison()
    with connect() as conn:
        prospective = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(DISTINCT mes.id) AS count, COUNT(DISTINCT mes.game_date) AS game_date_count
                FROM model_evaluation_samples mes
                JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id
                JOIN shadow_projection_snapshots sp
                  ON sp.prop_snapshot_id=mes.prop_snapshot_id AND sp.model_version=?
                WHERE mes.sample_mode='prospective' AND mes.t60_qualified=1
                  AND mes.pregame_eligible=1 AND mes.prediction_decision_id IS NOT NULL
                  AND mes.learning_eligible=1 AND mes.cluster_primary=1
                  AND o.actual_value IS NOT NULL
                """,
                (MODEL_VERSION,),
            ).fetchone()
        ) or {"count": 0, "game_date_count": 0}
    v3_metric = comparison["summary"]["v3"]
    v4_metric = comparison["summary"]["v4"]
    blockers: list[str] = []
    if not run:
        blockers.append("No successful v4 training run exists.")
    aggregate = (metrics.get("aggregate_component_mae") or {}) if isinstance(metrics, dict) else {}
    if aggregate.get("v3") is None or aggregate.get("v4") is None:
        blockers.append("Date-blocked component MAE comparison is unavailable.")
    elif float(aggregate["v4"]) > float(aggregate["v3"]) * 0.97:
        blockers.append("v4 must improve aggregate component MAE by at least 3%.")
    minutes = ((metrics.get("targets") or {}).get("minutes") or {}) if isinstance(metrics, dict) else {}
    if minutes.get("v3_baseline_mae") is None or minutes.get("v4_mae") is None:
        blockers.append("Date-blocked minutes MAE comparison is unavailable.")
    elif float(minutes["v4_mae"]) > float(minutes["v3_baseline_mae"]):
        blockers.append("v4 minutes MAE cannot exceed the v3 baseline.")
    for family in ("points", "rebounds", "assists"):
        family_metrics = ((metrics.get("targets") or {}).get(family) or {}) if isinstance(metrics, dict) else {}
        if family_metrics.get("v3_baseline_mae") is None or family_metrics.get("v4_mae") is None:
            blockers.append(f"Date-blocked {family} MAE comparison is unavailable.")
        elif float(family_metrics["v4_mae"]) > float(family_metrics["v3_baseline_mae"]) * 1.05:
            blockers.append(f"v4 {family} MAE cannot regress by more than 5%.")
    if int(prospective.get("count") or 0) < MIN_PROSPECTIVE_SAMPLES:
        blockers.append(f"At least {MIN_PROSPECTIVE_SAMPLES} prospective samples are required.")
    if int(prospective.get("game_date_count") or 0) < MIN_PROSPECTIVE_DATES:
        blockers.append(f"At least {MIN_PROSPECTIVE_DATES} prospective game dates are required.")
    if v3_metric.get("brier") is None or v4_metric.get("brier") is None:
        blockers.append("Graded v3/v4 probability overlap is unavailable.")
    elif float(v3_metric["brier"]) - float(v4_metric["brier"]) < MIN_BRIER_IMPROVEMENT:
        blockers.append(f"v4 must improve Brier by at least {MIN_BRIER_IMPROVEMENT:.3f}.")
    if v3_metric.get("mae") is not None and v4_metric.get("mae") is not None and float(v4_metric["mae"]) > float(v3_metric["mae"]):
        blockers.append("v4 MAE cannot exceed v3 MAE.")
    return {
        "model_version": MODEL_VERSION,
        "latest_training_run": run,
        "walk_forward": metrics,
        "prospective": prospective,
        "comparison": comparison,
        "activation": {"eligible": not blockers, "blockers": blockers},
    }


def activate_v4() -> dict[str, Any]:
    validation = v4_validation()
    if not validation["activation"]["eligible"]:
        raise ValueError("; ".join(validation["activation"]["blockers"]))
    run = validation["latest_training_run"]
    with connect() as conn:
        conn.execute("UPDATE model_activation_state SET active=0, updated_at=CURRENT_TIMESTAMP")
        conn.execute(
            """
            INSERT INTO model_activation_state(model_version,training_run_id,active,eligibility_json,activated_at)
            VALUES (?,?,1,?,CURRENT_TIMESTAMP)
            ON CONFLICT(model_version) DO UPDATE SET training_run_id=excluded.training_run_id,
              active=1,eligibility_json=excluded.eligibility_json,activated_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
            """,
            (MODEL_VERSION, run["id"], json_dumps(validation["activation"])),
        )
    return {"activated": True, "model_version": MODEL_VERSION, "training_run_id": run["id"]}
