from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.db import connect, init_db, json_dumps
from app.services.availability_inference import availability_inference_decisions, infer_current_board_availability
from app.services.entity_matching import ensure_player, ensure_team, verify_safe_identity_reviews
from app.services.injuries import (
    availability_review_queue,
    latest_availability,
    mark_review_statuses,
    parse_report_coverage,
    update_status_snapshot,
)
from app.services.queries import dashboard_grouped


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v042.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )


def _game(home: str = "New York Liberty", away: str = "Las Vegas Aces", *, start_offset_hours: int = 24) -> int:
    start = (datetime.now(timezone.utc) + timedelta(hours=start_offset_hours)).isoformat()
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES ('the_odds_api', 'book', 'Book')")
        book_id = int(conn.execute("SELECT id FROM bookmakers WHERE bookmaker_key = 'book'").fetchone()["id"])
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', ?, 'WNBA', ?, ?, ?, ?, 'scheduled')
                """,
                (f"{away}-{home}-{start_offset_hours}", start, start[:10], home, away),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id, bookmaker_id, market_key, outcome_name, point, price, source_updated_at)
            VALUES
              (?, ?, 'spreads', ?, -3.5, -110, ?),
              (?, ?, 'spreads', ?, 3.5, -110, ?),
              (?, ?, 'totals', 'Over', 166.5, -110, ?),
              (?, ?, 'totals', 'Under', 166.5, -110, ?)
            """,
            (game_id, book_id, home, start, game_id, book_id, away, start, game_id, book_id, start, game_id, book_id, start),
        )
        return game_id


def _prop(game_id: int, player_id: int, sync_id: int, *, label: str = "PLAY") -> int:
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 10.5, -110, -110, 'player_points', ?)
                """,
                (game_id, player_id, sync_id),
            ).lastrowid
        )
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id, model_version, projected_mean, projected_median,
                  prob_over, prob_under, probability_more, probability_less,
                  fair_line, confidence, inputs_hash
                )
                VALUES (?, 'player_history_v1', 13, 13, 0.59, 0.41, 0.59, 0.41, 13, 70, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, ?, 'MORE', 'test edge')",
            (projection_id, label),
        )
        return prop_id


def _logs(player_id: int) -> None:
    team_id = ensure_team("espn", "ny", "New York Liberty")
    opp_id = ensure_team("espn", "lv", "Las Vegas Aces")
    with connect() as conn:
        for index in range(5):
            game_id = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                    VALUES ('espn', ?, 'WNBA', ?, 'New York Liberty', 'Las Vegas Aces', 'final')
                    """,
                    (f"espn-{player_id}-{index}", f"2026-06-{10 + index:02d}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  team_id, opponent_team_id, minutes, points, rebounds, assists
                )
                VALUES (?, ?, 'espn', ?, ?, ?, ?, ?, 31, 20, 5, 4)
                """,
                (player_id, game_id, f"espn-{player_id}-{index}", f"espn-{player_id}", f"2026-06-{10 + index:02d}", team_id, opp_id),
            )


def _report(
    *,
    teams: list[str],
    games: list[dict[str, str]] | None = None,
    parser_confidence: float = 0.9,
    coverage_confidence: float = 0.9,
    fetched_at: str | None = None,
) -> int:
    fetched_at = fetched_at or datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO injury_reports(source, source_report_id, report_date, fetched_at, raw_text, raw_payload_json)
                VALUES ('wnba_official', 'test-report', ?, ?, 'report', ?)
                """,
                (
                    fetched_at[:10],
                    fetched_at,
                    json_dumps(
                        {
                            "parsed_rows": 1,
                            "teams_covered": teams,
                            "games_covered": games or [],
                            "parser_confidence": parser_confidence,
                            "coverage_confidence": coverage_confidence,
                        }
                    ),
                ),
            ).lastrowid
        )


def _current_player(name: str, team: str | None, sync_id: int, game_id: int) -> int:
    team_id = ensure_team("the_odds_api", team, team) if team else None
    player_id = ensure_player("the_odds_api", f"odds-{name}", name, team_id)
    _prop(game_id, player_id, sync_id)
    return player_id


def test_report_coverage_parser_extracts_date_teams_games_and_confidence(temp_db: Path) -> None:
    text = """
    WNBA Injury Report
    Report Date: June 29, 2026
    Games Covered: Las Vegas Aces @ New York Liberty
    New York Liberty  Listed Player  Questionable ankle
    """
    rows = [{"team_name": "New York Liberty", "player_name": "Listed Player", "status": "questionable"}]
    coverage = parse_report_coverage(text, rows, [])
    assert coverage["report_date"] == "2026-06-29"
    assert "New York Liberty" in coverage["teams_covered"]
    assert coverage["games_covered"][0]["display_name"] == "Las Vegas Aces @ New York Liberty"
    assert coverage["coverage_confidence"] >= 0.75


def test_inference_decision_rows_explain_skip_reasons(temp_db: Path) -> None:
    sync_id = _sync()
    game_id = _game()
    infer_player = _current_player("Infer Player", "New York Liberty", sync_id, game_id)
    listed_player = _current_player("Listed Player", "New York Liberty", sync_id, game_id)
    manual_player = _current_player("Manual Player", "New York Liberty", sync_id, game_id)
    uncovered_player = _current_player("Uncovered Player", "Seattle Storm", sync_id, game_id)
    missing_team_player = _current_player("Missing Team Player", None, sync_id, game_id)
    report_fetched_at = datetime.now(timezone.utc).isoformat()
    _report(teams=["New York Liberty"], fetched_at=report_fetched_at)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_status_snapshots(player_id, source, source_player_name, status, fetched_at, freshness_status, confidence)
            VALUES (?, 'wnba_official', 'Listed Player', 'questionable', ?, 'fresh', 0.9)
            """,
            (listed_player, report_fetched_at),
        )
        conn.execute(
            """
            INSERT INTO player_status_snapshots(player_id, source, source_player_name, status, fetched_at, freshness_status, confidence)
            VALUES (?, 'manual', 'Manual Player', 'out', CURRENT_TIMESTAMP, 'fresh', 1.0)
            """,
            (manual_player,),
        )

    decisions = {row["player_name"]: row for row in availability_inference_decisions()["decisions"]}
    assert decisions["Infer Player"]["inference_result"] == "inferred_available"
    assert decisions["Listed Player"]["skip_reason"] == "listed_on_report"
    assert decisions["Manual Player"]["skip_reason"] == "manual_status_exists"
    assert decisions["Uncovered Player"]["skip_reason"] == "team_not_covered"
    assert decisions["Missing Team Player"]["skip_reason"] == "missing_team"
    assert infer_player


def test_inference_blocks_stale_low_confidence_and_uncovered_games(temp_db: Path) -> None:
    sync_id = _sync()
    game_id = _game()
    _current_player("Game Blocked", "New York Liberty", sync_id, game_id)
    _report(
        teams=["New York Liberty"],
        games=[{"away_team": "Connecticut Sun", "home_team": "New York Liberty", "display_name": "Connecticut Sun @ New York Liberty"}],
    )
    decision = availability_inference_decisions()["decisions"][0]
    assert decision["skip_reason"] == "game_not_covered"

    with connect() as conn:
        conn.execute("DELETE FROM injury_reports")
    _report(teams=["New York Liberty"], parser_confidence=0.2)
    assert availability_inference_decisions()["decisions"][0]["skip_reason"] == "parser_low_confidence"

    with connect() as conn:
        conn.execute("DELETE FROM injury_reports")
    stale_time = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    _report(teams=["New York Liberty"], fetched_at=stale_time)
    assert availability_inference_decisions()["decisions"][0]["skip_reason"] == "report_stale"


def test_review_queue_surfaces_inference_skip_reasons(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "strict_unknown_blocks")
    sync_id = _sync()
    player_id = _current_player("Queue Player", "New York Liberty", sync_id, _game())
    queue = availability_review_queue()
    assert queue["rows"][0]["prop_player_id"] == player_id
    assert queue["rows"][0]["skip_reason"] == "missing_report"
    assert "coverage" in queue


def test_game_day_manual_status_expires_and_blocks_ready_edges(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "strict_unknown_blocks")
    sync_id = _sync()
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "odds-ready", "Ready Player", team_id)
    _logs(player_id)
    _prop(_game(), player_id, sync_id)

    marked = mark_review_statuses([player_id], "available")
    assert marked["updated_count"] == 1
    assert marked["updated"][0]["status_scope"] == "game_day"
    assert marked["readiness_impact"]["after"]["ready_edges"] == 1
    assert len(dashboard_grouped()["ready_edges"]) == 1

    update_status_snapshot(int(marked["updated"][0]["id"]), {"expires_at": "2026-01-01T00:00:00+00:00"})
    assert latest_availability(player_id)["freshness_status"] == "stale"
    assert len(dashboard_grouped()["ready_edges"]) == 0


def test_bulk_identity_verify_response_includes_readiness_impact(temp_db: Path) -> None:
    sync_id = _sync()
    prop_player = ensure_player("the_odds_api", "odds-review", "Review Player")
    stats_team = ensure_team("espn", "ny", "New York Liberty")
    stats_player = ensure_player("espn", "espn-review", "Review Player", stats_team)
    _logs(stats_player)
    _prop(_game(), prop_player, sync_id)

    result = verify_safe_identity_reviews()
    assert result["verified_count"] == 1
    assert "readiness_impact" in result
