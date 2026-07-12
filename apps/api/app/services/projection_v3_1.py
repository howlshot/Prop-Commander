from __future__ import annotations

import json
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .prop_context import prop_context
from .projections import PLAYER_MODEL_V3_1_VERSION, project_prop_v3_1


def rebuild_v3_1_shadows(*, dry_run: bool = True) -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(conn.execute(
            """
            SELECT pps.*, pp.context_snapshot_json
            FROM player_prop_snapshots pps
            JOIN prop_projections pp ON pp.prop_snapshot_id=pps.id AND pp.model_version='player_history_v3'
            JOIN games g ON g.id=pps.game_id
            WHERE datetime(COALESCE(pps.ingested_at,pps.source_updated_at)) <= datetime(g.commence_time)
            ORDER BY pps.id
            """
        ).fetchall())
    projected: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for snapshot in rows:
        try:
            context = json.loads(str(snapshot.get("context_snapshot_json") or "{}"))
        except json.JSONDecodeError:
            context = {}
        if not context:
            context = prop_context(snapshot)
        result = project_prop_v3_1(snapshot, context=context)
        if result is None:
            skipped.append({"prop_snapshot_id": snapshot["id"], "reason": "projection_unavailable"})
            continue
        projected.append({"prop_snapshot_id": int(snapshot["id"]), "result": result})
    if not dry_run:
        with connect() as conn:
            for item in projected:
                result = item["result"]
                conn.execute(
                    """
                    INSERT INTO shadow_projection_snapshots(
                      prop_snapshot_id,model_version,projected_mean,probability_more,
                      probability_less,confidence,label,side,evidence_json,as_of_time,feature_set_version
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (item["prop_snapshot_id"], PLAYER_MODEL_V3_1_VERSION, result.projected_mean,
                     result.probability_more, result.probability_less, result.confidence,
                     result.label, result.side, json_dumps(result.evidence),
                     (result.evidence.get("projection_provenance") or {}).get("as_of"),
                     (result.evidence.get("projection_provenance") or {}).get("feature_set_version")),
                )
    return {
        "model_version": PLAYER_MODEL_V3_1_VERSION,
        "dry_run": dry_run,
        "candidate_rows": len(rows),
        "projected_rows": len(projected),
        "written": 0 if dry_run else len(projected),
        "skipped_count": len(skipped),
        "skipped": skipped[:20],
        "provider_calls": 0,
    }
