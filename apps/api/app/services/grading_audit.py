from __future__ import annotations

from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .stat_math import prop_type_to_stat_key

SUPPORTED_MARKETS = {
    "points",
    "rebounds",
    "assists",
    "three_pointers_made",
    "pra",
    "pr",
    "pa",
    "ra",
    "steals",
    "blocks",
    "stocks",
    "turnovers",
    "field_goals_made",
    "field_goals_attempted",
    "free_throws_made",
    "free_throws_attempted",
    "fantasy_points",
    "double_double",
    "triple_double",
}


def _reason(row: dict[str, Any]) -> str | None:
    if row.get("outcome_id"):
        return None
    status = str(row.get("linked_game_status") or row.get("game_status") or "").lower()
    if status not in {"final", "post", "completed"}:
        return "game_not_final"
    if not row.get("espn_game_id"):
        return "missing_game_link"
    if prop_type_to_stat_key(str(row.get("prop_type"))) not in SUPPORTED_MARKETS:
        return "unsupported_market"
    if not row.get("projection_id") or not row.get("recommendation_id"):
        return "missing_projection_or_recommendation"
    if not row.get("has_player_log"):
        return "missing_player_log"
    return "missing_actual_stat"


def grading_coverage() -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_projection AS (
                  SELECT MAX(id) AS projection_id, prop_snapshot_id
                  FROM prop_projections
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pps.id AS prop_snapshot_id,
                  pps.prop_type,
                  pps.sync_run_id,
                  pps.game_id,
                  pps.player_id,
                  p.name AS player_name,
                  g.status AS game_status,
                  eg.status AS linked_game_status,
                  g.home_team,
                  g.away_team,
                  gsl.espn_game_id,
                  lp.projection_id,
                  r.id AS recommendation_id,
                  o.id AS outcome_id,
                  CASE WHEN EXISTS (
                    SELECT 1
                    FROM player_game_logs pgl
                    JOIN players ps ON ps.id = pgl.player_id
                    WHERE pgl.game_id = gsl.espn_game_id
                      AND ps.normalized_name = p.normalized_name
                  ) THEN 1 ELSE 0 END AS has_player_log
                FROM player_prop_snapshots pps
                JOIN players p ON p.id = pps.player_id
                JOIN games g ON g.id = pps.game_id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id = pps.game_id AND gsl.deleted_at IS NULL
                LEFT JOIN games eg ON eg.id = gsl.espn_game_id
                LEFT JOIN latest_projection lp ON lp.prop_snapshot_id = pps.id
                LEFT JOIN recommendations r ON r.projection_id = lp.projection_id
                LEFT JOIN outcomes o ON o.prop_snapshot_id = pps.id
                """
            ).fetchall()
        )
        skip_rows = rows_to_dicts(
            conn.execute(
                """
                SELECT reason, COUNT(*) AS count
                FROM grading_skips
                GROUP BY reason
                ORDER BY count DESC
                """
            ).fetchall()
        )
    eligible = [
        row
        for row in rows
        if str(row.get("linked_game_status") or row.get("game_status") or "").lower() in {"final", "post", "completed"}
    ]
    graded = [row for row in rows if row.get("outcome_id")]
    reasons: dict[str, int] = {}
    examples: list[dict[str, Any]] = []
    for row in rows:
        reason = _reason(row)
        if not reason:
            continue
        reasons[reason] = reasons.get(reason, 0) + 1
        if len(examples) < 50:
            examples.append(
                {k: row.get(k) for k in ("prop_snapshot_id", "player_name", "prop_type", "game_status", "linked_game_status", "home_team", "away_team")}
                | {"reason": reason}
            )
    for row in skip_rows:
        reasons.setdefault(str(row["reason"]), int(row["count"] or 0))
    by_market: dict[str, dict[str, Any]] = {}
    by_sync: dict[str, dict[str, Any]] = {}
    for row in rows:
        market = str(row.get("prop_type") or "unknown")
        sync = str(row.get("sync_run_id") or "none")
        for bucket, key in ((by_market, market), (by_sync, sync)):
            bucket.setdefault(key, {"key": key, "total": 0, "eligible": 0, "graded": 0})
            bucket[key]["total"] += 1
            if row in eligible:
                bucket[key]["eligible"] += 1
            if row.get("outcome_id"):
                bucket[key]["graded"] += 1
    total = len(rows)
    graded_count = len(graded)
    eligible_count = len(eligible)
    return {
        "summary": {
            "prop_snapshots_total": total,
            "eligible_for_grading": eligible_count,
            "graded": graded_count,
            "ungraded": max(0, eligible_count - graded_count),
            "coverage_rate": (graded_count / eligible_count) if eligible_count else 0.0,
            "skipped": sum(reasons.values()),
        },
        "by_reason": [{"reason": key, "count": value} for key, value in sorted(reasons.items(), key=lambda item: item[1], reverse=True)],
        "by_market": list(by_market.values()),
        "by_sync_run": list(by_sync.values()),
        "examples": examples,
    }
