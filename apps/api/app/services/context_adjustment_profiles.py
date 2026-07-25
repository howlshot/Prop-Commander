from __future__ import annotations

import json
from collections import defaultdict
from statistics import mean
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .calibration import cluster_family, market_family


MIN_SAMPLES = 80
MIN_GAME_DATES = 10
SHRINKAGE_PRIOR = 40
MAX_ADJUSTMENT = 0.04


def _role_key(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("role") or "unknown")
    return str(value or "unknown")


def _segments(evidence: dict[str, Any]) -> dict[str, str]:
    matchup = evidence.get("role_matchup_context") or {}
    game = evidence.get("game_context") or {}
    teammate = evidence.get("teammate_context") or {}
    implied = game.get("team_implied_total")
    implied_bucket = "unknown"
    if implied is not None:
        implied_bucket = "high" if float(implied) >= 84 else "low" if float(implied) <= 76 else "neutral"
    teammate_bucket = "out" if teammate.get("out_teammates") else "unresolved" if teammate.get("questionable_teammates") or teammate.get("doubtful_teammates") else "clean"
    return {
        "matchup": str(matchup.get("rating") or "unknown"),
        "implied_total": implied_bucket,
        "role": _role_key(matchup.get("player_role") or (evidence.get("role_usage_context") or {}).get("player_role")),
        "teammate": teammate_bucket,
    }


def _training_rows(model_version: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = rows_to_dicts(conn.execute(
            """
            SELECT pps.id AS prop_snapshot_id, mes.game_id, mes.player_id, mes.prop_type,
                   mes.game_date,
                   pp.projected_mean, pp.evidence_json, gr.projection_error,
                   pd.label, pd.confidence
            FROM model_evaluation_samples mes
            JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
            JOIN prop_projections pp ON pp.id=mes.projection_id
            JOIN recommendations r ON r.id=mes.recommendation_id
            JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
            JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id
            JOIN graded_results gr ON gr.outcome_id=o.id AND gr.recommendation_id=mes.recommendation_id
            WHERE mes.model_version=?
              AND mes.sample_mode='prospective'
              AND mes.t60_qualified=1
              AND mes.pregame_eligible=1
              AND mes.prediction_decision_id IS NOT NULL
              AND mes.learning_eligible=1
              AND mes.cluster_primary=1
              AND o.result IN ('hit','miss')
            """,
            (model_version,),
        ).fetchall())
    grouped: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in rows:
        key = (int(row["game_id"]), int(row["player_id"]), cluster_family(row["prop_type"]))
        score = (1 if row.get("label") == "PLAY" else 0, float(row.get("confidence") or 0), int(row["prop_snapshot_id"]))
        if key not in grouped or score > grouped[key]["_score"]:
            grouped[key] = {**row, "_score": score}
    return list(grouped.values())


def rebuild_context_adjustment_profiles(*, model_version: str = "player_history_v3", dry_run: bool = True) -> dict[str, Any]:
    rows = _training_rows(model_version)
    buckets: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        try:
            evidence = json.loads(str(row.get("evidence_json") or "{}"))
        except json.JSONDecodeError:
            evidence = {}
        family = market_family(row.get("prop_type"))
        for factor, segment in _segments(evidence).items():
            buckets[(factor, segment, family)].append(row)
    profiles: list[dict[str, Any]] = []
    for (factor, segment, family), selected in sorted(buckets.items()):
        residuals = [max(-0.25, min(0.25, float(row.get("projection_error") or 0) / max(abs(float(row.get("projected_mean") or 0)), 1.0))) for row in selected]
        dates = sorted({str(row.get("game_date")) for row in selected if row.get("game_date")})
        shrinkage = len(selected) / (len(selected) + SHRINKAGE_PRIOR)
        residual_mean = mean(residuals) if residuals else 0.0
        adjustment = max(-MAX_ADJUSTMENT, min(MAX_ADJUSTMENT, residual_mean * shrinkage))
        active = len(selected) >= MIN_SAMPLES and len(dates) >= MIN_GAME_DATES
        profiles.append({
            "factor": factor, "segment": segment, "market_family": family,
            "sample_count": len(selected), "game_date_count": len(dates),
            "residual_mean": round(residual_mean, 6), "shrinkage": round(shrinkage, 6),
            "adjustment_percent": round(adjustment, 6), "active": active,
            "trained_through": dates[-1] if dates else None,
        })
    if not dry_run:
        with connect() as conn:
            conn.execute("UPDATE projection_context_adjustment_profiles SET active=0 WHERE model_version=?", (model_version,))
            for profile in profiles:
                conn.execute(
                    """
                    INSERT INTO projection_context_adjustment_profiles(
                      model_version,factor,segment,market_family,sample_count,game_date_count,
                      residual_mean,shrinkage,adjustment_percent,active,trained_through,summary_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (model_version, profile["factor"], profile["segment"], profile["market_family"],
                     profile["sample_count"], profile["game_date_count"], profile["residual_mean"],
                     profile["shrinkage"], profile["adjustment_percent"], 1 if profile["active"] else 0,
                     profile["trained_through"], json_dumps(profile)),
                )
    return {"model_version": model_version, "dry_run": dry_run, "training_rows": len(rows), "profiles": profiles, "active_profiles": sum(1 for row in profiles if row["active"]), "thresholds": {"samples": MIN_SAMPLES, "game_dates": MIN_GAME_DATES, "max_adjustment": MAX_ADJUSTMENT}}


def context_adjustment_status(model_version: str = "player_history_v3") -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(conn.execute("SELECT * FROM projection_context_adjustment_profiles WHERE model_version=? ORDER BY factor,segment,market_family,id DESC", (model_version,)).fetchall())
    return {"model_version": model_version, "profiles": rows, "active_profiles": sum(1 for row in rows if row.get("active")), "thresholds": {"samples": MIN_SAMPLES, "game_dates": MIN_GAME_DATES, "max_adjustment": MAX_ADJUSTMENT}}


def active_context_adjustments(model_version: str, prop_type: str, evidence: dict[str, Any]) -> list[dict[str, Any]]:
    family = market_family(prop_type)
    segments = _segments(evidence)
    output: list[dict[str, Any]] = []
    with connect() as conn:
        for factor, segment in segments.items():
            row = conn.execute(
                """
                SELECT * FROM projection_context_adjustment_profiles
                WHERE model_version=? AND factor=? AND segment=? AND market_family=? AND active=1
                ORDER BY id DESC LIMIT 1
                """,
                (model_version, factor, segment, family),
            ).fetchone()
            if row:
                output.append(dict(row))
    return output
