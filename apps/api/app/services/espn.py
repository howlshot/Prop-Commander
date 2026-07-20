from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx

from ..config import redact_url
from ..db import connect, json_dumps
from .entity_matching import ensure_player, ensure_team
from .game_reconciliation import reconcile_games
from .matchup_context import clear_matchup_context_cache
from .stat_math import parse_made_attempted, safe_float
from .stats_provider import StatRefreshResult


SOURCE = "espn"
BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba"
EXPECTED_LABELS = ["MIN", "PTS", "FG", "3PT", "FT", "REB", "AST", "TO", "STL", "BLK", "OREB", "DREB", "PF", "+/-"]


def _insert_sync_run(sync_type: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES (?, ?, ?, ?)",
            (SOURCE, sync_type, "running", "{}"),
        )
        return int(cur.lastrowid)


def _finish_sync_run(sync_run_id: int, status: str, message: str, metadata: dict[str, Any] | None = None) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE source_sync_runs
            SET status = ?, finished_at = CURRENT_TIMESTAMP, message = ?, metadata_json = ?
            WHERE id = ?
            """,
            (status, message, json_dumps(metadata or {}), sync_run_id),
        )


def _save_raw(sync_run_id: int, endpoint: str, request_url: str, response: httpx.Response) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO raw_api_responses(
              sync_run_id, source, endpoint, request_url_redacted, status_code,
              response_headers_json, quota_json, response_body, source_updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, '{}', ?, ?)
            """,
            (
                sync_run_id,
                SOURCE,
                endpoint,
                redact_url(request_url),
                response.status_code,
                json_dumps({"content-type": response.headers.get("content-type"), "date": response.headers.get("date")}),
                response.text,
                response.headers.get("date"),
            ),
        )
        return int(cur.lastrowid)


def _date_range(days: int) -> list[str]:
    today = datetime.now(UTC).date()
    safe_days = max(1, min(days, 45))
    return [(today - timedelta(days=offset)).strftime("%Y%m%d") for offset in range(safe_days)]


def _completed(event: dict[str, Any]) -> bool:
    return bool(event.get("status", {}).get("type", {}).get("completed"))


def normalize_espn_game_status(status_type: dict[str, Any] | None) -> str:
    status_type = status_type or {}
    nested_type = status_type.get("type")
    if isinstance(nested_type, dict):
        status_type = nested_type
    if status_type.get("completed"):
        return "final"
    text = " ".join(
        str(status_type.get(key) or "").lower()
        for key in ("name", "description", "detail", "shortDetail", "state")
    )
    if "postpon" in text:
        return "postponed"
    if "cancel" in text:
        return "cancelled"
    if status_type.get("state") == "in" or "in progress" in text:
        return "in_progress"
    return "scheduled"


def _competition(event: dict[str, Any]) -> dict[str, Any]:
    competitions = event.get("competitions") or []
    return competitions[0] if competitions else {}


def _competitor_context_from_summary(summary: dict[str, Any]) -> dict[str, dict[str, Any]]:
    header = summary.get("header", {})
    competitions = header.get("competitions") or []
    competitors = (competitions[0].get("competitors") if competitions else []) or []
    context: dict[str, dict[str, Any]] = {}
    for competitor in competitors:
        team = competitor.get("team", {})
        team_id = str(team.get("id") or "")
        context[team_id] = {
            "home_away": competitor.get("homeAway"),
            "score": int(safe_float(competitor.get("score"))),
            "winner": competitor.get("winner"),
        }
    return context


def _upsert_scoreboard_event(event: dict[str, Any]) -> int | None:
    competition = _competition(event)
    status = normalize_espn_game_status(competition.get("status", {}).get("type") or event.get("status", {}).get("type"))
    if status == "final":
        return None
    home_team_id = away_team_id = None
    home_team_name = away_team_name = None
    for competitor in competition.get("competitors") or []:
        team = competitor.get("team") or {}
        team_id = ensure_team(
            SOURCE,
            str(team.get("id") or ""),
            team.get("displayName") or team.get("name") or "Unknown",
            team.get("abbreviation"),
        )
        if competitor.get("homeAway") == "home":
            home_team_id = team_id
            home_team_name = team.get("displayName") or team.get("name")
        else:
            away_team_id = team_id
            away_team_name = team.get("displayName") or team.get("name")
    event_id = str(event.get("id") or "")
    if not event_id:
        return None
    commence_time = competition.get("date") or event.get("date")
    game_date = str(commence_time or "")[:10] or None
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(
              source, source_event_id, sport, commence_time, game_date, home_team, away_team,
              home_team_id, away_team_id, status, updated_at
            )
            VALUES (?, ?, 'WNBA', ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source, source_event_id) DO UPDATE SET
              commence_time=excluded.commence_time, game_date=excluded.game_date,
              home_team=excluded.home_team, away_team=excluded.away_team,
              home_team_id=excluded.home_team_id, away_team_id=excluded.away_team_id,
              status=excluded.status, updated_at=CURRENT_TIMESTAMP
            """,
            (
                SOURCE,
                event_id,
                commence_time,
                game_date,
                home_team_name,
                away_team_name,
                home_team_id,
                away_team_id,
                status,
            ),
        )
        row = conn.execute(
            "SELECT id FROM games WHERE source=? AND source_event_id=?",
            (SOURCE, event_id),
        ).fetchone()
    return int(row["id"]) if row else None


def _upsert_game_from_summary(event_id: str, summary: dict[str, Any]) -> tuple[int, dict[str, int]]:
    header = summary.get("header", {})
    competition = (header.get("competitions") or [{}])[0]
    competitors = competition.get("competitors") or []
    team_ids: dict[str, int] = {}
    home_team_id = None
    away_team_id = None
    home_team_name = None
    away_team_name = None
    home_score = None
    away_score = None
    for competitor in competitors:
        team = competitor.get("team", {})
        team_id = ensure_team(SOURCE, str(team.get("id") or ""), team.get("displayName") or team.get("name") or "Unknown", team.get("abbreviation"))
        team_ids[str(team.get("id") or "")] = team_id
        if competitor.get("homeAway") == "home":
            home_team_id = team_id
            home_team_name = team.get("displayName")
            home_score = int(safe_float(competitor.get("score")))
        else:
            away_team_id = team_id
            away_team_name = team.get("displayName")
            away_score = int(safe_float(competitor.get("score")))
    game_date = (competition.get("date") or header.get("competitions", [{}])[0].get("date") or header.get("season", {}).get("year") or "")[:10]
    status_type = competition.get("status", {}).get("type", {})
    status = normalize_espn_game_status(status_type)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(
              source, source_event_id, sport, commence_time, game_date, home_team, away_team,
              home_team_id, away_team_id, home_score, away_score, final_score, status, updated_at
            )
            VALUES (?, ?, 'WNBA', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source, source_event_id) DO UPDATE SET
              commence_time=excluded.commence_time, game_date=excluded.game_date,
              home_team=excluded.home_team, away_team=excluded.away_team,
              home_team_id=excluded.home_team_id, away_team_id=excluded.away_team_id,
              home_score=excluded.home_score, away_score=excluded.away_score,
              final_score=excluded.final_score, status=excluded.status,
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                SOURCE,
                event_id,
                competition.get("date"),
                game_date,
                home_team_name,
                away_team_name,
                home_team_id,
                away_team_id,
                home_score,
                away_score,
                f"{away_score}-{home_score}" if away_score is not None and home_score is not None else None,
                status,
            ),
        )
        row = conn.execute("SELECT id FROM games WHERE source = ? AND source_event_id = ?", (SOURCE, event_id)).fetchone()
    return int(row["id"]), team_ids


def _label_map(labels: list[Any] | None, stats: list[Any]) -> tuple[dict[str, Any] | None, list[str]]:
    warnings: list[str] = []
    normalized = [str(label).strip().upper() for label in labels or []]
    if normalized:
        values = {label: stats[index] if index < len(stats) else None for index, label in enumerate(normalized)}
        required = {"MIN", "PTS", "FG", "3PT", "FT", "REB", "AST", "TO", "STL", "BLK"}
        missing = sorted(required - set(values))
        if missing:
            warnings.append(f"ESPN stat labels missing required fields: {', '.join(missing)}.")
            return None, warnings
        return values, warnings
    if len(stats) < len(EXPECTED_LABELS):
        warnings.append("ESPN stat labels unavailable and stat row is shorter than the validated fallback order.")
        return None, warnings
    warnings.append("ESPN stat labels unavailable; used validated fallback order.")
    return {label: stats[index] for index, label in enumerate(EXPECTED_LABELS)}, warnings


def _log_values(stats: list[Any], labels: list[Any] | None = None) -> tuple[dict[str, Any] | None, list[str]]:
    values_by_label, warnings = _label_map(labels, stats)
    if values_by_label is None:
        return None, warnings
    fg_made, fg_att = parse_made_attempted(values_by_label.get("FG"))
    threes_made, threes_att = parse_made_attempted(values_by_label.get("3PT"))
    ft_made, ft_att = parse_made_attempted(values_by_label.get("FT"))
    return {
        "minutes": safe_float(values_by_label.get("MIN")),
        "points": int(safe_float(values_by_label.get("PTS"))),
        "field_goals_made": fg_made,
        "field_goals_attempted": fg_att,
        "three_pointers_made": threes_made,
        "three_pointers_attempted": threes_att,
        "free_throws_made": ft_made,
        "free_throws_attempted": ft_att,
        "rebounds": int(safe_float(values_by_label.get("REB"))),
        "assists": int(safe_float(values_by_label.get("AST"))),
        "turnovers": int(safe_float(values_by_label.get("TO"))),
        "steals": int(safe_float(values_by_label.get("STL"))),
        "blocks": int(safe_float(values_by_label.get("BLK"))),
        "offensive_rebounds": int(safe_float(values_by_label.get("OREB"))),
        "defensive_rebounds": int(safe_float(values_by_label.get("DREB"))),
        "personal_fouls": int(safe_float(values_by_label.get("PF"))),
        "plus_minus": safe_float(values_by_label.get("+/-")),
    }, warnings


def _normalize_summary(event_id: str, summary: dict[str, Any]) -> dict[str, int]:
    game_id, team_ids = _upsert_game_from_summary(event_id, summary)
    context = _competitor_context_from_summary(summary)
    log_count = 0
    warnings: list[str] = []
    for team_group in summary.get("boxscore", {}).get("players", []):
        team = team_group.get("team", {})
        source_team_id = str(team.get("id") or "")
        team_id = team_ids.get(source_team_id) or ensure_team(
            SOURCE,
            source_team_id,
            team.get("displayName") or team.get("name") or "Unknown",
            team.get("abbreviation"),
        )
        opponent_team_id = next((tid for sid, tid in team_ids.items() if sid != source_team_id), None)
        home_away = context.get(source_team_id, {}).get("home_away")
        for stat_group in team_group.get("statistics", []):
            labels = stat_group.get("labels") or stat_group.get("names")
            for athlete_row in stat_group.get("athletes", []):
                if athlete_row.get("didNotPlay"):
                    continue
                athlete = athlete_row.get("athlete", {})
                source_player_id = str(athlete.get("id") or "")
                player_name = athlete.get("displayName") or athlete.get("shortName")
                if not source_player_id or not player_name:
                    continue
                values, parse_warnings = _log_values(athlete_row.get("stats") or [], labels)
                warnings.extend(f"Event {event_id} {player_name}: {warning}" for warning in parse_warnings)
                if values is None:
                    continue
                player_id = ensure_player(SOURCE, source_player_id, player_name, team_id)
                position = athlete.get("position") or {}
                with connect() as conn:
                    if position:
                        conn.execute(
                            """
                            UPDATE players
                            SET position_name = COALESCE(?, position_name),
                                position_abbreviation = COALESCE(?, position_abbreviation),
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = ?
                            """,
                            (
                                position.get("displayName") or position.get("name"),
                                position.get("abbreviation"),
                                player_id,
                            ),
                        )
                    conn.execute(
                        """
                        INSERT INTO player_game_logs(
                          game_id, source_game_id, player_id, source_player_id, team_id, opponent_team_id,
                          game_date, home_away, started, minutes, points, rebounds, offensive_rebounds,
                          defensive_rebounds, assists, steals, blocks, turnovers, personal_fouls,
                          field_goals_made, field_goals_attempted, three_pointers_made,
                          three_pointers_attempted, free_throws_made, free_throws_attempted,
                          plus_minus, source, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, (SELECT game_date FROM games WHERE id = ?), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(source, source_game_id, source_player_id) DO UPDATE SET
                          game_id=excluded.game_id, player_id=excluded.player_id, team_id=excluded.team_id,
                          opponent_team_id=excluded.opponent_team_id, game_date=excluded.game_date,
                          home_away=excluded.home_away, started=excluded.started, minutes=excluded.minutes,
                          points=excluded.points, rebounds=excluded.rebounds,
                          offensive_rebounds=excluded.offensive_rebounds, defensive_rebounds=excluded.defensive_rebounds,
                          assists=excluded.assists, steals=excluded.steals, blocks=excluded.blocks,
                          turnovers=excluded.turnovers, personal_fouls=excluded.personal_fouls,
                          field_goals_made=excluded.field_goals_made, field_goals_attempted=excluded.field_goals_attempted,
                          three_pointers_made=excluded.three_pointers_made, three_pointers_attempted=excluded.three_pointers_attempted,
                          free_throws_made=excluded.free_throws_made, free_throws_attempted=excluded.free_throws_attempted,
                          plus_minus=excluded.plus_minus, updated_at=CURRENT_TIMESTAMP
                        """,
                        (
                            game_id,
                            event_id,
                            player_id,
                            source_player_id,
                            team_id,
                            opponent_team_id,
                            game_id,
                            home_away,
                            1 if athlete_row.get("starter") else 0,
                            values["minutes"],
                            values["points"],
                            values["rebounds"],
                            values["offensive_rebounds"],
                            values["defensive_rebounds"],
                            values["assists"],
                            values["steals"],
                            values["blocks"],
                            values["turnovers"],
                            values["personal_fouls"],
                            values["field_goals_made"],
                            values["field_goals_attempted"],
                            values["three_pointers_made"],
                            values["three_pointers_attempted"],
                            values["free_throws_made"],
                            values["free_throws_attempted"],
                            values["plus_minus"],
                            SOURCE,
                        ),
                    )
                log_count += 1
    return {"games_upserted": 1, "logs_upserted": log_count, "warnings": warnings}


async def refresh_recent(days: int = 45) -> dict[str, Any]:
    sync_run_id = _insert_sync_run("stats_recent")
    result = StatRefreshResult(source=SOURCE, sync_run_id=sync_run_id)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            event_ids: set[str] = set()
            for date_text in _date_range(days):
                response = await client.get(f"{BASE_URL}/scoreboard", params={"dates": date_text})
                _save_raw(sync_run_id, "scoreboard", str(response.request.url), response)
                result.raw_responses += 1
                response.raise_for_status()
                payload = response.json()
                for event in payload.get("events", []):
                    result.games_seen += 1
                    if _completed(event):
                        event_ids.add(str(event.get("id")))
                    elif _upsert_scoreboard_event(event) is not None:
                        result.games_upserted += 1

            for event_id in sorted(event_ids):
                response = await client.get(f"{BASE_URL}/summary", params={"event": event_id})
                _save_raw(sync_run_id, "summary", str(response.request.url), response)
                result.raw_responses += 1
                response.raise_for_status()
                try:
                    counts = _normalize_summary(event_id, response.json())
                    result.games_upserted += counts["games_upserted"]
                    result.logs_upserted += counts["logs_upserted"]
                    result.warnings.extend(counts.get("warnings", []))
                except Exception as exc:
                    result.warnings.append(f"Failed to normalize ESPN event {event_id}: {exc}")

        clear_matchup_context_cache()
        reconciliation = reconcile_games()
        result.warnings.extend(reconciliation.get("warnings", []))
        message = f"ESPN stat refresh upserted {result.games_upserted} games and {result.logs_upserted} player logs."
        payload = result.as_dict()
        payload["reconciliation"] = reconciliation
        _finish_sync_run(sync_run_id, "success", message, payload)
        return payload
    except Exception as exc:
        result.warnings.append(str(exc))
        _finish_sync_run(sync_run_id, "failed", str(exc), result.as_dict())
        raise
