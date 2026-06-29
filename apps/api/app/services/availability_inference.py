from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import _latest_prop_player_rows, normalize_name
from .injuries import freshness_status, latest_availability, upsert_status_snapshot


def _latest_official_report() -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(
            conn.execute(
                """
                SELECT *
                FROM injury_reports
                WHERE source = 'wnba_official'
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        )


def _payload(report: dict[str, Any]) -> dict[str, Any]:
    try:
        loaded = json.loads(report.get("raw_payload_json") or "{}")
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _covered_teams(report: dict[str, Any]) -> set[str]:
    payload = _payload(report)
    candidates = payload.get("covered_teams") or payload.get("teams_covered") or payload.get("team_coverage") or []
    teams: set[str] = set()
    if isinstance(candidates, list):
        for value in candidates:
            if isinstance(value, str):
                teams.add(normalize_name(value))
            elif isinstance(value, dict):
                teams.add(normalize_name(value.get("team") or value.get("team_name") or value.get("name")))

    # Older parser output did not record explicit coverage. Treat teams with
    # fresh official rows as covered, but leave all other teams unknown.
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT DISTINCT team_name
                FROM player_status_snapshots
                WHERE source = 'wnba_official'
                  AND team_name IS NOT NULL
                  AND fetched_at >= ?
                """,
                (report["fetched_at"],),
            ).fetchall()
        )
    for row in rows:
        teams.add(normalize_name(row.get("team_name")))
    return {team for team in teams if team}


def _listed_players(report: dict[str, Any]) -> set[str]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT source_player_name
                FROM player_status_snapshots
                WHERE source = 'wnba_official'
                  AND fetched_at >= ?
                """,
                (report["fetched_at"],),
            ).fetchall()
        )
    return {normalize_name(row.get("source_player_name")) for row in rows if row.get("source_player_name")}


def infer_current_board_availability() -> dict[str, Any]:
    report = _latest_official_report()
    warnings: list[str] = []
    if report is None:
        return {
            "status": "warning",
            "inferred_count": 0,
            "players_left_unknown": 0,
            "teams_without_confirmed_report_coverage": [],
            "parser_confidence": 0.0,
            "warnings": ["No official injury report has been fetched."],
        }

    freshness = freshness_status(report.get("fetched_at"), report.get("report_date"))
    payload = _payload(report)
    parser_confidence = float(payload.get("parser_confidence") or (0.8 if payload.get("parsed_rows") else 0.0))
    if freshness != "fresh":
        return {
            "status": "warning",
            "report_id": report.get("id"),
            "inferred_count": 0,
            "players_left_unknown": len(_latest_prop_player_rows()),
            "teams_without_confirmed_report_coverage": [],
            "parser_confidence": parser_confidence,
            "warnings": [f"Latest official injury report is {freshness}; availability inference skipped."],
        }

    covered_teams = _covered_teams(report)
    listed_players = _listed_players(report)
    inferred: list[dict[str, Any]] = []
    left_unknown: list[dict[str, Any]] = []
    uncovered_teams: set[str] = set()
    now = datetime.now(timezone.utc).isoformat()

    for player in _latest_prop_player_rows():
        prop_player_id = int(player["prop_player_id"])
        player_name = str(player.get("prop_player_name") or "")
        team_name = player.get("prop_team_name")
        team_key = normalize_name(team_name)
        existing = latest_availability(prop_player_id)
        if existing.get("source") == "manual":
            left_unknown.append({"prop_player_id": prop_player_id, "player_name": player_name, "reason": "manual_status_override"})
            continue
        if existing.get("source") == "official_report_absence" and existing.get("freshness_status") == "fresh":
            left_unknown.append({"prop_player_id": prop_player_id, "player_name": player_name, "reason": "already_inferred_available"})
            continue
        if existing.get("player_status") not in {None, "unknown", "available"} and existing.get("source") == "wnba_official":
            left_unknown.append({"prop_player_id": prop_player_id, "player_name": player_name, "reason": "listed_on_official_report"})
            continue
        if normalize_name(player_name) in listed_players:
            left_unknown.append({"prop_player_id": prop_player_id, "player_name": player_name, "reason": "listed_on_official_report"})
            continue
        if not team_key or team_key not in covered_teams:
            if team_name:
                uncovered_teams.add(str(team_name))
            left_unknown.append({"prop_player_id": prop_player_id, "player_name": player_name, "reason": "team_not_confirmed_covered"})
            continue
        inferred.append(
            upsert_status_snapshot(
                player_name=player_name,
                team_name=team_name,
                status="available",
                source="official_report_absence",
                report_date=report.get("report_date"),
                fetched_at=now,
                confidence=parser_confidence,
                note="inferred_not_listed",
                raw_payload={
                    "report_id": report.get("id"),
                    "source": "official_report_absence",
                    "reason": "fresh_official_report_team_covered_player_not_listed",
                },
            )
        )

    if not covered_teams:
        warnings.append("Latest official injury report has no confirmed team coverage metadata; inference was limited.")
    return {
        "status": "success" if inferred else "warning",
        "report_id": report.get("id"),
        "inferred_count": len(inferred),
        "players_left_unknown": len(left_unknown),
        "teams_without_confirmed_report_coverage": sorted(uncovered_teams),
        "parser_confidence": parser_confidence,
        "inferred": inferred,
        "left_unknown": left_unknown[:100],
        "warnings": warnings,
    }
