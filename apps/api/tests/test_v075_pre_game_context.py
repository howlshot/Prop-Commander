from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player, ensure_team
from app.services.injuries import manual_status
from app.services.pre_game_context import context_status, pre_game_context_refresh


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v075.db"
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
                VALUES ('the_odds_api', 'context-game', 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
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


def _logs(player_id: int, source_player_id: str, *, points: int, assists: int = 4, minutes: int = 32) -> None:
    team_id = ensure_team("espn", "lv", "Las Vegas Aces")
    opp_id = ensure_team("espn", "ny", "New York Liberty")
    with connect() as conn:
        for index in range(5):
            game_id = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                    VALUES ('espn', ?, 'WNBA', ?, 'New York Liberty', 'Las Vegas Aces', 'final')
                    """,
                    (f"espn-context-{source_player_id}-{index}", f"2026-05-{25 + index:02d}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  team_id, opponent_team_id, minutes, points, rebounds, assists
                )
                VALUES (?, ?, 'espn', ?, ?, ?, ?, ?, ?, ?, 6, ?)
                """,
                (
                    player_id,
                    game_id,
                    f"espn-context-{source_player_id}-{index}",
                    source_player_id,
                    f"2026-05-{25 + index:02d}",
                    team_id,
                    opp_id,
                    minutes,
                    points,
                    assists,
                ),
            )


def _fixture() -> tuple[int, int, int]:
    team_id = ensure_team("the_odds_api", "lv", "Las Vegas Aces")
    active_id = ensure_player("the_odds_api", "active-context", "Active Guard", team_id)
    absent_id = ensure_player("the_odds_api", "star-context", "Star Teammate", team_id)
    _logs(active_id, "active-context", points=17, assists=5)
    _logs(absent_id, "star-context", points=25, assists=4, minutes=35)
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
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 16.5, -110, -110, 'player_points', ?)
                """,
                (game_id, active_id, sync_id),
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
                VALUES (?, 'player_history_v1', 18, 18, 0.60, 0.40, 0.60, 0.40, 18, 72, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )
    manual_status({"player_name": "Star Teammate", "team_name": "Las Vegas Aces", "status": "out"})
    return game_id, active_id, absent_id


def test_context_refresh_dry_run_writes_no_rows(temp_db: Path) -> None:
    _fixture()
    result = asyncio.run(pre_game_context_refresh(include_ai=False, dry_run=True))
    assert result["dry_run"] is True
    assert result["players_checked"] == 1
    assert result["affected_props"] >= 1
    assert result["affected_teammates"]
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_refresh_runs").fetchone()[0] == 0


def test_context_refresh_writes_run_and_prop_impacts(temp_db: Path) -> None:
    _fixture()
    result = asyncio.run(pre_game_context_refresh(include_ai=False, dry_run=False))
    assert result["run_id"]
    assert result["status"] == "success"
    assert result["affected_props"] >= 1
    status = context_status()
    assert status["latestRun"]["id"] == result["run_id"]
    assert status["latestRun"]["affected_props"] >= 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_player_updates").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM context_prop_impacts").fetchone()[0] >= 1
