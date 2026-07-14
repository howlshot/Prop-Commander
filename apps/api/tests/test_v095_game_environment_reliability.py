from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.entity_matching import ensure_player
from app.services.game_environment_distribution import game_environment_distribution
from app.services.projection_v3_3 import (
    _blend_probability,
    project_prop_v3_3,
    store_v3_3_shadow,
)
from app.services.queries import prop_evidence


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v095.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _seed_history() -> tuple[int, int, int, int, int]:
    home_player = ensure_player("espn", "v095-home-player", "Home Player")
    away_player = ensure_player("espn", "v095-away-player", "Away Player")
    with connect() as conn:
        home_team = conn.execute(
            "INSERT INTO teams(name,abbreviation,normalized_name,source,source_id) VALUES ('Home Team','HOM','home team','espn','home')"
        )
        away_team = conn.execute(
            "INSERT INTO teams(name,abbreviation,normalized_name,source,source_id) VALUES ('Away Team','AWY','away team','espn','away')"
        )
        home_team_id = int(home_team.lastrowid)
        away_team_id = int(away_team.lastrowid)
        conn.execute("UPDATE players SET team_id=?,position_abbreviation='G' WHERE id=?", (home_team_id, home_player))
        conn.execute("UPDATE players SET team_id=?,position_abbreviation='G' WHERE id=?", (away_team_id, away_player))
        for index in range(10):
            date = f"2026-06-{index + 1:02d}"
            historical = conn.execute(
                """
                INSERT INTO games(
                  source,source_event_id,sport,game_date,home_team,away_team,home_team_id,away_team_id,status
                ) VALUES ('espn',?,'WNBA',?,'Home Team','Away Team',?,?,'final')
                """,
                (f"v095-history-{index}", date, home_team_id, away_team_id),
            )
            home_attempts = 10 + index % 4
            home_threes = 1 + index % 3
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id,game_id,source,source_game_id,source_player_id,game_date,minutes,
                  points,rebounds,offensive_rebounds,defensive_rebounds,assists,steals,blocks,
                  turnovers,field_goals_made,field_goals_attempted,three_pointers_made,
                  three_pointers_attempted,free_throws_made,free_throws_attempted,started,team_id,opponent_team_id
                ) VALUES (?,?,'espn',?,?,?,32,18,6,1,5,5,1,0,2,6,?,1,?,5,6,1,?,?)
                """,
                (
                    home_player,
                    int(historical.lastrowid),
                    f"v095-history-{index}",
                    str(home_player),
                    date,
                    home_attempts,
                    home_threes,
                    home_team_id,
                    away_team_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id,game_id,source,source_game_id,source_player_id,game_date,minutes,
                  points,rebounds,offensive_rebounds,defensive_rebounds,assists,steals,blocks,
                  turnovers,field_goals_made,field_goals_attempted,three_pointers_made,
                  three_pointers_attempted,free_throws_made,free_throws_attempted,started,team_id,opponent_team_id
                ) VALUES (?,?,'espn',?,?,?,31,16,7,2,5,4,1,1,2,6,12,2,4,2,3,1,?,?)
                """,
                (
                    away_player,
                    int(historical.lastrowid),
                    f"v095-history-{index}",
                    str(away_player),
                    date,
                    away_team_id,
                    home_team_id,
                ),
            )
        current = conn.execute(
            """
            INSERT INTO games(
              source,source_event_id,sport,commence_time,home_team,away_team,home_team_id,away_team_id,status
            ) VALUES ('the_odds_api','v095-current','WNBA','2026-07-20T20:00:00Z','Home Team','Away Team',?,?,'scheduled')
            """,
            (home_team_id, away_team_id),
        )
    return home_player, away_player, home_team_id, away_team_id, int(current.lastrowid)


def _context() -> dict:
    return {
        "projection_provenance": {
            "as_of": "2026-07-20T18:00:00Z",
            "feature_cutoff": "2026-07-20T18:00:00Z",
        },
        "game_context": {
            "spread": -12.0,
            "total": 164.0,
            "home_implied_total": 88.0,
            "away_implied_total": 76.0,
            "team_implied_total": 88.0,
            "home_away": "home",
            "source_updated_at": "2026-07-20T17:55:00Z",
        },
    }


def test_game_environment_is_shared_deterministic_and_bounded(temp_db: Path) -> None:
    _, _, _, _, game_id = _seed_history()
    first = game_environment_distribution(
        game_id,
        cutoff="2026-07-20T18:00:00Z",
        game_context=_context()["game_context"],
        draw_count=128,
    )
    second = game_environment_distribution(
        game_id,
        cutoff="2026-07-20T18:00:00Z",
        game_context=_context()["game_context"],
        draw_count=128,
    )
    assert first == second
    assert first["summary"]["status"] == "active"
    assert first["summary"]["input_hash"] == second["summary"]["input_hash"]
    assert all(0.90 <= row["pace_multiplier"] <= 1.10 for row in first["draws"])
    assert all(0.92 <= row["home_conversion_multiplier"] <= 1.08 for row in first["draws"])

    with connect() as conn:
        second_game = conn.execute(
            """
            INSERT INTO games(
              source,source_event_id,sport,commence_time,home_team,away_team,home_team_id,away_team_id,status
            ) VALUES ('the_odds_api','v095-current-2','WNBA','2026-07-21T20:00:00Z','Home Team','Away Team',
                      (SELECT id FROM teams WHERE name='Home Team'),
                      (SELECT id FROM teams WHERE name='Away Team'),'scheduled')
            """
        )
    other = game_environment_distribution(
        int(second_game.lastrowid),
        cutoff="2026-07-20T18:00:00Z",
        game_context=_context()["game_context"],
        draw_count=128,
    )
    assert other["summary"]["seed"] != first["summary"]["seed"]
    assert other["summary"]["input_hash"] != first["summary"]["input_hash"]


def test_missing_game_context_returns_neutral_environment(temp_db: Path) -> None:
    _, _, _, _, game_id = _seed_history()
    result = game_environment_distribution(game_id, cutoff="2026-07-20T18:00:00Z", game_context={}, draw_count=32)
    assert result["summary"]["status"] == "neutral"
    assert result["summary"]["warnings"]
    assert all(row["pace_multiplier"] == 1.0 for row in result["draws"])


def test_probability_blend_preserves_push_mass_and_shrinks_simulation(temp_db: Path) -> None:
    result = _blend_probability(
        analytical_more=0.68,
        simulated_more=0.80,
        simulated_less=0.10,
        simulated_push=0.10,
        sample_size=10,
        prior_observations=20,
    )
    assert result["probability_more"] + result["probability_less"] + result["probability_push"] == pytest.approx(1.0)
    assert result["simulation_weight"] == pytest.approx(1 / 3)
    assert 0.68 < result["conditional_more"] < (0.80 / 0.90)


def test_v3_3_is_deterministic_uses_beta_threes_and_stays_shadow_only(temp_db: Path) -> None:
    player_id, _, _, _, game_id = _seed_history()
    snapshot = {
        "id": 9501,
        "player_id": player_id,
        "game_id": game_id,
        "prop_type": "player_threes",
        "line_value": 1.0,
        "over_price": -110,
        "under_price": -110,
        "bookmaker": "Book",
    }
    first = project_prop_v3_3(snapshot, context=_context())
    second = project_prop_v3_3(snapshot, context=_context())
    assert first is not None and second is not None
    assert first.projected_mean == second.projected_mean
    assert first.probability_more == second.probability_more
    assert first.evidence["game_environment"]["status"] == "active"
    assert first.evidence["distribution"]["three_point_beta_posterior"]["alpha"] > 0
    assert first.evidence["distribution"]["probability_push"] > 0
    assert first.evidence["distribution"]["zero_rate"] > 0
    assert first.evidence["probability_model"]["simulation_weight"] == pytest.approx(1 / 3, abs=1e-6)
    with connect() as conn:
        prop = conn.execute(
            """
            INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key)
            VALUES ('the_odds_api','Book',?,?,'player_threes',1,'player_threes')
            """,
            (game_id, player_id),
        )
        prop_snapshot_id = int(prop.lastrowid)
        active = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,
              probability_more,probability_less,confidence,inputs_hash,evidence_json
            ) VALUES (?,'player_history_v3',1.4,0.55,0.45,0.55,0.45,62,'v095-active','{}')
            """,
            (prop_snapshot_id,),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'LEAN','MORE','test')",
            (int(active.lastrowid),),
        )
        store_v3_3_shadow(prop_snapshot_id, first, conn=conn)
        assert conn.execute("SELECT COUNT(*) FROM prop_projections WHERE model_version='player_history_v3_3'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM shadow_projection_snapshots WHERE model_version='player_history_v3_3'").fetchone()[0] == 1
    evidence = prop_evidence(prop_snapshot_id)
    assert evidence is not None
    assert evidence["shadow_projection_v3_3"]["shadow_only"] is True
    assert evidence["shadow_projection_v3_3"]["game_environment"]["input_hash"]


def test_v3_3_quality_endpoints_are_safe_without_rows(temp_db: Path) -> None:
    with TestClient(app) as client:
        assert client.get("/api/model-quality/v3-3-validation").status_code == 200
        assert client.get("/api/model-quality/game-environment-reliability").status_code == 200
        response = client.post("/api/model-training/v3-3/rebuild", json={"dry_run": True})
    assert response.status_code == 200
    assert response.json()["provider_calls"] == 0
