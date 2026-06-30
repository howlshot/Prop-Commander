from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player, ensure_team
from app.services.injuries import latest_availability, manual_status
from app.services.queries import dashboard_grouped


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v072.db"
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
                VALUES ('the_odds_api', 'policy-game', 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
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
                    (f"espn-policy-{index}", f"2026-05-{25 + index:02d}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  team_id, opponent_team_id, minutes, points, rebounds, assists
                )
                VALUES (?, ?, 'espn', ?, 'policy-player', ?, ?, ?, 31, 20, 5, 4)
                """,
                (player_id, game_id, f"espn-policy-{index}", f"2026-05-{25 + index:02d}", team_id, opp_id),
            )


def _prop(game_id: int, player_id: int, sync_id: int) -> int:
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
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )
        return prop_id


def _ready_fixture() -> int:
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "odds-policy", "Policy Player", team_id)
    _log(player_id)
    _prop(_game(), player_id, _sync())
    return player_id


def test_policy_default_assumes_missing_status_available_without_writing_rows(temp_db: Path) -> None:
    player_id = _ready_fixture()
    availability = latest_availability(player_id)
    assert availability["player_status"] == "available"
    assert availability["freshness_status"] == "policy_default"
    assert availability["source"] == "availability_default_policy"
    assert availability["policy_default"] is True
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM player_status_snapshots").fetchone()[0] == 0


def test_strict_policy_preserves_unknown_blocking(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    player_id = _ready_fixture()
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "strict_unknown_blocks")
    availability = latest_availability(player_id)
    assert availability["player_status"] == "unknown"
    assert availability["freshness_status"] == "missing"
    grouped = dashboard_grouped()
    assert grouped["summary"]["ready_markets"] == 0
    assert grouped["blockers"]["counts"]["unknown_availability"] == 1


def test_policy_default_can_unlock_ready_edge(temp_db: Path) -> None:
    _ready_fixture()
    grouped = dashboard_grouped()
    assert grouped["summary"]["policy_default_availability_markets"] == 1
    assert grouped["summary"]["ready_markets"] == 1
    assert len(grouped["ready_edges"]) == 1
    assert grouped["ready_edges"][0]["availability"]["freshness_status"] == "policy_default"
    assert any("assume" in alert["message"] for alert in grouped["alerts"])


def test_explicit_unavailable_status_overrides_policy_default(temp_db: Path) -> None:
    player_id = _ready_fixture()
    manual_status({"player_name": "Policy Player", "team_name": "New York Liberty", "status": "out"})
    availability = latest_availability(player_id)
    assert availability["player_status"] == "out"
    grouped = dashboard_grouped()
    assert grouped["summary"]["unavailable_markets"] == 1
    assert len(grouped["ready_edges"]) == 0
