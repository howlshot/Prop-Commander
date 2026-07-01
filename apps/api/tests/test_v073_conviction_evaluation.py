from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.conviction_evaluation import conviction_evaluation_run
from app.services.entity_matching import ensure_player, ensure_team
from app.services.model_quality import conviction_analytics
from app.services.queries import dashboard_grouped
from app.services.watchlist import list_watchlist_items


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v073.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )


def _game() -> int:
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES ('the_odds_api', 'book', 'Book')")
        book_id = int(conn.execute("SELECT id FROM bookmakers WHERE source = 'the_odds_api' AND bookmaker_key = 'book'").fetchone()["id"])
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', 'eval-game', 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id, bookmaker_id, market_key, outcome_name, point, price, source_updated_at)
            VALUES
              (?, ?, 'spreads', 'New York Liberty', -3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'spreads', 'Las Vegas Aces', 3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Over', 166.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Under', 166.5, -110, '2026-06-01T00:00:00Z')
            """,
            (game_id, book_id, game_id, book_id, game_id, book_id, game_id, book_id),
        )
        return game_id


def _log(player_id: int) -> None:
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
                    (f"espn-eval-{index}", f"2026-05-{25 + index:02d}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  team_id, opponent_team_id, minutes, points, rebounds, assists
                )
                VALUES (?, ?, 'espn', ?, 'eval-player', ?, ?, ?, 31, 20, 5, 4)
                """,
                (player_id, game_id, f"espn-eval-{index}", f"2026-05-{25 + index:02d}", team_id, opp_id),
            )


def _ready_fixture() -> None:
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "odds-eval", "Evaluation Player", team_id)
    _log(player_id)
    game_id = _game()
    sync_id = _sync()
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
                VALUES (?, 'player_history_v1', 15, 15, 0.64, 0.36, 0.64, 0.36, 15, 76, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )


def test_conviction_evaluation_dry_run_writes_nothing(temp_db: Path) -> None:
    _ready_fixture()
    result = conviction_evaluation_run(dry_run=True, watch_ready_edges=False, max_watch_count=3)
    assert result["coverage_summary"]["ready_edges"] == 1
    assert result["coverage_summary"]["selected_candidates"] == 1
    assert result["coverage_summary"]["policy_default_availability_candidates"] == 1
    assert result["created_count"] == 0
    assert list_watchlist_items()["summary"]["active"] == 0


def test_conviction_evaluation_endpoint_dry_run(temp_db: Path) -> None:
    _ready_fixture()
    with TestClient(app) as client:
        response = client.post("/api/model-quality/conviction-evaluation-run", json={"dry_run": True, "watch_ready_edges": False})
    assert response.status_code == 200
    payload = response.json()
    assert payload["coverage_summary"]["selected_candidates"] == 1
    assert payload["created_count"] == 0


def test_conviction_evaluation_create_preserves_at_watch_context(temp_db: Path) -> None:
    _ready_fixture()
    result = conviction_evaluation_run(dry_run=False, watch_ready_edges=True, max_watch_count=1)
    assert result["created_count"] == 1
    assert result["duplicate_count"] == 0
    item = result["items"][0]
    context = item["at_watch_context"]
    assert context["evaluation_sample"] is True
    assert context["conviction"]["label"] in {"lean", "play", "strong_play"}
    assert context["readiness"]["status"] == "ready"
    assert context["availability"]["source"] == "availability_default_policy"
    assert context["availability"]["freshness"] == "policy_default"
    assert context["availability"]["policy_default"] is True
    assert context["market_vs_model"]["model_probability"] is not None

    duplicate = conviction_evaluation_run(dry_run=False, watch_ready_edges=True, max_watch_count=1)
    assert duplicate["created_count"] == 0
    assert duplicate["duplicate_count"] == 1


def test_model_quality_conviction_segments_policy_default(temp_db: Path) -> None:
    _ready_fixture()
    dashboard_grouped()
    analytics = conviction_analytics()
    segments = {row["key"]: row for row in analytics["by_availability_segment"]}
    assert segments["policy_default_available"]["with_conviction"] == 1
    assert segments["policy_default_available"]["small_sample_warning"] is True
    assert "Availability-source segmentation starts with v0.7.3" in " ".join(analytics["warnings"])
