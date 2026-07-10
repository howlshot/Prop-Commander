from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player
from app.services.model_quality import projection_diagnostics
from app.services.projections import project_prop_v2


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_test.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _log_player(player_id: int, minutes: list[float], points: int = 18, rebounds: int = 6, assists: int = 4, threes: int = 2, three_attempts: int = 5) -> None:
    with connect() as conn:
        for index, minute_value in enumerate(minutes):
            cur = conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                VALUES ('test', ?, 'WNBA', ?, 'Home', 'Away', 'final')
                """,
                (f"v2-game-{player_id}-{index}", f"2026-06-{index + 1:02d}"),
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  minutes, points, rebounds, assists, steals, blocks, turnovers,
                  three_pointers_made, three_pointers_attempted, field_goals_made,
                  field_goals_attempted, free_throws_made, free_throws_attempted
                )
                VALUES (?, ?, 'test', ?, ?, ?, ?, ?, ?, ?, 1, 1, 2, ?, ?, 7, 14, 2, 3)
                """,
                (
                    player_id,
                    int(cur.lastrowid),
                    f"v2-game-{player_id}-{index}",
                    str(player_id),
                    f"2026-06-{index + 1:02d}",
                    minute_value,
                    points,
                    rebounds,
                    assists,
                    threes,
                    three_attempts,
                ),
            )


def _snapshot(player_id: int, prop_type: str = "player_points", line: float = 15.5) -> dict:
    return {
        "id": 1,
        "player_id": player_id,
        "prop_type": prop_type,
        "line_value": line,
        "over_price": -110,
        "under_price": -110,
        "bookmaker": "Test Book",
    }


def test_minutes_v2_fixed_blend_and_outlier_limit(temp_db: Path) -> None:
    player_id = ensure_player("test", "minutes-v2", "Minutes V2")
    _log_player(player_id, [30, 30, 30, 30, 30, 30, 30, 30, 30, 45])

    projection = project_prop_v2(_snapshot(player_id))

    assert projection.model_version == "player_history_v2"
    minutes = projection.evidence["minutes_projection"]
    assert minutes["projected"] == pytest.approx(33.075)
    assert minutes["minutes_confidence"] < 90
    assert "outlier" in " ".join(minutes["warnings"]).lower()


def test_combo_props_use_component_projection(temp_db: Path) -> None:
    player_id = ensure_player("test", "combo-v2", "Combo V2")
    _log_player(player_id, [30] * 10, points=20, rebounds=7, assists=5)

    projection = project_prop_v2(_snapshot(player_id, prop_type="player_points_rebounds_assists", line=28.5))

    component = projection.evidence["component_projection"]
    assert component["kind"] == "component_sum"
    assert component["mean"] == pytest.approx(32.0)
    assert set(component["components"]) == {"points", "rebounds", "assists"}


def test_threes_use_attempt_volume_and_make_rate(temp_db: Path) -> None:
    player_id = ensure_player("test", "threes-v2", "Threes V2")
    _log_player(player_id, [30] * 10, threes=3, three_attempts=6)

    projection = project_prop_v2(_snapshot(player_id, prop_type="player_threes", line=2.5))

    component = projection.evidence["component_projection"]
    assert component["kind"] == "three_attempts_make_rate"
    assert component["components"]["three_point_attempts"] == pytest.approx(6.0)
    assert component["components"]["make_rate"] == pytest.approx(0.5)
    assert component["mean"] == pytest.approx(3.0)


def test_context_mean_adjustments_are_bounded_and_unresolved_status_is_uncertainty_only(temp_db: Path) -> None:
    player_id = ensure_player("test", "context-v2", "Context V2")
    _log_player(player_id, [30] * 10, points=20)
    baseline = project_prop_v2(_snapshot(player_id, line=18.5))
    context = {
        "role_matchup_context": {"rating": "favorable", "fact": "Opponent allows high points to this role.", "allowance": {"season_sample_size": 10}},
        "game_context": {"team_implied_total": 85, "spread": 4, "total": 166},
        "teammate_context": {"out_teammates": [{"player_name": "Starter"}], "questionable_teammates": [{"player_name": "Reserve"}]},
    }

    adjusted = project_prop_v2(_snapshot(player_id, line=18.5), context=context)
    adjustment_types = {item["type"] for item in adjusted.evidence["mean_adjustments"]}

    assert adjusted.projected_mean > baseline.projected_mean
    assert adjusted.projected_mean <= baseline.projected_mean * 1.12 + 0.1
    assert {"role_matchup", "game_environment", "teammate_out"}.issubset(adjustment_types)
    assert "Unresolved impact teammate status" in " ".join(adjusted.evidence["projection_diagnostics"]["warnings"])


def test_projection_diagnostics_empty_shape(temp_db: Path) -> None:
    diagnostics = projection_diagnostics()

    assert diagnostics["summary"]["graded_count"] == 0
    assert diagnostics["by_model_version"] == []
    assert diagnostics["large_edge_examples"] == []
