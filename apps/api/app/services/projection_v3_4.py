from __future__ import annotations

import json
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .game_environment_distribution import game_environment_distribution_v2
from .projection_v3_3 import project_prop_v3_3
from .projections import ProjectionResult


PLAYER_MODEL_V3_4_VERSION = "player_history_v3_4"
FEATURE_SET_VERSION = "opportunity_heavy_tail_coherence_v1"


def project_prop_v3_4(snapshot: dict[str, Any], context: dict[str, Any] | None = None) -> ProjectionResult | None:
    return project_prop_v3_3(
        snapshot,
        context=context,
        model_version=PLAYER_MODEL_V3_4_VERSION,
        feature_set_version=FEATURE_SET_VERSION,
        environment_builder=game_environment_distribution_v2,
        scoring_coherence=True,
    )


def store_v3_4_shadow(prop_snapshot_id: int, result: ProjectionResult | None, *, conn=None) -> None:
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
                PLAYER_MODEL_V3_4_VERSION,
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
                json_dumps(
                    {
                        "inputs_hash": result.inputs_hash,
                        "game_environment_input_hash": (result.evidence.get("game_environment") or {}).get("input_hash"),
                    }
                ),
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


def rebuild_v3_4_shadows(*, dry_run: bool = True) -> dict[str, Any]:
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
        result = project_prop_v3_4(snapshot, context=context)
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
                    (prop_snapshot_id, PLAYER_MODEL_V3_4_VERSION),
                )
                store_v3_4_shadow(prop_snapshot_id, result, conn=conn)
    return {
        "model_version": PLAYER_MODEL_V3_4_VERSION,
        "dry_run": dry_run,
        "candidate_rows": len(rows),
        "projected_rows": len(projected),
        "written": 0 if dry_run else len(projected),
        "skipped_count": len(skipped),
        "skipped": skipped[:50],
        "provider_calls": 0,
        "feature_set_version": FEATURE_SET_VERSION,
    }
