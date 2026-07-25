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

FINAL_STATUSES = {"final", "post", "completed"}
POSTPONED_STATUSES = {"postponed", "postponed_game"}
CANCELLED_STATUSES = {"cancelled", "canceled", "cancelled_game", "canceled_game"}
VOID_REASONS = {"player_dnp_void", "game_postponed_void", "game_cancelled_void"}


def _reason(row: dict[str, Any]) -> str | None:
    if row.get("outcome_id"):
        return None
    status = str(row.get("linked_game_status") or row.get("game_status") or "").lower()
    if status in POSTPONED_STATUSES:
        return "game_postponed_void"
    if status in CANCELLED_STATUSES:
        return "game_cancelled_void"
    if not row.get("espn_game_id"):
        return "unreconciled"
    if status not in FINAL_STATUSES:
        return "game_not_final"
    if prop_type_to_stat_key(str(row.get("prop_type"))) not in SUPPORTED_MARKETS:
        return "unsupported_market"
    if not row.get("projection_id") or not row.get("recommendation_id"):
        return "missing_projection_or_recommendation"
    if not row.get("has_player_log"):
        return "player_dnp_void" if row.get("has_roster_identity") else "missing_player_log"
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
                  p.normalized_name AS player_normalized_name,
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
                  ) THEN 1 ELSE 0 END AS has_player_log,
                  CASE WHEN EXISTS (
                    SELECT 1
                    FROM players ps
                    WHERE ps.source='espn'
                      AND ps.sport=p.sport
                      AND ps.normalized_name=p.normalized_name
                      AND ps.team_id IN (eg.home_team_id,eg.away_team_id)
                  ) OR EXISTS (
                    SELECT 1
                    FROM identity_overrides io
                    JOIN players ps ON ps.id=io.stats_player_id
                    WHERE io.active=1 AND io.prop_player_id=pps.player_id
                      AND ps.team_id IN (eg.home_team_id,eg.away_team_id)
                  ) THEN 1 ELSE 0 END AS has_roster_identity
                FROM player_prop_snapshots pps
                JOIN players p ON p.id = pps.player_id
                JOIN games g ON g.id = pps.game_id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id = pps.game_id AND gsl.deleted_at IS NULL
                LEFT JOIN games eg ON eg.id = gsl.espn_game_id
                LEFT JOIN latest_projection lp ON lp.prop_snapshot_id = pps.id
                LEFT JOIN recommendations r ON r.projection_id = lp.projection_id
                LEFT JOIN outcomes o ON o.prop_snapshot_id = pps.id
                WHERE pps.source != 'bovada_experimental'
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
    row_reasons = {int(row["prop_snapshot_id"]): _reason(row) for row in rows}
    eligible = [row for row in rows if row.get("outcome_id") or row_reasons[int(row["prop_snapshot_id"])] == "missing_actual_stat"]
    graded = [row for row in rows if row.get("outcome_id")]
    voided = [row for row in rows if row_reasons[int(row["prop_snapshot_id"])] in VOID_REASONS]
    missing_log_groups: dict[tuple[str, str], dict[str, Any]] = {}
    with connect() as conn:
        for row in rows:
            if row_reasons[int(row["prop_snapshot_id"])] != "missing_player_log" or not row.get("espn_game_id"):
                continue
            override_rows = conn.execute(
                """
                SELECT io.stats_player_id
                FROM identity_overrides io
                JOIN player_game_logs pgl ON pgl.player_id=io.stats_player_id
                WHERE io.active=1 AND io.prop_player_id=? AND pgl.game_id=?
                GROUP BY io.stats_player_id
                """,
                (row.get("player_id"), row.get("espn_game_id")),
            ).fetchall()
            normalized_candidates = conn.execute(
                """
                SELECT p.id,p.name
                FROM player_game_logs pgl
                JOIN players p ON p.id=pgl.player_id
                WHERE pgl.game_id=? AND p.normalized_name=?
                GROUP BY p.id,p.name
                """,
                (row.get("espn_game_id"), row.get("player_normalized_name")),
            ).fetchall()
            if len(override_rows) == 1 or len(normalized_candidates) == 1:
                classification = "identity_mismatch"
            elif len(override_rows) > 1 or len(normalized_candidates) > 1:
                classification = "ambiguous_candidate"
            else:
                classification = "no_box_score_appearance"
            key = (classification, str(row.get("player_name") or "unknown"))
            group = missing_log_groups.setdefault(
                key,
                {
                    "classification": classification,
                    "player_name": row.get("player_name"),
                    "prop_count": 0,
                    "game_ids": set(),
                    "example_prop_snapshot_ids": [],
                },
            )
            group["prop_count"] += 1
            group["game_ids"].add(row.get("game_id"))
            if len(group["example_prop_snapshot_ids"]) < 5:
                group["example_prop_snapshot_ids"].append(row.get("prop_snapshot_id"))
    reasons: dict[str, int] = {}
    examples: list[dict[str, Any]] = []
    for row in rows:
        reason = row_reasons[int(row["prop_snapshot_id"])]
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
            "voided": len(voided),
            "settled": graded_count + len(voided),
            "unreconciled": sum(reason == "unreconciled" for reason in row_reasons.values()),
            "skipped": sum(reasons.values()),
        },
        "by_reason": [{"reason": key, "count": value} for key, value in sorted(reasons.items(), key=lambda item: item[1], reverse=True)],
        "by_market": list(by_market.values()),
        "by_sync_run": list(by_sync.values()),
        "examples": examples,
        "missing_player_log_groups": [
            {**group, "game_ids": sorted(game_id for game_id in group["game_ids"] if game_id is not None)}
            for group in sorted(missing_log_groups.values(), key=lambda item: item["prop_count"], reverse=True)
        ],
    }
