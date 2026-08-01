from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player
from app.services.grading_audit import grading_coverage
from app.services.matchup_context import classify_player_role
from app.services.model_quality import _diagnostic_metric, _role_key
from app.services.odds_api import _insert_projection
from app.services.probability_calibration import apply_isotonic, fit_isotonic, rebuild_probability_calibration
from app.services.projections import project_prop
from app.services.projections import project_prop_v3_1
from app.services.context_adjustment_profiles import rebuild_context_adjustment_profiles


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v089.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _logs(
    player_id: int,
    minutes: list[float],
    *,
    points: int = 16,
    rebounds: int = 7,
    assists: int = 3,
    turnovers: int = 2,
    starts: list[int] | None = None,
) -> None:
    starts = starts or [1] * len(minutes)
    with connect() as conn:
        for index, minute_value in enumerate(minutes, start=1):
            game = conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                VALUES ('test', ?, 'WNBA', ?, 'Home', 'Away', 'final')
                """,
                (f"v089-log-{player_id}-{index}", f"2026-06-{index:02d}"),
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  minutes, points, rebounds, assists, steals, blocks, turnovers, started,
                  three_pointers_made, three_pointers_attempted, field_goals_made,
                  field_goals_attempted, free_throws_made, free_throws_attempted
                ) VALUES (?, ?, 'test', ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, 2, 5, 6, 13, 2, 3)
                """,
                (
                    player_id,
                    int(game.lastrowid),
                    f"v089-log-{player_id}-{index}",
                    str(player_id),
                    f"2026-06-{index:02d}",
                    minute_value,
                    points,
                    rebounds,
                    assists,
                    turnovers,
                    starts[index - 1],
                ),
            )


def _snapshot(player_id: int, game_id: int = 1, prop_type: str = "player_points", line: float = 15.5) -> dict:
    return {
        "id": 1,
        "player_id": player_id,
        "game_id": game_id,
        "prop_type": prop_type,
        "line_value": line,
        "over_price": -110,
        "under_price": -110,
        "bookmaker": "Test Book",
    }


def test_v089_schema_is_additive(temp_db: Path) -> None:
    with connect() as conn:
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        player_columns = {row["name"] for row in conn.execute("PRAGMA table_info(players)").fetchall()}
        projection_columns = {row["name"] for row in conn.execute("PRAGMA table_info(prop_projections)").fetchall()}
    assert {"probability_calibration_profiles", "shadow_projection_snapshots", "projection_context_adjustment_profiles"}.issubset(tables)
    assert {"position_name", "position_abbreviation"}.issubset(player_columns)
    assert {"raw_probability_more", "empirical_probability_more", "calibrated_probability_more"}.issubset(projection_columns)


def test_grading_coverage_uses_linked_espn_final_status(temp_db: Path) -> None:
    player_id = ensure_player("test", "coverage-player", "Coverage Player")
    with connect() as conn:
        odds_game = conn.execute(
            "INSERT INTO games(source, source_event_id, sport, home_team, away_team, status) VALUES ('the_odds_api', 'odds-final', 'WNBA', 'Home', 'Away', 'scheduled')"
        )
        espn_game = conn.execute(
            "INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status) VALUES ('espn', 'espn-final', 'WNBA', '2026-07-08', 'Home', 'Away', 'final')"
        )
        conn.execute(
            "INSERT INTO game_source_links(odds_game_id, espn_game_id, match_method, confidence) VALUES (?, ?, 'home_away', 0.99)",
            (int(odds_game.lastrowid), int(espn_game.lastrowid)),
        )
        prop = conn.execute(
            """
            INSERT INTO player_prop_snapshots(source, bookmaker, game_id, player_id, prop_type, line_value, market_key)
            VALUES ('test', 'Book', ?, ?, 'player_points', 15.5, 'player_points')
            """,
            (int(odds_game.lastrowid), player_id),
        )
        projection = conn.execute(
            """
            INSERT INTO prop_projections(prop_snapshot_id, model_version, projected_mean, prob_over, prob_under, confidence, inputs_hash)
            VALUES (?, 'player_history_v3', 17, 0.6, 0.4, 70, 'coverage')
            """,
            (int(prop.lastrowid),),
        )
        recommendation = conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test')",
            (int(projection.lastrowid),),
        )
        outcome = conn.execute(
            "INSERT INTO outcomes(prop_snapshot_id, actual_value, result, graded_at) VALUES (?, 18, 'hit', CURRENT_TIMESTAMP)",
            (int(prop.lastrowid),),
        )
        conn.execute(
            "INSERT INTO graded_results(recommendation_id, outcome_id, hit, projection_error) VALUES (?, ?, 1, 1)",
            (int(recommendation.lastrowid), int(outcome.lastrowid)),
        )
    summary = grading_coverage()["summary"]
    assert summary["eligible_for_grading"] == 1
    assert summary["graded"] == 1
    assert summary["coverage_rate"] == 1.0


def test_position_aware_role_keeps_center_in_frontcourt(temp_db: Path) -> None:
    player_id = ensure_player("test", "center-player", "Test Center")
    with connect() as conn:
        conn.execute("UPDATE players SET position_name='Center', position_abbreviation='C' WHERE id=?", (player_id,))
    _logs(player_id, [28] * 10, rebounds=9, assists=3, turnovers=3)
    role = classify_player_role(player_id)
    assert role["role"] == "stretch_big"
    assert role["position"]["abbreviation"] == "C"


def test_dominant_scorer_is_not_secondary_handler(temp_db: Path) -> None:
    player_id = ensure_player("test", "scorer-player", "Scorer Player")
    _logs(player_id, [32] * 10, points=24, rebounds=4, assists=3, turnovers=3)
    role = classify_player_role(player_id)
    assert role["role"] == "wing_scorer"
    assert role["role_scores"]["scorer"] > role["role_scores"]["handler"]


def test_v3_1_blowlout_minutes_are_a_deterministic_mixture(temp_db: Path) -> None:
    player_id = ensure_player("test", "mixture-player", "Mixture Player")
    _logs(player_id, [34, 35, 34, 36, 35, 34, 35, 36, 34, 35], points=18)
    context = {"game_context": {"spread": -15, "team_implied_total": 86}}
    first = project_prop_v3_1(_snapshot(player_id), context=context)
    second = project_prop_v3_1(_snapshot(player_id), context=context)
    assert first is not None and second is not None
    scenarios = first.evidence["minutes_scenarios"]
    assert scenarios["active"] is True
    assert scenarios["blowout_rotation"]["weight"] == pytest.approx(0.18)
    assert scenarios["expected_minutes"] < scenarios["normal_rotation"]["minutes"]
    assert first.projected_mean == second.projected_mean
    assert not any(item.get("type") == "blowout_minutes" for item in first.evidence["minutes_projection"]["adjustments"])


def test_context_profiles_remain_shadow_below_thresholds(temp_db: Path) -> None:
    result = rebuild_context_adjustment_profiles(dry_run=True)
    assert result["active_profiles"] == 0
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM projection_context_adjustment_profiles").fetchone()[0] == 0


def test_v3_1_applies_only_active_learned_context_profiles(temp_db: Path) -> None:
    player_id = ensure_player("test", "profile-player", "Profile Player")
    _logs(player_id, [30] * 10, points=18)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO projection_context_adjustment_profiles(
              model_version,factor,segment,market_family,sample_count,game_date_count,
              residual_mean,shrinkage,adjustment_percent,active
            ) VALUES ('player_history_v3','matchup','favorable','points',100,12,-0.03,0.7,0.03,1)
            """
        )
    context = {"role_matchup_context": {"rating": "favorable", "player_role": {"role": "wing_scorer"}}}
    projection = project_prop_v3_1(_snapshot(player_id), context=context)
    assert projection is not None
    learned = [item for item in projection.evidence["mean_adjustments"] if item["type"] == "learned_matchup"]
    assert learned and learned[0]["percent"] == pytest.approx(0.03)


def test_minutes_regime_adjustment_is_confirmed_and_bounded(temp_db: Path) -> None:
    player_id = ensure_player("test", "regime-player", "Regime Player")
    _logs(player_id, [24, 24, 24, 24, 24, 34, 35, 36], starts=[0, 0, 0, 0, 0, 1, 1, 1])
    projection = project_prop(_snapshot(player_id))
    regime = projection.evidence["minutes_projection"]["regime"]
    assert projection.model_version == "player_history_v3"
    assert regime["detected"] is True
    assert regime["confirmed"] is True
    assert 0 < regime["adjustment"] <= 4


def test_v3_uses_the_analytical_probability_directly(temp_db: Path) -> None:
    """The empirical residual hybrid was removed after being measured.

    Blending a proportion drawn from at most twenty games (standard error around
    0.11) at roughly equal weight with the analytical estimate degraded Brier by
    0.0030, date-bootstrap CI [+0.0001, +0.0063], and it was worse in all eight
    market families with no exception. The stored fields remain so the shape of a
    projection is unchanged; they now carry the analytical value.
    """
    player_id = ensure_player("test", "probability-player", "Probability Player")
    _logs(player_id, [30] * 10, points=18)
    projection = project_prop(_snapshot(player_id, line=16.5))
    probability = projection.evidence["probability_model"]
    assert probability["empirical"]["active"] is False
    assert probability["empirical"]["method"] == "analytical_only"
    assert projection.raw_probability_more is not None
    assert projection.empirical_probability_more == pytest.approx(projection.raw_probability_more)


def test_isotonic_fit_is_monotonic_and_sparse_profiles_stay_shadow(temp_db: Path) -> None:
    knots = fit_isotonic([(0.55, 1), (0.60, 1), (0.65, 0), (0.70, 0)])
    values = [apply_isotonic(probability, knots) for probability in (0.55, 0.60, 0.65, 0.70)]
    assert values == sorted(values)
    result = rebuild_probability_calibration(model_version="player_history_v3", dry_run=True)
    assert result["active_profiles"] == 0
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM probability_calibration_profiles").fetchone()[0] == 0


def test_probability_profile_stays_shadow_below_integrity_thresholds(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = []
    for date_index in range(8):
        for row_index in range(5):
            rows.append(
                {
                    "game_date": f"2026-06-{date_index + 1:02d}",
                    "game_id": date_index + 1,
                    "player_id": row_index + 1,
                    "prop_snapshot_id": date_index * 10 + row_index,
                    "prop_type": "player_points",
                    "market_family": "points",
                    "side": "MORE",
                    "label": "LEAN",
                    "confidence": 70,
                    "probability": 0.58 + row_index * 0.01,
                    "hit": (date_index + row_index) % 2,
                }
            )
    monkeypatch.setattr("app.services.probability_calibration._training_rows", lambda _model_version: rows)
    result = rebuild_probability_calibration(model_version="player_history_v3", dry_run=True)
    assert result["active_profiles"] == 0
    assert result["game_date_count"] == 8


def test_diagnostics_only_attribute_drivers_to_actual_misses(temp_db: Path) -> None:
    metric = _diagnostic_metric(
        [
            {"hit": 1, "projection_error": 8, "minutes_error": 7, "minutes_driven_miss": False, "rate_driven_miss": False},
            {"hit": 0, "projection_error": 8, "minutes_error": 7, "minutes_driven_miss": True, "rate_driven_miss": False},
        ]
    )
    assert metric["minutes_driven_misses"] == 1
    assert metric["rate_driven_misses"] == 0
    assert _role_key({"role": "frontcourt_rebounder", "rates": {"rebounds": 9}}) == "frontcourt_rebounder"


def test_odds_projection_writes_v3_active_and_v2_v31_shadows(temp_db: Path) -> None:
    player_id = ensure_player("test", "shadow-player", "Shadow Player")
    _logs(player_id, [30] * 10)
    with connect() as conn:
        game = conn.execute(
            "INSERT INTO games(source, source_event_id, sport, home_team, away_team, status) VALUES ('test', 'shadow-game', 'WNBA', 'Home', 'Away', 'scheduled')"
        )
        prop = conn.execute(
            """
            INSERT INTO player_prop_snapshots(source, bookmaker, game_id, player_id, prop_type, line_value, over_price, under_price, market_key)
            VALUES ('test', 'Book', ?, ?, 'player_points', 15.5, -110, -110, 'player_points')
            """,
            (int(game.lastrowid), player_id),
        )
        prop_id = int(prop.lastrowid)
    _insert_projection(prop_id)
    with connect() as conn:
        active = conn.execute("SELECT model_version FROM prop_projections WHERE prop_snapshot_id=?", (prop_id,)).fetchone()
        shadows = {row["model_version"] for row in conn.execute("SELECT model_version FROM shadow_projection_snapshots WHERE prop_snapshot_id=?", (prop_id,)).fetchall()}
    assert active["model_version"] == "player_history_v3"
    assert {"player_history_v2", "player_history_v3_1"}.issubset(shadows)
