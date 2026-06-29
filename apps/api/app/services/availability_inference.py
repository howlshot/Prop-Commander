from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import _latest_prop_player_rows, normalize_name
from .injuries import freshness_status, latest_availability, upsert_status_snapshot
from .repair_summary import readiness_impact, readiness_snapshot

COVERAGE_CONFIDENCE_MIN = 0.75
PARSER_CONFIDENCE_MIN = 0.6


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


def _payload(report: dict[str, Any] | None) -> dict[str, Any]:
    if not report:
        return {}
    try:
        loaded = json.loads(report.get("raw_payload_json") or "{}")
    except json.JSONDecodeError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def report_coverage(report: dict[str, Any] | None = None) -> dict[str, Any]:
    report = report or _latest_official_report()
    payload = _payload(report)
    return {
        "report_id": (report or {}).get("id"),
        "report_date": payload.get("report_date") or (report or {}).get("report_date"),
        "fetched_at": (report or {}).get("fetched_at"),
        "teams_covered": payload.get("teams_covered") or payload.get("covered_teams") or [],
        "games_covered": payload.get("games_covered") or [],
        "parser_confidence": float(payload.get("parser_confidence") or (0.8 if payload.get("parsed_rows") else 0.0)),
        "coverage_confidence": float(payload.get("coverage_confidence") or 0.0),
        "warnings": payload.get("warnings") or [],
    }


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


def _listed_status_by_player(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM player_status_snapshots
                WHERE source = 'wnba_official'
                  AND fetched_at >= ?
                ORDER BY id DESC
                """,
                (report["fetched_at"],),
            ).fetchall()
        )
    return {normalize_name(row.get("source_player_name")): row for row in rows if row.get("source_player_name")}


def _game_is_covered(player: dict[str, Any], coverage: dict[str, Any]) -> bool:
    games = coverage.get("games_covered") or []
    if not games:
        return True
    matchup = normalize_name(player.get("matchup_hint"))
    for game in games:
        display = normalize_name((game or {}).get("display_name"))
        away = normalize_name((game or {}).get("away_team"))
        home = normalize_name((game or {}).get("home_team"))
        if display and display in matchup:
            return True
        if away and home and away in matchup and home in matchup:
            return True
    return False


def _base_decision(player: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    return {
        "player_id": int(player["prop_player_id"]),
        "prop_player_id": int(player["prop_player_id"]),
        "player_name": player.get("prop_player_name"),
        "team": player.get("prop_team_name"),
        "team_name": player.get("prop_team_name"),
        "game_id": player.get("game_id"),
        "matchup": player.get("matchup_hint"),
        "current_status": current.get("player_status") or "unknown",
        "status_source": current.get("source"),
        "freshness_status": current.get("freshness_status"),
        "markets_affected": player.get("markets_affected") or 0,
        "prop_offer_count": player.get("prop_offer_count") or 0,
        "inference_result": "skipped",
        "skip_reason": "unknown",
        "skip_details": "",
        "details": "",
    }


def availability_inference_decisions() -> dict[str, Any]:
    report = _latest_official_report()
    players = _latest_prop_player_rows()
    decisions: list[dict[str, Any]] = []
    warnings: list[str] = []
    if report is None:
        for player in players:
            current = latest_availability(int(player["prop_player_id"]))
            decision = _base_decision(player, current)
            decision.update(
                {
                    "skip_reason": "missing_report",
                    "skip_details": "No official injury report has been fetched.",
                    "details": "No official injury report has been fetched.",
                }
            )
            decisions.append(decision)
        return {
            "report": None,
            "coverage": report_coverage(None),
            "decisions": decisions,
            "warnings": ["No official injury report has been fetched."],
        }

    coverage = report_coverage(report)
    freshness = freshness_status(report.get("fetched_at"), coverage.get("report_date"))
    listed_players = _listed_players(report)
    listed_status = _listed_status_by_player(report)
    covered_teams = {normalize_name(team) for team in coverage.get("teams_covered") or []}

    if freshness != "fresh":
        warnings.append(f"Latest official injury report is {freshness}; availability inference skipped.")
    if coverage["parser_confidence"] < PARSER_CONFIDENCE_MIN:
        warnings.append("Official injury report parser confidence is too low for availability inference.")
    if coverage["coverage_confidence"] < COVERAGE_CONFIDENCE_MIN:
        warnings.append("Official injury report coverage confidence is too low for availability inference.")

    for player in players:
        prop_player_id = int(player["prop_player_id"])
        player_name = str(player.get("prop_player_name") or "")
        team_name = player.get("prop_team_name")
        team_key = normalize_name(team_name)
        name_key = normalize_name(player_name)
        current = latest_availability(prop_player_id)
        decision = _base_decision(player, current)

        if current.get("source") == "manual":
            decision.update(
                {
                    "skip_reason": "manual_status_exists",
                    "skip_details": "Manual availability status already exists and overrides inference.",
                    "details": "Manual availability status already exists and overrides inference.",
                }
            )
        elif current.get("source") == "official_report_absence" and current.get("freshness_status") == "fresh":
            decision.update(
                {
                    "inference_result": "inferred_available",
                    "skip_reason": None,
                    "skip_details": "Player already has a fresh inferred available status.",
                    "details": "Player already has a fresh inferred available status.",
                }
            )
        elif name_key in listed_players:
            listed = listed_status.get(name_key) or {}
            decision.update(
                {
                    "inference_result": "listed_status",
                    "skip_reason": "listed_on_report",
                    "skip_details": f"Player is listed on the official report as {listed.get('status') or 'unknown'}.",
                    "details": f"Player is listed on the official report as {listed.get('status') or 'unknown'}.",
                    "listed_status": listed.get("status"),
                }
            )
        elif freshness != "fresh":
            decision.update(
                {
                    "skip_reason": "report_stale",
                    "skip_details": f"Latest official injury report is {freshness}.",
                    "details": f"Latest official injury report is {freshness}.",
                }
            )
        elif coverage["parser_confidence"] < PARSER_CONFIDENCE_MIN:
            decision.update(
                {
                    "skip_reason": "parser_low_confidence",
                    "skip_details": "Parser confidence is below the inference threshold.",
                    "details": "Parser confidence is below the inference threshold.",
                }
            )
        elif coverage["coverage_confidence"] < COVERAGE_CONFIDENCE_MIN:
            decision.update(
                {
                    "skip_reason": "parser_low_confidence",
                    "skip_details": "Coverage confidence is below the inference threshold.",
                    "details": "Coverage confidence is below the inference threshold.",
                }
            )
        elif not team_key:
            decision.update(
                {
                    "skip_reason": "missing_team",
                    "skip_details": "Current-board player does not have a team for coverage matching.",
                    "details": "Current-board player does not have a team for coverage matching.",
                }
            )
        elif team_key not in covered_teams:
            decision.update(
                {
                    "skip_reason": "team_not_covered",
                    "skip_details": "The player's team is not confirmed covered by the official report.",
                    "details": "The player's team is not confirmed covered by the official report.",
                }
            )
        elif not _game_is_covered(player, coverage):
            decision.update(
                {
                    "skip_reason": "game_not_covered",
                    "skip_details": "The player's matchup is not confirmed covered by the official report.",
                    "details": "The player's matchup is not confirmed covered by the official report.",
                }
            )
        else:
            decision.update(
                {
                    "inference_result": "inferred_available",
                    "skip_reason": None,
                    "skip_details": "Fresh covered official report did not list this player.",
                    "details": "Fresh covered official report did not list this player.",
                }
            )
        decisions.append(decision)

    return {
        "report": {"id": report.get("id"), "fetched_at": report.get("fetched_at"), "report_date": coverage.get("report_date")},
        "coverage": coverage,
        "decisions": decisions,
        "warnings": warnings,
    }


def infer_current_board_availability() -> dict[str, Any]:
    before = readiness_snapshot()
    decision_result = availability_inference_decisions()
    inferred: list[dict[str, Any]] = []
    now = datetime.now(timezone.utc).isoformat()
    coverage = decision_result.get("coverage") or {}
    report = _latest_official_report()

    for decision in decision_result["decisions"]:
        if decision.get("inference_result") != "inferred_available" or decision.get("skip_reason"):
            continue
        if decision.get("status_source") == "official_report_absence":
            continue
        inferred.append(
            upsert_status_snapshot(
                player_name=str(decision.get("player_name") or ""),
                team_name=decision.get("team"),
                status="available",
                source="official_report_absence",
                report_date=coverage.get("report_date"),
                game_id=decision.get("game_id"),
                fetched_at=now,
                confidence=float(coverage.get("parser_confidence") or 0.0),
                note="inferred_not_listed",
                status_scope="game_day",
                raw_payload={
                    "report_id": (report or {}).get("id"),
                    "source": "official_report_absence",
                    "reason": "fresh_official_report_team_or_game_covered_player_not_listed",
                    "coverage": coverage,
                },
            )
        )

    skipped = [decision for decision in decision_result["decisions"] if decision.get("inference_result") != "inferred_available" or decision.get("skip_reason")]
    return {
        "status": "success" if inferred else "warning",
        "report_id": (report or {}).get("id"),
        "inferred_count": len(inferred),
        "players_left_unknown": len(skipped),
        "teams_without_confirmed_report_coverage": sorted(
            {
                str(decision.get("team"))
                for decision in skipped
                if decision.get("skip_reason") == "team_not_covered" and decision.get("team")
            }
        ),
        "parser_confidence": coverage.get("parser_confidence", 0.0),
        "coverage": coverage,
        "decisions": decision_result["decisions"],
        "inferred": inferred,
        "left_unknown": skipped[:100],
        "warnings": decision_result.get("warnings") or [],
        "readiness_impact": readiness_impact(before),
    }
