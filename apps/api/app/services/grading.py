from __future__ import annotations

from typing import Any

from ..db import connect, rows_to_dicts, row_to_dict
from .stat_math import prop_type_to_stat_key, stat_value
from .grading_audit import SUPPORTED_MARKETS


FINAL_STATUSES = {"final", "post", "completed"}
POSTPONED_STATUSES = {"postponed", "postponed_game"}
CANCELLED_STATUSES = {"cancelled", "canceled", "cancelled_game", "canceled_game"}


def _find_player_log(odds_player_id: int, espn_game_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
              pgl.*,
              pstat.id AS stats_player_id,
              pstat.source_id AS stats_source_player_id,
              CASE WHEN pgl.player_id = ? THEN 'direct_player_id' ELSE 'normalized_name' END AS match_method,
              CASE WHEN pgl.player_id = ? THEN 1.0 ELSE 0.78 END AS match_confidence
            FROM players podds
            JOIN players pstat
              ON pstat.normalized_name = podds.normalized_name
             AND pstat.sport = podds.sport
            JOIN player_game_logs pgl
              ON pgl.player_id = pstat.id
             AND pgl.game_id = ?
            WHERE podds.id = ?
            ORDER BY CASE WHEN pgl.player_id = ? THEN 0 ELSE 1 END, pgl.id DESC
            LIMIT 1
            """,
            (odds_player_id, odds_player_id, espn_game_id, odds_player_id, odds_player_id),
        ).fetchone()
    return row_to_dict(row)


def _record_skip(
    prop_snapshot_id: int | None,
    odds_game_id: int | None,
    espn_game_id: int | None,
    reason: str,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO grading_skips(prop_snapshot_id, odds_game_id, espn_game_id, reason)
            VALUES (?, ?, ?, ?)
            """,
            (prop_snapshot_id, odds_game_id, espn_game_id, reason),
        )


def _missing_player_log_disposition(odds_player_id: int, espn_game_id: int) -> str:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT EXISTS (
              SELECT 1
              FROM players prop_player
              JOIN games eg ON eg.id=?
              JOIN players stats_player
                ON stats_player.normalized_name=prop_player.normalized_name
               AND stats_player.sport=prop_player.sport
               AND stats_player.source='espn'
               AND stats_player.team_id IN (eg.home_team_id,eg.away_team_id)
              WHERE prop_player.id=?
            ) OR EXISTS (
              SELECT 1
              FROM identity_overrides io
              JOIN games eg ON eg.id=?
              JOIN players stats_player ON stats_player.id=io.stats_player_id
              WHERE io.active=1 AND io.prop_player_id=?
                AND stats_player.team_id IN (eg.home_team_id,eg.away_team_id)
            ) AS roster_identity
            """,
            (espn_game_id, odds_player_id, espn_game_id, odds_player_id),
        ).fetchone()
    return "player_dnp_void" if row and bool(row["roster_identity"]) else "missing_player_log"


def grade_final_games() -> dict[str, Any]:
    graded = 0
    skipped: list[dict[str, Any]] = []
    with connect() as conn:
        conn.execute("DELETE FROM grading_skips")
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
                  pps.player_id,
                  pps.game_id AS odds_game_id,
                  pps.prop_type,
                  pps.line_value,
                  gsl.espn_game_id,
                  eg.status AS linked_game_status,
                  pp.projected_mean,
                  r.id AS recommendation_id,
                  r.side
                FROM player_prop_snapshots pps
                JOIN game_source_links gsl ON gsl.odds_game_id = pps.game_id AND gsl.deleted_at IS NULL
                JOIN games eg ON eg.id = gsl.espn_game_id
                LEFT JOIN latest_projection lp ON lp.prop_snapshot_id = pps.id
                LEFT JOIN prop_projections pp ON pp.id = lp.projection_id
                LEFT JOIN recommendations r ON r.projection_id = pp.id
                WHERE NOT EXISTS (
                  SELECT 1
                  FROM outcomes o
                  WHERE o.prop_snapshot_id = pps.id
                )
                  AND pps.source != 'bovada_experimental'
                ORDER BY pps.id ASC
                """
            ).fetchall()
        )

    for row in rows:
        linked_status = str(row.get("linked_game_status") or "").lower()
        if linked_status in POSTPONED_STATUSES:
            reason = "game_postponed_void"
            _record_skip(row["prop_snapshot_id"], row["odds_game_id"], row["espn_game_id"], reason)
            skipped.append({"prop_snapshot_id": row["prop_snapshot_id"], "reason": reason})
            continue
        if linked_status in CANCELLED_STATUSES:
            reason = "game_cancelled_void"
            _record_skip(row["prop_snapshot_id"], row["odds_game_id"], row["espn_game_id"], reason)
            skipped.append({"prop_snapshot_id": row["prop_snapshot_id"], "reason": reason})
            continue
        if linked_status not in FINAL_STATUSES:
            reason = "game_not_final"
            _record_skip(row["prop_snapshot_id"], row["odds_game_id"], row["espn_game_id"], reason)
            skipped.append({"prop_snapshot_id": row["prop_snapshot_id"], "reason": reason})
            continue
        log = _find_player_log(int(row["player_id"]), int(row["espn_game_id"]))
        if log is None:
            reason = _missing_player_log_disposition(int(row["player_id"]), int(row["espn_game_id"]))
            _record_skip(row["prop_snapshot_id"], row["odds_game_id"], row["espn_game_id"], reason)
            skipped.append({"prop_snapshot_id": row["prop_snapshot_id"], "reason": reason})
            continue
        if row.get("projected_mean") is None or row.get("recommendation_id") is None:
            reason = "missing_projection_or_recommendation"
            _record_skip(row["prop_snapshot_id"], row["odds_game_id"], row["espn_game_id"], reason)
            skipped.append({"prop_snapshot_id": row["prop_snapshot_id"], "reason": reason})
            continue

        stat_key = prop_type_to_stat_key(str(row["prop_type"]))
        if stat_key not in SUPPORTED_MARKETS:
            reason = "unsupported_market"
            _record_skip(row["prop_snapshot_id"], row["odds_game_id"], row["espn_game_id"], reason)
            skipped.append({"prop_snapshot_id": row["prop_snapshot_id"], "reason": reason})
            continue
        actual_value = stat_value(log, stat_key)
        line = float(row["line_value"])
        side = row.get("side")
        if actual_value == line:
            result = "push"
            hit = None
        elif side == "MORE":
            hit = 1 if actual_value > line else 0
            result = "hit" if hit else "miss"
        elif side == "LESS":
            hit = 1 if actual_value < line else 0
            result = "hit" if hit else "miss"
        else:
            hit = None
            result = "tracked"

        with connect() as conn:
            outcome = conn.execute(
                """
                INSERT INTO outcomes(prop_snapshot_id, actual_value, result, closing_line, graded_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (row["prop_snapshot_id"], actual_value, result, line),
            )
            outcome_id = int(outcome.lastrowid)
            projection_error = actual_value - float(row["projected_mean"])
            conn.execute(
                """
                INSERT INTO graded_results(
                  recommendation_id, outcome_id, hit, closing_line_value, projection_error
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (row["recommendation_id"], outcome_id, hit, line, projection_error),
            )
        graded += 1

    from .queries import results_summary

    return {
        "graded": graded,
        "skipped": len(skipped),
        "skipped_reasons": skipped[:100],
        "results": results_summary(),
    }
