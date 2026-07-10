from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..config import get_settings
from ..db import connect, row_to_dict, rows_to_dicts
from .temporal import iso_timestamp, parse_timestamp


EVALUATION_POLICY = "t60"


def record_evaluation_candidate(
    *,
    prop_snapshot_id: int,
    projection_id: int,
    recommendation_id: int,
    sample_mode: str = "prospective",
) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                """
                SELECT pps.*, pp.model_version, g.commence_time, g.game_date
                FROM player_prop_snapshots pps
                JOIN prop_projections pp ON pp.id = ?
                JOIN games g ON g.id = pps.game_id
                WHERE pps.id = ?
                """,
                (projection_id, prop_snapshot_id),
            ).fetchone()
        )
    if not row or row.get("source") != "the_odds_api":
        return None
    if str(row.get("bookmaker") or "").lower() in {book.lower() for book in get_settings().odds_excluded_bookmakers}:
        return None
    start = parse_timestamp(row.get("commence_time"))
    decision = parse_timestamp(row.get("ingested_at") or row.get("source_updated_at"))
    if not start or not decision or decision > start:
        return None
    target = start - timedelta(minutes=60)
    distance = int(abs((decision - target).total_seconds()))
    values = (
        EVALUATION_POLICY,
        sample_mode,
        row["game_id"],
        row["player_id"],
        row["prop_type"],
        row["model_version"],
        prop_snapshot_id,
        projection_id,
        recommendation_id,
        row.get("game_date") or start.date().isoformat(),
        iso_timestamp(target),
        iso_timestamp(decision),
        row.get("as_of_time") or iso_timestamp(decision),
        distance,
        "closest_trusted_snapshot_to_t60",
    )
    with connect() as conn:
        existing = row_to_dict(
            conn.execute(
                """
                SELECT * FROM model_evaluation_samples
                WHERE policy=? AND sample_mode=? AND game_id=? AND player_id=? AND prop_type=? AND model_version=?
                """,
                values[:6],
            ).fetchone()
        )
        if existing and int(existing["distance_seconds"]) <= distance:
            return existing
        conn.execute(
            """
            INSERT INTO model_evaluation_samples(
              policy, sample_mode, game_id, player_id, prop_type, model_version,
              prop_snapshot_id, projection_id, recommendation_id, game_date,
              target_time, decision_time, as_of_time, distance_seconds, selection_method
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(policy, sample_mode, game_id, player_id, prop_type, model_version)
            DO UPDATE SET
              prop_snapshot_id=excluded.prop_snapshot_id,
              projection_id=excluded.projection_id,
              recommendation_id=excluded.recommendation_id,
              game_date=excluded.game_date,
              target_time=excluded.target_time,
              decision_time=excluded.decision_time,
              as_of_time=excluded.as_of_time,
              distance_seconds=excluded.distance_seconds,
              selection_method=excluded.selection_method,
              updated_at=CURRENT_TIMESTAMP
            """,
            values,
        )
        return row_to_dict(
            conn.execute(
                """
                SELECT * FROM model_evaluation_samples
                WHERE policy=? AND sample_mode=? AND game_id=? AND player_id=? AND prop_type=? AND model_version=?
                """,
                values[:6],
            ).fetchone()
        )


def rebuild_evaluation_samples(*, dry_run: bool = True, sample_mode: str = "retrospective") -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.id AS prop_snapshot_id, pp.id AS projection_id, r.id AS recommendation_id
                FROM player_prop_snapshots pps
                JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
                JOIN recommendations r ON r.projection_id = pp.id
                JOIN games g ON g.id = pps.game_id
                WHERE pps.source='the_odds_api'
                  AND datetime(pps.ingested_at) <= datetime(g.commence_time)
                ORDER BY pps.id
                """
            ).fetchall()
        )
    if dry_run:
        return {"dry_run": True, "candidate_rows": len(rows), "written": 0, "sample_mode": sample_mode}
    written = 0
    for row in rows:
        if record_evaluation_candidate(
            prop_snapshot_id=int(row["prop_snapshot_id"]),
            projection_id=int(row["projection_id"]),
            recommendation_id=int(row["recommendation_id"]),
            sample_mode=sample_mode,
        ):
            written += 1
    return {"dry_run": False, "candidate_rows": len(rows), "written": written, "sample_mode": sample_mode}


def evaluation_integrity_status() -> dict[str, Any]:
    with connect() as conn:
        samples = rows_to_dicts(
            conn.execute(
                """
                SELECT sample_mode, model_version, COUNT(*) AS count,
                  COUNT(DISTINCT game_date) AS game_date_count,
                  AVG(distance_seconds) AS average_distance_seconds
                FROM model_evaluation_samples
                GROUP BY sample_mode, model_version
                ORDER BY sample_mode, model_version
                """
            ).fetchall()
        )
        provenance = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS total,
                  SUM(CASE WHEN as_of_time IS NOT NULL THEN 1 ELSE 0 END) AS with_as_of,
                  SUM(CASE WHEN feature_set_version IS NOT NULL THEN 1 ELSE 0 END) AS with_feature_version
                FROM prop_projections
                """
            ).fetchone()
        ) or {}
        profiles = rows_to_dicts(
            conn.execute(
                "SELECT model_version, COUNT(*) AS count FROM probability_calibration_profiles WHERE active=1 GROUP BY model_version"
            ).fetchall()
        )
    prospective_dates = max((int(row.get("game_date_count") or 0) for row in samples if row.get("sample_mode") == "prospective"), default=0)
    return {
        "policy": EVALUATION_POLICY,
        "samples": samples,
        "projection_provenance": provenance,
        "active_calibration_profiles": profiles,
        "prospective_game_date_count": prospective_dates,
        "calibration_eligible": prospective_dates >= 20,
        "warnings": [
            "Retrospective T-60 samples are reconstructed and must not be mixed with prospective samples."
        ] if any(row.get("sample_mode") == "retrospective" for row in samples) else [],
    }
