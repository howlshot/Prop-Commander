from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, json_dumps
from app.main import app
from app.services.entity_matching import ensure_player, ensure_team
from app.services.model_v3_5_quality import rebound_price_reliability, v3_5_validation
from app.services.projection_v3_5 import (
    PLAYER_MODEL_V3_5_VERSION,
    _missed_shot_opportunities,
    project_prop_v3_5,
    store_v3_5_shadow,
)
from app.services.projections import ProjectionResult


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "prop_commander_v098.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    monkeypatch.setenv("ODDS_EXCLUDED_BOOKMAKERS", "BetRivers")
    init_db()
    return path


def _base_shadow() -> ProjectionResult:
    evidence = {
        "projection_provenance": {"as_of": "2026-07-20T18:00:00Z", "feature_cutoff": "2026-07-20T18:00:00Z"},
        "minutes_scenarios": {
            "active": False,
            "expected_minutes": 30.0,
            "normal_rotation": {"minutes": 30.0, "weight": 1.0},
            "blowout_rotation": {"minutes": 25.0, "weight": 0.0},
        },
        "game_environment": {
            "factors": {"pace_multiplier": {"mean": 1.0, "p10": 0.98, "p90": 1.02}}
        },
    }
    return ProjectionResult(
        projected_mean=7.0,
        projected_median=7.0,
        prob_over=0.55,
        prob_under=0.45,
        fair_line=7.0,
        confidence=65,
        label="LEAN",
        side="MORE",
        quick_reason="base",
        drivers=[],
        risks=[],
        inputs_hash="base-shadow",
        model_version="player_history_v3_4",
        projected_minutes=30.0,
        probability_more=0.55,
        probability_less=0.45,
        evidence=evidence,
    )


def _seed_rebound_history() -> tuple[int, int]:
    home_id = ensure_team("espn", "home-team", "Home")
    away_id = ensure_team("espn", "away-team", "Away")
    player_id = ensure_player("espn", "rebound-player", "Rebound Player", team_id=home_id)
    teammate_id = ensure_player("espn", "home-teammate", "Home Teammate", team_id=home_id)
    opponent_id = ensure_player("espn", "away-player", "Away Player", team_id=away_id)
    with connect() as conn:
        conn.execute("UPDATE players SET position_name='Center',position_abbreviation='C' WHERE id=?", (player_id,))
        current = int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                VALUES ('the_odds_api','current-rebound','WNBA','2026-07-20T20:00:00Z','2026-07-20','Home','Away','scheduled')
                """
            ).lastrowid
        )
        for index in range(8):
            game_id = int(
                conn.execute(
                    """
                    INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                    VALUES ('espn',?, 'WNBA',?,?,'Home','Away','final')
                    """,
                    (f"history-{index}", f"2026-06-{index + 1:02d}T20:00:00Z", f"2026-06-{index + 1:02d}"),
                ).lastrowid
            )
            values = [
                (player_id, home_id, away_id, 30.0, 2, 5, 7, 4, 8, 1, 2),
                (teammate_id, home_id, away_id, 18.0, 3, 4, 7, 18, 42, 4, 8),
                (opponent_id, away_id, home_id, 36.0, 4, 8, 12, 22, 55, 8, 12),
            ]
            for row in values:
                conn.execute(
                    """
                    INSERT INTO player_game_logs(
                      player_id,game_id,team_id,opponent_team_id,game_date,minutes,
                      offensive_rebounds,defensive_rebounds,rebounds,
                      field_goals_made,field_goals_attempted,free_throws_made,free_throws_attempted,source
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,'espn')
                    """,
                    (row[0], game_id, row[1], row[2], f"2026-06-{index + 1:02d}", *row[3:]),
                )
    return player_id, current


def test_missed_shot_opportunity_includes_partial_free_throw_chances() -> None:
    value = _missed_shot_opportunities(
        {"field_goals_attempted": 70, "field_goals_made": 30, "free_throws_attempted": 20, "free_throws_made": 15}
    )
    assert value == pytest.approx(42.2)


def test_v3_5_rebound_projection_is_deterministic_and_shadow_only(temp_db: Path) -> None:
    player_id, game_id = _seed_rebound_history()
    snapshot = {
        "id": 101,
        "player_id": player_id,
        "game_id": game_id,
        "prop_type": "player_rebounds",
        "line_value": 6.5,
        "over_price": -110,
        "under_price": -110,
    }
    context = {
        "projection_provenance": {"as_of": "2026-07-20T18:00:00Z", "feature_cutoff": "2026-07-20T18:00:00Z"},
        "teammate_context": {"out_teammates": [], "questionable_teammates": [], "impact_teammates": []},
    }
    first = project_prop_v3_5(snapshot, context=context, base_result=_base_shadow())
    second = project_prop_v3_5(snapshot, context=context, base_result=_base_shadow())
    assert first is not None and second is not None
    assert first.projected_mean == second.projected_mean
    assert first.probability_more == second.probability_more
    assert first.evidence["rebound_opportunity"]["offensive_rebound_mean"] > 0
    assert first.evidence["rebound_opportunity"]["defensive_rebound_mean"] > 0
    assert first.evidence["projection_diagnostics"]["production_impact"] is False
    assert project_prop_v3_5({**snapshot, "prop_type": "player_points"}, context=context, base_result=_base_shadow()) is None


def test_v3_5_storage_does_not_create_production_projection(temp_db: Path) -> None:
    player_id, game_id = _seed_rebound_history()
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key)
                VALUES ('the_odds_api','Book',?,?,'player_rebounds',6.5,'player_rebounds')
                """,
                (game_id, player_id),
            ).lastrowid
        )
    result = project_prop_v3_5(
        {"id": prop_id, "player_id": player_id, "game_id": game_id, "prop_type": "player_rebounds", "line_value": 6.5},
        context={
            "projection_provenance": {"as_of": "2026-07-20T18:00:00Z", "feature_cutoff": "2026-07-20T18:00:00Z"},
            "teammate_context": {"out_teammates": [], "questionable_teammates": [], "impact_teammates": []},
        },
        base_result=_base_shadow(),
    )
    store_v3_5_shadow(prop_id, result)
    with connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM shadow_projection_snapshots WHERE model_version=?",
            (PLAYER_MODEL_V3_5_VERSION,),
        ).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM prop_projections").fetchone()[0] == 0


def test_rebound_quality_and_consensus_endpoints_are_backward_safe(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "quality-player", "Quality Player")
    with connect() as conn:
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                VALUES ('the_odds_api','quality-game','WNBA','2026-07-20T20:00:00Z','2026-07-20','Home','Away','final')
                """
            ).lastrowid
        )
        sync_id = int(
            conn.execute(
                "INSERT INTO source_sync_runs(source,sync_type,status,started_at) VALUES ('the_odds_api','game','success','2026-07-20T19:00:00Z')"
            ).lastrowid
        )
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source,bookmaker,game_id,player_id,prop_type,line_value,over_price,under_price,
                  market_key,sync_run_id,ingested_at
                ) VALUES ('the_odds_api','FanDuel',?,?,'player_rebounds',7.5,-110,-110,'player_rebounds',?,'2026-07-20T19:00:00Z')
                """,
                (game_id, player_id, sync_id),
            ).lastrowid
        )
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,
                  probability_more,probability_less,confidence,inputs_hash,evidence_json
                ) VALUES (?,'player_history_v3',6.8,0.4,0.6,0.4,0.6,70,'quality-active','{}')
                """,
                (prop_id,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'LEAN','LESS','test')",
            (projection_id,),
        )
        conn.execute("INSERT INTO outcomes(prop_snapshot_id,actual_value,result) VALUES (?,6,'hit')", (prop_id,))
        conn.execute(
            """
            INSERT INTO shadow_projection_snapshots(
              prop_snapshot_id,model_version,projected_mean,probability_more,probability_less,
              confidence,label,side,evidence_json
            ) VALUES (?,? ,6.5,0.38,0.62,68,'LEAN','LESS',?)
            """,
            (prop_id, PLAYER_MODEL_V3_5_VERSION, json_dumps({"rebound_opportunity": {"history_sample_size": 12}})),
        )
        conn.execute(
            """
            INSERT INTO market_consensus_snapshots(
              prop_snapshot_id,game_id,player_id,prop_type,source_sync_run_id,median_line,
              consensus_probability_more,consensus_probability_less,bookmaker_count,
              same_line_book_count,line_dispersion
            ) VALUES (?,?,?,'player_rebounds',?,7.0,0.48,0.52,3,2,0.25)
            """,
            (prop_id, game_id, player_id, sync_id),
        )

    validation = v3_5_validation()
    reliability = rebound_price_reliability()
    assert validation["retrospective_observational"]["shadow_v3_5"]["count"] == 1
    assert validation["activation_eligible"] is False
    assert reliability["summary"]["consensus_covered_count"] == 1
    assert reliability["consensus_line"]["shadow_v3_5"]["count"] == 1
    with TestClient(app) as client:
        assert client.get("/api/model-quality/v3-5-validation").status_code == 200
        assert client.get("/api/model-quality/rebound-price-reliability").status_code == 200
        dry_run = client.post("/api/model-training/v3-5/rebuild", json={"dry_run": True})
    assert dry_run.status_code == 200
    assert dry_run.json()["provider_calls"] == 0
