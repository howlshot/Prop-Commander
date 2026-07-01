from __future__ import annotations

from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import match_provenance
from .injuries import UNAVAILABLE_STATUSES, UNRESOLVED_STATUSES, latest_availability
from .matchup_context import matchup_context_for_prop
from .stat_math import prop_type_to_stat_key
from .team_context import game_context, opponent_context_for_prop
from .team_repair import team_assignment_provenance


def _stats_player_id(player_id: int) -> int:
    provenance = match_provenance(player_id)
    return int(provenance.get("stats_player_id") or player_id)


def _latest_player_team(player_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT pgl.team_id, t.name AS team_name
            FROM player_game_logs pgl
            LEFT JOIN teams t ON t.id = pgl.team_id
            WHERE pgl.player_id = ?
            ORDER BY pgl.game_date DESC, pgl.id DESC
            LIMIT 1
            """,
            (player_id,),
        ).fetchone()
    return row_to_dict(row)


def _team_player_averages(team_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  p.id AS player_id,
                  p.name AS player_name,
                  AVG(pgl.minutes) AS minutes,
                  AVG(pgl.points) AS points,
                  AVG(pgl.rebounds) AS rebounds,
                  AVG(pgl.assists) AS assists,
                  COUNT(*) AS games
                FROM player_game_logs pgl
                JOIN players p ON p.id = pgl.player_id
                WHERE pgl.team_id = ?
                GROUP BY p.id, p.name
                HAVING games > 0
                """,
                (team_id,),
            ).fetchall()
        )
    return rows


def teammate_context_for_prop(detail: dict[str, Any], stats_player_id: int | None = None) -> dict[str, Any]:
    player_id = int(stats_player_id or detail.get("player_id") or 0)
    latest = _latest_player_team(player_id) if player_id else None
    if not latest or not latest.get("team_id"):
        return {
            "out_teammates": [],
            "questionable_teammates": [],
            "impact_teammates": [],
            "notes": ["Teammate context unavailable because player team could not be matched."],
            "confidence_adjustment": -2,
        }
    team_id = int(latest["team_id"])
    players = _team_player_averages(team_id)
    top_minutes = {row["player_id"] for row in sorted(players, key=lambda row: row.get("minutes") or 0, reverse=True)[:4]}
    top_points = {row["player_id"] for row in sorted(players, key=lambda row: row.get("points") or 0, reverse=True)[:4]}
    stat_key = prop_type_to_stat_key(str(detail.get("prop_type")))
    context_stat = "rebounds" if stat_key in {"rebounds", "pr", "ra", "pra"} else "assists"
    top_context = {row["player_id"] for row in sorted(players, key=lambda row: row.get(context_stat) or 0, reverse=True)[:4]}
    impact_ids = {
        int(row["player_id"])
        for row in players
        if int(row["player_id"]) != player_id
        and ((row.get("minutes") or 0) >= 22 or row["player_id"] in top_minutes or row["player_id"] in top_points or row["player_id"] in top_context)
    }
    statuses = []
    with connect() as conn:
        if impact_ids:
            placeholders = ",".join("?" for _ in impact_ids)
            statuses = rows_to_dicts(
                conn.execute(
                    f"""
                    WITH latest AS (
                      SELECT MAX(id) AS id
                      FROM player_status_snapshots
                      WHERE player_id IN ({placeholders})
                      GROUP BY player_id
                    )
                    SELECT pss.*, p.name AS player_name
                    FROM latest
                    JOIN player_status_snapshots pss ON pss.id = latest.id
                    JOIN players p ON p.id = pss.player_id
                    """,
                    tuple(impact_ids),
                ).fetchall()
            )
    out_teammates = [row for row in statuses if row["status"] in UNAVAILABLE_STATUSES]
    questionable_teammates = [row for row in statuses if row["status"] in UNRESOLVED_STATUSES]
    notes: list[str] = []
    for row in out_teammates[:3]:
        notes.append(f"{row['player_name']} is {row['status']}; role context may change.")
    for row in questionable_teammates[:3]:
        notes.append(f"{row['player_name']} is {row['status']}; team role context is unresolved.")
    confidence_adjustment = -4 * len(questionable_teammates[:2])
    return {
        "out_teammates": out_teammates,
        "questionable_teammates": questionable_teammates,
        "impact_teammates": [
            row for row in players if int(row["player_id"]) in impact_ids
        ][:8],
        "notes": notes,
        "confidence_adjustment": confidence_adjustment,
    }


def _context_chips(context: dict[str, Any]) -> list[dict[str, str]]:
    chips: list[dict[str, str]] = []
    availability = context["availability"]
    if availability["player_status"] != "unknown":
        chips.append({"tone": "danger" if availability["player_status"] in UNAVAILABLE_STATUSES else "warning", "text": availability["player_status"]})
    if availability["freshness_status"] == "policy_default":
        chips.append({"tone": "warning", "text": "assumed available"})
    elif availability["freshness_status"] != "fresh":
        chips.append({"tone": "warning", "text": f"injury {availability['freshness_status']}"})
    if context["teammate_context"]["out_teammates"]:
        chips.append({"tone": "warning", "text": "key teammate out"})
    if context["teammate_context"]["questionable_teammates"]:
        chips.append({"tone": "warning", "text": "teammate uncertain"})
    opponent_notes = context["opponent_context"].get("notes") or []
    if opponent_notes:
        chips.append({"tone": "info", "text": opponent_notes[0]})
    role_matchup = context.get("role_matchup_context") or {}
    if role_matchup.get("rating") and role_matchup.get("rating") != "unknown":
        chips.append({"tone": "info", "text": f"matchup {role_matchup['rating']}"})
    return chips[:4]


def context_adjustments(context: dict[str, Any]) -> dict[str, Any]:
    availability = context["availability"]
    confidence = 0
    notes: list[str] = []
    risks: list[str] = []
    status = availability["player_status"]
    if status in UNAVAILABLE_STATUSES:
        confidence -= 60
        risks.append(f"Player is {status}; prop is not actionable.")
    elif status in UNRESOLVED_STATUSES:
        confidence -= 12
        risks.append(f"Player status is {status}; availability is unresolved.")
    if availability["freshness_status"] in {"stale", "missing"}:
        confidence -= 4
        risks.append(f"Injury data is {availability['freshness_status']}.")
    teammate_adjustment = int(context["teammate_context"].get("confidence_adjustment") or 0)
    confidence += teammate_adjustment
    notes.extend(context["teammate_context"].get("notes") or [])
    opponent_adjustment = int(context["opponent_context"].get("confidence_adjustment") or 0)
    confidence += opponent_adjustment
    notes.extend((context["opponent_context"].get("notes") or [])[:2])
    role_matchup = context.get("role_matchup_context") or {}
    matchup_adjustment = int(role_matchup.get("confidence_adjustment") or 0)
    if role_matchup.get("rating") == "favorable":
        notes.append(role_matchup.get("fact") or "Role matchup is favorable.")
        confidence += matchup_adjustment
    elif role_matchup.get("rating") == "tough":
        risks.append(role_matchup.get("fact") or "Role matchup is tough.")
        confidence -= matchup_adjustment
    return {"confidence": confidence, "notes": notes, "risks": risks}


def prop_context(detail: dict[str, Any]) -> dict[str, Any]:
    player_id = int(detail.get("player_id") or 0)
    stats_id = _stats_player_id(player_id)
    latest_team = _latest_player_team(stats_id)
    assignment = team_assignment_provenance(player_id)
    player_team_name = (latest_team or {}).get("team_name") or assignment.get("team_name")
    game_id = int(detail["game_id"]) if detail.get("game_id") else None
    availability = latest_availability(player_id, game_id)
    if availability.get("player_status") == "unknown" and stats_id != player_id:
        availability = latest_availability(stats_id, game_id)
    teammate_context = teammate_context_for_prop(detail, stats_id)
    opponent_context = opponent_context_for_prop(detail, stats_id)
    role_matchup_context = matchup_context_for_prop(detail, stats_id)
    game = game_context(int(detail["game_id"]), player_team_name) if detail.get("game_id") else {}
    context = {
        "availability": availability,
        "teammate_context": teammate_context,
        "opponent_context": opponent_context,
        "role_matchup_context": role_matchup_context,
        "game_context": game,
    }
    context["context_adjustments"] = context_adjustments(context)
    context["context_chips"] = _context_chips(context)
    return context
