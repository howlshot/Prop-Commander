from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db import connect, init_db, json_dumps
from app.services.availability_inference import infer_current_board_availability
from app.services.entity_matching import ensure_player, ensure_team, verify_safe_identity_reviews, verify_selected_identity_reviews
from app.services.injuries import clear_review_statuses, latest_availability, mark_review_statuses, manual_status
from app.services.ops import daily_prep_status, run_daily_prep
from app.services.queries import dashboard_grouped
from app.services.watchlist import list_watchlist_items, watch_ready_edges


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v041.db"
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


def _game(home: str = "New York Liberty", away: str = "Las Vegas Aces") -> int:
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES ('the_odds_api', 'book', 'Book')")
        book_id = int(conn.execute("SELECT id FROM bookmakers WHERE source = 'the_odds_api' AND bookmaker_key = 'book'").fetchone()["id"])
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', ?, 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', ?, ?, 'scheduled')
                """,
                (f"{away}-{home}", home, away),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id, bookmaker_id, market_key, outcome_name, point, price, source_updated_at)
            VALUES
              (?, ?, 'spreads', ?, -3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'spreads', ?, 3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Over', 166.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Under', 166.5, -110, '2026-06-01T00:00:00Z')
            """,
            (game_id, book_id, home, game_id, book_id, away, game_id, book_id, game_id, book_id),
        )
        return game_id


def _prop(game_id: int, player_id: int, sync_id: int, label: str = "PLAY") -> int:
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


def _log(player_id: int, source_player_id: str = "espn-player") -> None:
    team_id = ensure_team("espn", "ny", "New York Liberty")
    opp_id = ensure_team("espn", "lv", "Las Vegas Aces")
    with connect() as conn:
        for index in range(5):
            espn_game_id = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                    VALUES ('espn', ?, 'WNBA', ?, 'New York Liberty', 'Las Vegas Aces', 'final')
                    """,
                    (f"espn-{player_id}-{index}", f"2026-05-{25 + index:02d}"),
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
                (player_id, espn_game_id, f"espn-{player_id}-{index}", source_player_id, f"2026-05-{25 + index:02d}", team_id, opp_id),
            )


def _latest_report(*, covered_teams: list[str], parsed_rows: int = 1) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO injury_reports(source, source_report_id, report_date, fetched_at, raw_text, raw_payload_json)
            VALUES ('wnba_official', 'test-report', '2026-06-01', CURRENT_TIMESTAMP, 'report', ?)
            """,
            (
                json_dumps(
                    {
                        "parsed_rows": parsed_rows,
                        "covered_teams": covered_teams,
                        "teams_covered": covered_teams,
                        "parser_confidence": 0.9,
                        "coverage_confidence": 0.85,
                    }
                ),
            ),
        )


def _ready_fixture() -> tuple[int, int, int]:
    sync_id = _sync()
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "odds-player", "Ready Player", team_id)
    _log(player_id)
    game_id = _game()
    prop_id = _prop(game_id, player_id, sync_id, label="PLAY")
    manual_status({"player_name": "Ready Player", "team_name": "New York Liberty", "status": "available"})
    return player_id, game_id, prop_id


def test_daily_prep_status_and_ready_edge_queue(temp_db: Path) -> None:
    _ready_fixture()
    status = daily_prep_status()
    assert status["readiness"]["ready_edge_count"] == 1
    assert status["availability"]["review_count"] == 0
    grouped = dashboard_grouped()
    assert len(grouped["ready_edges"]) == 1
    assert grouped["top_edges"][0]["readiness"]["actionable"] is True


def test_bulk_safe_identity_verification_selected_and_all(temp_db: Path) -> None:
    sync_id = _sync()
    prop_team = ensure_team("the_odds_api", "ny", "New York Liberty")
    prop_player = ensure_player("the_odds_api", "odds-review", "Review Player", prop_team)
    stats_team = ensure_team("espn", "ny", "New York Liberty")
    stats_player = ensure_player("espn", "espn-review", "Review Player", stats_team)
    _log(stats_player, "espn-review")
    _prop(_game(), prop_player, sync_id)

    selected = verify_selected_identity_reviews([prop_player], verified_by="test")
    assert selected["verified_count"] == 1
    assert selected["skipped_count"] == 0
    assert verify_safe_identity_reviews()["verified_count"] == 0


def test_availability_inference_safe_paths(temp_db: Path) -> None:
    sync_id = _sync()
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "odds-infer", "Inference Player", team_id)
    _prop(_game(), player_id, sync_id)
    _latest_report(covered_teams=["New York Liberty"])

    result = infer_current_board_availability()
    assert result["inferred_count"] == 1
    availability = latest_availability(player_id)
    assert availability["player_status"] == "available"
    assert availability["source"] == "official_report_absence"


def test_availability_inference_blocks_listed_manual_stale_and_uncovered(temp_db: Path) -> None:
    sync_id = _sync()
    ny = ensure_team("the_odds_api", "ny", "New York Liberty")
    lv = ensure_team("the_odds_api", "lv", "Las Vegas Aces")
    listed = ensure_player("the_odds_api", "listed", "Listed Player", ny)
    manual = ensure_player("the_odds_api", "manual", "Manual Player", ny)
    uncovered = ensure_player("the_odds_api", "uncovered", "Uncovered Player", lv)
    game_id = _game()
    _prop(game_id, listed, sync_id)
    _prop(game_id, manual, sync_id)
    _prop(game_id, uncovered, sync_id)
    _latest_report(covered_teams=["New York Liberty"])
    manual_status({"player_name": "Manual Player", "team_name": "New York Liberty", "status": "questionable"})
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_status_snapshots(player_id, source, source_player_name, team_id, team_name, status, fetched_at, freshness_status, confidence)
            VALUES (?, 'wnba_official', 'Listed Player', ?, 'New York Liberty', 'out', CURRENT_TIMESTAMP, 'fresh', 0.9)
            """,
            (listed, ny),
        )

    result = infer_current_board_availability()
    assert result["inferred_count"] == 0
    reasons = {row["skip_reason"] for row in result["left_unknown"]}
    assert {"listed_on_report", "manual_status_exists", "team_not_covered"}.issubset(reasons)


def test_bulk_availability_mark_and_clear(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "strict_unknown_blocks")
    sync_id = _sync()
    player_id = ensure_player("the_odds_api", "bulk", "Bulk Player")
    _prop(_game(), player_id, sync_id)

    marked = mark_review_statuses([player_id], "available")
    assert marked["updated_count"] == 1
    assert "readiness_impact" in marked
    assert latest_availability(player_id)["player_status"] == "available"
    cleared = clear_review_statuses([player_id])
    assert cleared["cleared_count"] == 1
    assert "readiness_impact" in cleared
    assert latest_availability(player_id)["freshness_status"] == "stale"


def test_watch_ready_edges_and_duplicates(temp_db: Path) -> None:
    _ready_fixture()
    watched = watch_ready_edges(all_ready=True)
    assert watched["created_count"] == 1
    assert watched["duplicate_count"] == 0
    assert list_watchlist_items()["summary"]["active"] == 1
    duplicate = watch_ready_edges(all_ready=True)
    assert duplicate["created_count"] == 0
    assert duplicate["duplicate_count"] == 1


def test_run_daily_prep_partial_steps(temp_db: Path) -> None:
    _ready_fixture()
    result = asyncio.run(run_daily_prep(verify_safe_identities=True, watch_ready=True))
    assert result["ok"] is True
    assert "verify_safe_identities" in result["steps"]
    assert result["daily_prep"]["watchlist"]["active"] == 1
