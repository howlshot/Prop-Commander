from __future__ import annotations

import json
import math
import random
from collections import defaultdict
from statistics import mean
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .calibration import cluster_family, market_family
from .projection_v5 import MODEL_VERSION


ACTIVE_VERSION = "player_history_v3"
MIN_PROSPECTIVE_SAMPLES = 200
MIN_PROSPECTIVE_DATES = 20
MIN_BRIER_IMPROVEMENT = 0.005


def _json(value: Any, fallback: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value or ""))
    except (json.JSONDecodeError, TypeError):
        return fallback


def _rows(*, prospective_only: bool = True) -> list[dict[str, Any]]:
    eligibility = (
        "AND mes.sample_mode='prospective' AND mes.t60_qualified=1 "
        "AND mes.pregame_eligible=1 AND mes.prediction_decision_id IS NOT NULL "
        "AND mes.learning_eligible=1 AND mes.cluster_primary=1"
        if prospective_only else ""
    )
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                WITH latest_v5 AS (
                  SELECT MAX(id) AS id,prop_snapshot_id
                  FROM shadow_projection_snapshots
                  WHERE model_version=?
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  mes.id AS evaluation_sample_id,mes.game_id,mes.player_id,mes.prop_type,
                  mes.game_date,mes.sample_mode,mes.t60_qualified,mes.distance_seconds,
                  pps.id AS prop_snapshot_id,pps.bookmaker,pps.line_value,pps.over_price,pps.under_price,
                  pp.projected_mean AS active_mean,pp.probability_more AS active_more,
                  pp.probability_less AS active_less,pp.confidence AS active_confidence,
                  COALESCE(pd.side,r.side) AS active_side,COALESCE(pd.label,r.label) AS active_label,
                  pd.model_market_edge AS active_model_market_edge,
                  pd.market_probability_more AS frozen_market_more,
                  pd.market_probability_less AS frozen_market_less,
                  sp.projected_mean AS v5_mean,sp.projected_median AS v5_median,
                  sp.probability_more AS v5_more,sp.probability_less AS v5_less,
                  sp.probability_push AS v5_push,sp.side AS v5_side,sp.label AS v5_label,
                  sp.confidence AS v5_reliability,sp.model_market_edge AS v5_model_market_edge,
                  sp.evidence_json AS v5_evidence_json,
                  o.actual_value,o.result,gr.hit,gr.projection_error,
                  COALESCE(mcs.consensus_probability_more,pd.market_probability_more) AS market_more,
                  COALESCE(mcs.consensus_probability_less,pd.market_probability_less) AS market_less,
                  mcs.bookmaker_count AS consensus_bookmaker_count
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                JOIN prop_projections pp ON pp.id=mes.projection_id AND pp.model_version=?
                JOIN recommendations r ON r.id=mes.recommendation_id
                JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
                LEFT JOIN latest_v5 lv ON lv.prop_snapshot_id=mes.prop_snapshot_id
                LEFT JOIN shadow_projection_snapshots sp ON sp.id=lv.id
                LEFT JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id
                LEFT JOIN graded_results gr
                  ON gr.outcome_id=o.id AND gr.recommendation_id=mes.recommendation_id
                LEFT JOIN market_consensus_snapshots mcs ON mcs.id=mes.market_consensus_snapshot_id
                WHERE o.actual_value IS NOT NULL {eligibility}
                ORDER BY mes.game_date,mes.game_id,mes.player_id,mes.prop_type
                """,
                (MODEL_VERSION, ACTIVE_VERSION),
            ).fetchall()
        )
    for row in rows:
        row["market_family"] = market_family(row.get("prop_type"))
        row["cluster_family"] = cluster_family(row.get("prop_type"))
        row["v5_evidence"] = _json(row.get("v5_evidence_json"), {})
    return rows


def _probability(row: dict[str, Any], prefix: str, side: str) -> float | None:
    value = row.get(f"{prefix}_{'less' if side == 'LESS' else 'more'}")
    return float(value) if value is not None else None


def _side(row: dict[str, Any], prefix: str) -> str:
    stored = str(row.get(f"{prefix}_side") or "").upper()
    if stored in {"MORE", "LESS"}:
        return stored
    more = row.get(f"{prefix}_more")
    less = row.get(f"{prefix}_less")
    return "LESS" if less is not None and (more is None or float(less) > float(more)) else "MORE"


def _metric(rows: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    available = [row for row in rows if row.get(f"{prefix}_mean") is not None]
    errors: list[float] = []
    hits: list[int] = []
    briers: list[float] = []
    losses: list[float] = []
    edges: list[float] = []
    for row in available:
        actual = float(row["actual_value"])
        line = float(row["line_value"])
        side = _side(row, prefix)
        probability = _probability(row, prefix, side)
        errors.append(float(row[f"{prefix}_mean"]) - actual)
        if actual == line or probability is None:
            continue
        hit = int(actual < line) if side == "LESS" else int(actual > line)
        probability = min(1 - 1e-6, max(1e-6, probability))
        hits.append(hit)
        briers.append((probability - hit) ** 2)
        losses.append(-(hit * math.log(probability) + (1 - hit) * math.log(1 - probability)))
        market = row.get("market_less" if side == "LESS" else "market_more")
        if market is not None:
            edges.append(probability - float(market))
    return {
        "count": len(available),
        "game_date_count": len({str(row.get("game_date")) for row in available if row.get("game_date")}),
        "mae": round(mean(abs(value) for value in errors), 6) if errors else None,
        "bias": round(mean(errors), 6) if errors else None,
        "hit_rate": round(mean(hits), 6) if hits else None,
        "brier": round(mean(briers), 6) if briers else None,
        "log_loss": round(mean(losses), 6) if losses else None,
        "average_model_market_edge": round(mean(edges), 6) if edges else None,
    }


def _market_metric(rows: list[dict[str, Any]]) -> dict[str, Any]:
    values: list[float] = []
    losses: list[float] = []
    for row in rows:
        actual = float(row["actual_value"])
        line = float(row["line_value"])
        if actual == line:
            continue
        side = _side(row, "active")
        hit = int(actual < line) if side == "LESS" else int(actual > line)
        probability = row.get("market_less" if side == "LESS" else "market_more")
        if probability is None:
            continue
        probability = min(1 - 1e-6, max(1e-6, float(probability)))
        values.append((probability - hit) ** 2)
        losses.append(-(hit * math.log(probability) + (1 - hit) * math.log(1 - probability)))
    return {
        "count": len(values),
        "brier": round(mean(values), 6) if values else None,
        "log_loss": round(mean(losses), 6) if losses else None,
    }


def _cluster_primary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in rows:
        key = (int(row["game_id"]), int(row["player_id"]), str(row["cluster_family"]))
        active_side = _side(row, "active")
        active_probability = _probability(row, "active", active_side) or 0.0
        score = (1 if str(row.get("active_label") or "").upper() == "PLAY" else 0, active_probability)
        current = selected.get(key)
        if current is None:
            selected[key] = row
            continue
        current_side = _side(current, "active")
        current_score = (
            1 if str(current.get("active_label") or "").upper() == "PLAY" else 0,
            _probability(current, "active", current_side) or 0.0,
        )
        if score > current_score:
            selected[key] = row
    return list(selected.values())


def _bootstrap(rows: list[dict[str, Any]], prefix: str, field: str, *, samples: int = 500) -> dict[str, Any] | None:
    dates = sorted({str(row.get("game_date")) for row in rows if row.get("game_date")})
    if len(dates) < 2:
        return None
    by_date = {date: [row for row in rows if str(row.get("game_date")) == date] for date in dates}
    rng = random.Random(20260722)
    values: list[float] = []
    for _ in range(samples):
        sampled = [row for date in (rng.choice(dates) for _ in dates) for row in by_date[date]]
        value = _metric(sampled, prefix).get(field)
        if value is not None:
            values.append(float(value))
    if not values:
        return None
    values.sort()
    return {
        "low": round(values[int(len(values) * 0.025)], 6),
        "high": round(values[min(len(values) - 1, int(len(values) * 0.975))], 6),
    }


def _training_run() -> dict[str, Any] | None:
    with connect() as conn:
        run = row_to_dict(
            conn.execute(
                "SELECT * FROM model_training_runs WHERE model_version=? ORDER BY id DESC LIMIT 1",
                (MODEL_VERSION,),
            ).fetchone()
        )
    if run:
        run["metrics"] = _json(run.get("metrics_json"), {})
        run["warnings"] = _json(run.get("warnings_json"), [])
    return run


def v3_v5_comparison() -> dict[str, Any]:
    all_rows = _cluster_primary(_rows(prospective_only=True))
    paired = [row for row in all_rows if row.get("v5_mean") is not None]
    families: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in paired:
        families[str(row["market_family"])].append(row)
    return {
        "evaluation_policy": "frozen_prospective_t60_cluster_primary",
        "active_model": ACTIVE_VERSION,
        "shadow_model": MODEL_VERSION,
        "eligible_sample_count": len(all_rows),
        "paired_sample_count": len(paired),
        "shadow_coverage_rate": round(len(paired) / len(all_rows), 6) if all_rows else 0.0,
        "game_date_count": len({str(row.get("game_date")) for row in paired if row.get("game_date")}),
        "active_v3": _metric(paired, "active"),
        "shadow_v5": _metric(paired, "v5"),
        "market_baseline": _market_metric(paired),
        "by_market_family": [
            {
                "market_family": family,
                "active_v3": _metric(selected, "active"),
                "shadow_v5": _metric(selected, "v5"),
                "market_baseline": _market_metric(selected),
            }
            for family, selected in sorted(families.items())
        ],
        "date_bootstrap": {
            "active_mae": _bootstrap(paired, "active", "mae"),
            "v5_mae": _bootstrap(paired, "v5", "mae"),
            "active_brier": _bootstrap(paired, "active", "brier"),
            "v5_brier": _bootstrap(paired, "v5", "brier"),
        },
        "warnings": [
            "Only immutable prospective T-60 decisions are eligible for activation evidence.",
            "Rows without an exact v5 shadow remain visible in coverage but are not imputed.",
            "Market baseline and prediction accuracy are reported separately from betting value.",
        ],
    }


def v5_validation() -> dict[str, Any]:
    comparison = v3_v5_comparison()
    run = _training_run()
    active = comparison["active_v3"]
    shadow = comparison["shadow_v5"]
    blockers: list[str] = []
    if not run or run.get("status") != "success":
        blockers.append("No successful v5 training artifact exists.")
    heldout_dates = int((run or {}).get("heldout_game_date_count") or 0)
    if heldout_dates < 20:
        blockers.append("At least 20 held-out training game dates are required.")
    if comparison["paired_sample_count"] < MIN_PROSPECTIVE_SAMPLES:
        blockers.append(f"At least {MIN_PROSPECTIVE_SAMPLES} paired prospective T-60 samples are required.")
    if comparison["game_date_count"] < MIN_PROSPECTIVE_DATES:
        blockers.append(f"At least {MIN_PROSPECTIVE_DATES} prospective T-60 game dates are required.")
    if active.get("mae") is None or shadow.get("mae") is None or float(shadow.get("mae") or 0) > float(active.get("mae") or 0) * 0.97:
        blockers.append("v5 must improve paired aggregate MAE by at least 3%.")
    if active.get("brier") is None or shadow.get("brier") is None or float(active.get("brier") or 0) - float(shadow.get("brier") or 0) < MIN_BRIER_IMPROVEMENT:
        blockers.append(f"v5 must improve paired Brier score by at least {MIN_BRIER_IMPROVEMENT:.3f}.")
    if active.get("log_loss") is None or shadow.get("log_loss") is None or float(shadow.get("log_loss") or 0) > float(active.get("log_loss") or 0):
        blockers.append("v5 log loss cannot regress.")
    for row in comparison["by_market_family"]:
        active_mae = (row.get("active_v3") or {}).get("mae")
        shadow_mae = (row.get("shadow_v5") or {}).get("mae")
        if active_mae is not None and shadow_mae is not None and float(shadow_mae) > float(active_mae) * 1.05:
            blockers.append(f"v5 {row['market_family']} MAE regresses by more than 5%.")
    return {
        "model_version": MODEL_VERSION,
        "status": "shadow_only",
        "latest_training_run": run,
        "comparison": comparison,
        "activation": {"eligible": False, "blockers": blockers or ["v5 has no activation endpoint and remains shadow-only."]},
        "warnings": [
            "v5 cannot affect dashboard ordering, readiness, conviction, watchlist, grading, or production recommendations.",
            "Activation is intentionally unavailable until all prospective gates pass and a separate reviewed release enables it.",
        ],
    }
