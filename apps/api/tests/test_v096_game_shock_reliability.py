from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services import game_environment_distribution as environment_module
from app.services import projection_v3_4 as projection_v3_4_module
from app.services.conviction_evaluation import conviction_evaluation_run
from app.services.entity_matching import ensure_player
from app.services.model_v3_2_quality import _local_game_date, _miss_attribution
from app.services.projection_v3_4 import PLAYER_MODEL_V3_4_VERSION, store_v3_4_shadow
from app.services.projections import ProjectionResult
from app.services.queries import dashboard


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v096.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("APP_TIMEZONE", "America/Chicago")
    init_db()
    return db_path


def test_local_slate_date_uses_chicago_not_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_TIMEZONE", "America/Chicago")
    assert _local_game_date("2026-07-14T01:10:00Z", "2026-07-14") == "2026-07-13"
    assert _local_game_date("2026-07-14T18:00:00Z", "2026-07-14") == "2026-07-14"


def test_miss_attribution_identifies_extreme_game_environment() -> None:
    row = {
        "active_mean": 20.0,
        "actual_value": 10.0,
        "active_minutes": 32.0,
        "market_family": "points",
        "home_score": 70,
        "away_score": 60,
        "active_evidence": {"game_context": {"total": 170.0, "spread": -2.0}},
    }
    result = _miss_attribution(row, {"hit": 0})
    assert result is not None
    assert result["primary_reason"] == "game_environment_shock"
    assert result["environment_classification"] == "extreme"


def test_heavy_tail_environment_is_deterministic_and_wider(monkeypatch: pytest.MonkeyPatch) -> None:
    neutral_draw = {
        "pace_multiplier": 1.0,
        "home_opportunity_multiplier": 1.0,
        "away_opportunity_multiplier": 1.0,
        "home_conversion_multiplier": 1.0,
        "away_conversion_multiplier": 1.0,
        "blowout_state": 0.0,
        "close_game_state": 0.0,
    }
    monkeypatch.setattr(
        environment_module,
        "game_environment_distribution",
        lambda *args, **kwargs: {
            "draws": [dict(neutral_draw) for _ in range(kwargs["draw_count"])],
            "summary": {"status": "active", "input_hash": "base", "warnings": []},
        },
    )
    residuals = [
        {"game_id": index, "total_ratio": ratio, "total_error": 0.0, "margin_error": margin}
        for index, (ratio, margin) in enumerate(
            [(0.70, -20.0), (0.85, -8.0), (1.0, 0.0), (1.15, 8.0), (1.30, 20.0)],
            start=1,
        )
    ]
    monkeypatch.setattr(environment_module, "_historical_market_residuals", lambda cutoff: residuals)
    first = environment_module._build_game_environment_distribution_v2(
        99,
        cutoff="2026-07-15T12:00:00Z",
        game_context={"spread": -4.0, "total": 165.0},
        draw_count=400,
    )
    second = environment_module._build_game_environment_distribution_v2(
        99,
        cutoff="2026-07-15T12:00:00Z",
        game_context={"spread": -4.0, "total": 165.0},
        draw_count=400,
    )
    assert first == second
    factors = first["summary"]["factors"]["game_shock_multiplier"]
    assert factors["p10"] <= 0.8875
    assert factors["p90"] >= 1.1125
    assert first["summary"]["market_residual_sample_size"] == 5
    assert any(row["surprise_blowout_state"] == 1.0 for row in first["draws"])


def test_v3_4_wrapper_selects_heavy_tail_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    def fake_project(snapshot, context=None, **kwargs):
        captured.update(kwargs)
        return None

    monkeypatch.setattr(projection_v3_4_module, "project_prop_v3_3", fake_project)
    assert projection_v3_4_module.project_prop_v3_4({"id": 1}, context={}) is None
    assert captured["model_version"] == PLAYER_MODEL_V3_4_VERSION
    assert captured["environment_builder"] is environment_module.game_environment_distribution_v2
    assert captured["scoring_coherence"] is True


def test_v3_4_storage_is_shadow_only(temp_db: Path) -> None:
    player_id = ensure_player("espn", "v096-player", "V096 Player")
    with connect() as conn:
        game = conn.execute(
            """
            INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status)
            VALUES ('the_odds_api','v096-game','WNBA','2026-07-20T20:00:00Z','Home','Away','scheduled')
            """
        )
        prop = conn.execute(
            """
            INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key)
            VALUES ('the_odds_api','Book',?,?,'player_points',15.5,'player_points')
            """,
            (int(game.lastrowid), player_id),
        )
        result = ProjectionResult(
            projected_mean=16.0,
            projected_median=16.0,
            prob_over=0.55,
            prob_under=0.45,
            fair_line=16.0,
            confidence=60,
            label="LEAN",
            side="MORE",
            quick_reason="test",
            drivers=[],
            risks=[],
            inputs_hash="v096",
            model_version=PLAYER_MODEL_V3_4_VERSION,
            probability_more=0.55,
            probability_less=0.45,
            evidence={
                "distribution": {"lower_bound": 10, "upper_bound": 22, "probability_push": 0.0},
                "probability_model": {},
                "projection_provenance": {"as_of": "2026-07-20T18:00:00Z"},
            },
        )
        store_v3_4_shadow(int(prop.lastrowid), result, conn=conn)
        assert conn.execute(
            "SELECT COUNT(*) FROM shadow_projection_snapshots WHERE model_version=?",
            (PLAYER_MODEL_V3_4_VERSION,),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM prop_projections WHERE model_version=?",
            (PLAYER_MODEL_V3_4_VERSION,),
        ).fetchone()[0] == 0


def test_conviction_evaluation_caps_automatic_candidates_per_game(
    temp_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def market(index: int, game_id: int) -> dict:
        return {
            "group_id": f"group-{index}",
            "game_id": game_id,
            "player_id": index,
            "player_name": f"Player {index}",
            "prop_type": "player_points",
            "market_label": "Points",
            "game": {"id": game_id, "display_name": f"Away {game_id} @ Home {game_id}"},
            "readiness": {"actionable": True},
            "availability": {"freshness_status": "manual"},
            "context_review": {"context_review_status": "clean"},
            "conviction": {"label": "play", "score": 90 - index},
            "market_vs_model": {"raw_probability_edge": 0.10},
            "best_offer": {
                "prop_snapshot_id": 1000 + index,
                "bookmaker": "Book",
                "line_value": 15.5,
                "recommended_side": "MORE",
                "recommendation": "PLAY",
                "probability": 0.65,
                "confidence": 75,
            },
        }

    board = {"ready_edges": [*(market(index, 1) for index in range(5)), *(market(index, 2) for index in range(5, 7))]}
    monkeypatch.setattr("app.services.conviction_evaluation.dashboard_grouped", lambda include_secondary=False: board)
    monkeypatch.setattr("app.services.conviction_evaluation.list_watchlist_items", lambda: {"summary": {"active": 0}})
    result = conviction_evaluation_run(dry_run=True, max_watch_count=10, max_candidates_per_game=2)
    assert result["coverage_summary"]["matching_candidates"] == 7
    assert result["coverage_summary"]["game_exposure_eligible_candidates"] == 4
    assert result["coverage_summary"]["excluded_by_game_exposure_limit"] == 3
    assert len(result["candidates"]) == 4
    assert all(candidate["game_exposure_rank"] <= 2 for candidate in result["candidates"])


def test_v3_4_quality_endpoints_are_safe_without_rows(temp_db: Path) -> None:
    with TestClient(app) as client:
        validation = client.get("/api/model-quality/v3-4-validation")
        reliability = client.get("/api/model-quality/game-shock-reliability")
        rebuild = client.post("/api/model-training/v3-4/rebuild", json={"dry_run": True})
    assert validation.status_code == 200
    assert validation.json()["status"] == "shadow_only"
    assert reliability.status_code == 200
    assert rebuild.status_code == 200
    assert rebuild.json()["provider_calls"] == 0


def test_dashboard_combines_targeted_game_refresh_batch(temp_db: Path) -> None:
    player_id = ensure_player("espn", "v096-board-player", "Board Player")
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,started_at,finished_at)
            VALUES ('the_odds_api','today','failed','2026-07-15 10:00:00','2026-07-15 10:00:01')
            """
        )
        game_ids = []
        sync_ids = []
        for index in range(2):
            game = conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status)
                VALUES ('the_odds_api',?,'WNBA',?,'Home','Away','scheduled')
                """,
                (f"v096-board-game-{index}", f"2026-07-{16 + index}T00:00:00Z"),
            )
            sync = conn.execute(
                """
                INSERT INTO source_sync_runs(source,sync_type,status,started_at,finished_at,market_mode)
                VALUES ('the_odds_api','game','success',?,?, 'core')
                """,
                (
                    f"2026-07-15 10:0{index + 1}:00",
                    f"2026-07-15 10:0{index + 1}:01",
                ),
            )
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source,bookmaker,game_id,player_id,prop_type,line_value,market_key,sync_run_id
                )
                VALUES ('the_odds_api','FanDuel',?,?,'player_points',15.5,'player_points',?)
                """,
                (int(game.lastrowid), player_id, int(sync.lastrowid)),
            )
            game_ids.append(int(game.lastrowid))
            sync_ids.append(int(sync.lastrowid))

    result = dashboard()
    assert result["sync"]["id"] == sync_ids[-1]
    assert result["sync_run_ids"] == sync_ids
    assert {int(row["game_id"]) for row in result["props"]} == set(game_ids)
