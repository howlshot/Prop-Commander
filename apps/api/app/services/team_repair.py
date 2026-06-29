from __future__ import annotations

import json
from collections import Counter
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import ensure_team, match_provenance, normalize_name
from .repair_summary import readiness_impact, readiness_snapshot


def _current_board_players() -> list[dict[str, Any]]:
    with connect() as conn:
        sync = conn.execute(
            "SELECT * FROM source_sync_runs WHERE source = 'the_odds_api' AND status = 'success' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        clauses: list[str] = []
        params: list[Any] = []
        if sync:
            has_sync_rows = conn.execute(
                "SELECT 1 FROM player_prop_snapshots WHERE sync_run_id = ? LIMIT 1",
                (sync["id"],),
            ).fetchone()
            if has_sync_rows:
                clauses.append("pps.sync_run_id = ?")
                params.append(sync["id"])
            else:
                clauses.append("pps.ingested_at >= ?")
                params.append(sync["started_at"])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  p.id AS player_id,
                  p.name AS player_name,
                  p.normalized_name,
                  p.team_id,
                  COALESCE(t.name, p.team_assignment_team_name) AS team_name,
                  p.team_assignment_method,
                  p.team_assignment_confidence,
                  p.team_assignment_warnings_json,
                  MIN(pps.game_id) AS game_id,
                  COUNT(pps.id) AS prop_offer_count,
                  COUNT(DISTINCT pps.game_id) AS current_game_count,
                  COUNT(DISTINCT pps.prop_type) AS markets_affected,
                  MAX(g.home_team) AS home_team,
                  MAX(g.away_team) AS away_team,
                  MAX(g.away_team || ' @ ' || g.home_team) AS matchup
                FROM player_prop_snapshots pps
                JOIN players p ON p.id = pps.player_id
                LEFT JOIN teams t ON t.id = p.team_id
                LEFT JOIN games g ON g.id = pps.game_id
                {where}
                GROUP BY p.id
                ORDER BY p.name
                """,
                params,
            ).fetchall()
        )


def _latest_logged_team(stats_player_id: int | None) -> dict[str, Any] | None:
    if not stats_player_id:
        return None
    with connect() as conn:
        row = conn.execute(
            """
            SELECT pgl.team_id, t.name AS team_name, pgl.game_date, pgl.id AS log_id
            FROM player_game_logs pgl
            LEFT JOIN teams t ON t.id = pgl.team_id
            WHERE pgl.player_id = ? AND pgl.team_id IS NOT NULL
            ORDER BY pgl.game_date DESC, pgl.id DESC
            LIMIT 1
            """,
            (stats_player_id,),
        ).fetchone()
    return row_to_dict(row)


def _candidate_logged_teams(player_name: str) -> list[dict[str, Any]]:
    normalized = normalize_name(player_name)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  p.id AS stats_player_id,
                  p.name AS stats_player_name,
                  t.id AS team_id,
                  t.name AS team_name,
                  COUNT(pgl.id) AS logs_sample_size,
                  MAX(pgl.game_date) AS latest_game_date
                FROM players p
                JOIN player_game_logs pgl ON pgl.player_id = p.id
                JOIN teams t ON t.id = pgl.team_id
                WHERE p.normalized_name = ?
                GROUP BY p.id, p.name, t.id, t.name
                ORDER BY logs_sample_size DESC, latest_game_date DESC
                """,
                (normalized,),
            ).fetchall()
        )
    return rows


def _current_game_team(row: dict[str, Any], team_name: str | None) -> str | None:
    if not team_name:
        return None
    team_key = normalize_name(team_name)
    home = str(row.get("home_team") or "")
    away = str(row.get("away_team") or "")
    if team_key == normalize_name(home):
        return home
    if team_key == normalize_name(away):
        return away
    return None


def _assign_team(player_id: int, team_name: str, method: str, confidence: float, warnings: list[str] | None = None) -> int:
    team_id = ensure_team("the_odds_api", None, team_name)
    with connect() as conn:
        player = conn.execute("SELECT name, sport FROM players WHERE id = ?", (player_id,)).fetchone()
        conflict = None
        if player:
            conflict = conn.execute(
                """
                SELECT id
                FROM players
                WHERE name = ? AND sport = ? AND team_id = ? AND id != ?
                LIMIT 1
                """,
                (player["name"], player["sport"], team_id, player_id),
            ).fetchone()
        team_set = "team_id = ?," if conflict is None else "team_id = team_id,"
        params: tuple[Any, ...]
        params = (
            team_id,
            team_name,
            method,
            confidence,
            json.dumps([*(warnings or []), "team_id_not_updated_duplicate_player"] if conflict else warnings or []),
            player_id,
        )
        conn.execute(
            f"""
            UPDATE players
            SET {team_set}
                team_assignment_team_id = ?,
                team_assignment_team_name = ?,
                team_assignment_method = ?,
                team_assignment_confidence = ?,
                team_assignment_warnings_json = ?,
                team_assignment_updated_at = CURRENT_TIMESTAMP,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            ((team_id, *params) if conflict is None else params),
        )
    return team_id


def team_assignment_provenance(player_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
              p.team_id,
              p.team_assignment_team_id,
              p.team_assignment_team_name,
              COALESCE(t.name, p.team_assignment_team_name) AS team_name,
              p.team_assignment_method,
              p.team_assignment_confidence,
              p.team_assignment_warnings_json,
              p.team_assignment_updated_at
            FROM players p
            LEFT JOIN teams t ON t.id = p.team_id
            WHERE p.id = ?
            """,
            (player_id,),
        ).fetchone()
    data = row_to_dict(row) or {}
    try:
        warnings = json.loads(data.get("team_assignment_warnings_json") or "[]")
    except json.JSONDecodeError:
        warnings = []
    method = data.get("team_assignment_method")
    if data.get("team_id") and not method:
        method = "existing_player_team"
    return {
        "team_id": data.get("team_id"),
        "team_assignment_team_id": data.get("team_assignment_team_id"),
        "team_name": data.get("team_name"),
        "assignment_method": method,
        "assignment_confidence": data.get("team_assignment_confidence"),
        "assignment_updated_at": data.get("team_assignment_updated_at"),
        "warnings": warnings,
        "assigned": data.get("team_id") is not None,
    }


def _repair_row(row: dict[str, Any]) -> dict[str, Any]:
    player_id = int(row["player_id"])
    if row.get("team_id"):
        return {
            "player_id": player_id,
            "player_name": row.get("player_name"),
            "repaired": False,
            "reason": "already_assigned",
            "team_name": row.get("team_name"),
            "markets_affected": row.get("markets_affected") or 0,
        }
    if int(row.get("current_game_count") or 0) != 1:
        return {
            "player_id": player_id,
            "player_name": row.get("player_name"),
            "repaired": False,
            "reason": "ambiguous_current_games",
            "markets_affected": row.get("markets_affected") or 0,
        }

    provenance = match_provenance(player_id)
    stats_player_id = provenance.get("stats_player_id")
    logged_team = _latest_logged_team(int(stats_player_id)) if stats_player_id else None
    matched_game_team = _current_game_team(row, (logged_team or {}).get("team_name"))
    if matched_game_team and provenance.get("match_method") in {"manual_override", "source_id", "team_name", "normalized_name"}:
        confidence = 1.0 if provenance.get("match_method") in {"manual_override", "source_id"} else 0.9
        _assign_team(player_id, matched_game_team, f"matched_logged_team:{provenance.get('match_method')}", confidence)
        return {
            "player_id": player_id,
            "player_name": row.get("player_name"),
            "repaired": True,
            "reason": "matched_logged_team",
            "method": f"matched_logged_team:{provenance.get('match_method')}",
            "confidence": confidence,
            "team_name": matched_game_team,
            "markets_affected": row.get("markets_affected") or 0,
        }
    if logged_team and not matched_game_team:
        return {
            "player_id": player_id,
            "player_name": row.get("player_name"),
            "repaired": False,
            "reason": "stats_team_not_current_game",
            "stats_team_name": logged_team.get("team_name"),
            "markets_affected": row.get("markets_affected") or 0,
        }

    candidates = _candidate_logged_teams(str(row.get("player_name") or ""))
    current_game_candidates = [candidate for candidate in candidates if _current_game_team(row, candidate.get("team_name"))]
    team_names = {normalize_name(candidate.get("team_name")) for candidate in current_game_candidates}
    if len(current_game_candidates) == 1 and len(team_names) == 1:
        team_name = str(_current_game_team(row, current_game_candidates[0].get("team_name")))
        _assign_team(player_id, team_name, "single_logged_game_team_candidate", 0.86)
        return {
            "player_id": player_id,
            "player_name": row.get("player_name"),
            "repaired": True,
            "reason": "single_logged_game_team_candidate",
            "method": "single_logged_game_team_candidate",
            "confidence": 0.86,
            "team_name": team_name,
            "markets_affected": row.get("markets_affected") or 0,
        }
    if len(current_game_candidates) > 1 or len(team_names) > 1:
        reason = "ambiguous_candidates"
    elif candidates:
        reason = "off_game_candidates"
    elif not provenance.get("matched"):
        reason = "no_stats_match"
    else:
        reason = "no_logged_team"
    return {
        "player_id": player_id,
        "player_name": row.get("player_name"),
        "repaired": False,
        "reason": reason,
        "markets_affected": row.get("markets_affected") or 0,
    }


def repair_current_board_teams() -> dict[str, Any]:
    before = readiness_snapshot()
    rows = [_repair_row(row) for row in _current_board_players()]
    repaired = [row for row in rows if row.get("repaired")]
    skipped = [row for row in rows if not row.get("repaired") and row.get("reason") != "already_assigned"]
    skipped_counts = Counter(str(row.get("reason") or "unknown") for row in skipped)
    return {
        "players_repaired": len(repaired),
        "markets_repaired": sum(int(row.get("markets_affected") or 0) for row in repaired),
        "players_still_missing_team": len(skipped),
        "skipped_reasons": dict(skipped_counts),
        "warnings": [f"{len(skipped)} current-board players still need team review."] if skipped else [],
        "rows": rows,
        "readiness_impact": readiness_impact(before),
    }
