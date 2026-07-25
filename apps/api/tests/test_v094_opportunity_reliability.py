from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.entity_matching import ensure_player
from app.services.evaluation_integrity import t60_capture_plan
from app.services.model_v3_2_quality import slate_review, v3_2_validation
from app.services.grading_audit import grading_coverage
from app.services.projection_v3_2 import (
    _posterior_pct,
    _rate_regime,
    _robust_weighted_rate,
    project_prop_v3_2,
    store_v3_2_shadow,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v094.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _logs(player_id: int, *, future: bool = False) -> None:
    with connect() as conn:
        for index in range(10):
            day = 1 + index
            game = conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,game_date,home_team,away_team,status)
                VALUES ('espn',?,'WNBA',?,'Home','Away','final')
                """,
                (f"v094-log-{index}", f"2026-06-{day:02d}"),
            )
            threes = 3 + (index % 3)
            field_attempts = 11 + index
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id,game_id,source,source_game_id,source_player_id,game_date,minutes,
                  points,rebounds,offensive_rebounds,defensive_rebounds,assists,steals,blocks,
                  turnovers,field_goals_made,field_goals_attempted,three_pointers_made,
                  three_pointers_attempted,free_throws_made,free_throws_attempted,started
                ) VALUES (?,?,'espn',?,?,?,32,18,8,2,6,5,1,1,2,6,?,2,?,4,5,1)
                """,
                (player_id, int(game.lastrowid), f"v094-log-{index}", str(player_id), f"2026-06-{day:02d}", field_attempts, threes),
            )
        if future:
            game = conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,game_date,home_team,away_team,status)
                VALUES ('espn','v094-future','WNBA','2026-08-01','Home','Away','final')
                """
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id,game_id,source,source_game_id,source_player_id,game_date,minutes,
                  points,rebounds,offensive_rebounds,defensive_rebounds,assists,steals,blocks,
                  turnovers,field_goals_made,field_goals_attempted,three_pointers_made,
                  three_pointers_attempted,free_throws_made,free_throws_attempted,started
                ) VALUES (?,?,'espn','v094-future',?,'2026-08-01',40,60,20,5,15,15,2,2,2,20,35,10,15,10,12,1)
                """,
                (player_id, int(game.lastrowid), str(player_id)),
            )


def _snapshot(player_id: int, prop_type: str = "player_points", line: float = 18.0) -> dict:
    return {
        "id": 9001,
        "player_id": player_id,
        "game_id": 999,
        "prop_type": prop_type,
        "line_value": line,
        "over_price": -110,
        "under_price": -110,
        "bookmaker": "Test Book",
    }


def _context() -> dict:
    return {
        "projection_provenance": {"as_of": "2026-07-01T12:00:00Z", "feature_cutoff": "2026-07-01T12:00:00Z"},
        "game_context": {"spread": -12.0, "total": 164.5},
    }


def test_robust_rates_winsorize_extreme_games(temp_db: Path) -> None:
    logs = [{"minutes": 10, "value": value} for value in [1, 2, 3, 4, 5, 6, 7, 100]]
    result = _robust_weighted_rate(logs, lambda row: row["value"])
    assert result["winsor_high"] < 10
    assert result["projected_per_minute"] < 1


def test_shooting_posterior_shrinks_to_league_baseline(temp_db: Path) -> None:
    sparse = _posterior_pct(3, 5, 0.34, 25)
    assert 0.34 < sparse < 0.60
    assert sparse == pytest.approx((3 + 0.34 * 25) / 30)


def test_rate_regime_requires_consistent_opportunity_change(temp_db: Path) -> None:
    logs = [{"minutes": 30, "attempts": value} for value in [18, 19, 20, 10, 10, 10, 10, 10]]
    result = _rate_regime(logs, lambda row: row["attempts"])
    assert result["detected"] is True
    assert result["confirmed"] is True
    assert result["adjustment_factor"] == pytest.approx(1.12)


def test_v3_2_is_deterministic_and_excludes_future_logs(temp_db: Path) -> None:
    player_id = ensure_player("espn", "v094-player", "Opportunity Player")
    _logs(player_id, future=True)
    first = project_prop_v3_2(_snapshot(player_id), context=_context())
    second = project_prop_v3_2(_snapshot(player_id), context=_context())
    assert first is not None and second is not None
    assert first.projected_mean == second.projected_mean
    assert first.probability_more == second.probability_more
    assert first.evidence["distribution"]["draws"] == 4000
    assert first.evidence["projection_diagnostics"]["sample_size"] == 10
    assert first.evidence["distribution"]["points_rebounds_covariance"] != 0


def test_combo_distribution_preserves_push_probability_and_shadow_isolation(temp_db: Path) -> None:
    player_id = ensure_player("espn", "v094-combo", "Combo Player")
    _logs(player_id)
    result = project_prop_v3_2(_snapshot(player_id, "player_points_rebounds_assists", 31), context=_context())
    assert result is not None
    assert result.evidence["distribution"]["probability_push"] > 0
    with connect() as conn:
        game = conn.execute(
            "INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status) VALUES ('the_odds_api','v094-board','WNBA','2026-07-20T20:00:00Z','Home','Away','scheduled')"
        )
        prop = conn.execute(
            "INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key) VALUES ('the_odds_api','Book',?,?,'player_points_rebounds_assists',31,'player_points_rebounds_assists')",
            (int(game.lastrowid), player_id),
        )
        store_v3_2_shadow(int(prop.lastrowid), result, conn=conn)
        assert conn.execute("SELECT COUNT(*) FROM prop_projections WHERE model_version='player_history_v3_2'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM shadow_projection_snapshots WHERE model_version='player_history_v3_2'").fetchone()[0] == 1


def _current_board_game(player_id: int, commence_time: datetime) -> int:
    with connect() as conn:
        sync = conn.execute("INSERT INTO source_sync_runs(source,sync_type,status) VALUES ('the_odds_api','game','success')")
        game = conn.execute(
            "INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status) VALUES ('the_odds_api','v094-t60','WNBA',?,'Home','Away','scheduled')",
            (commence_time.isoformat(),),
        )
        conn.execute(
            """
            INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key,sync_run_id,ingested_at)
            VALUES ('the_odds_api','Book',?,?,'player_points',18.5,'player_points',?,?)
            """,
            (
                int(game.lastrowid),
                player_id,
                int(sync.lastrowid),
                (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(),
            ),
        )
        return int(game.lastrowid)


def test_t60_plan_reports_open_window_without_writes(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "v094-t60-player", "T60 Player")
    now = datetime(2026, 7, 13, 15, 0, tzinfo=timezone.utc)
    game_id = _current_board_game(player_id, now + timedelta(minutes=60))
    before = None
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) FROM model_evaluation_samples").fetchone()[0]
    plan = t60_capture_plan(selected_game_ids=[game_id], now=now)
    assert plan["eligible_game_ids"] == [game_id]
    assert plan["estimated_credits"] == 6
    assert plan["game_markets"] == ["spreads", "totals"]
    assert plan["games"][0]["status"] == "window_open"
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM model_evaluation_samples").fetchone()[0] == before


def test_operator_t60_capture_requires_confirmation(temp_db: Path) -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/operator/run-step",
            json={"step": "capture_t60_core", "dry_run": False, "confirm_spend_quota": False, "selected_game_ids": []},
        )
    assert response.status_code == 200
    assert response.json()["status"] == "skipped"
    assert "confirm_spend_quota" in response.json()["summary"]["reason"]


def test_operator_live_t60_capture_uses_core_with_game_context(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    player_id = ensure_player("the_odds_api", "v094-live-player", "Live T60 Player")
    game_id = _current_board_game(player_id, datetime.now(timezone.utc) + timedelta(minutes=60))
    calls: list[tuple[int, dict]] = []

    async def fake_refresh(selected_game_id: int, options: dict) -> dict:
        calls.append((selected_game_id, options))
        return {"status": "success", "actual_credits": 6}

    monkeypatch.setattr("app.services.operator.refresh_game", fake_refresh)
    with TestClient(app) as client:
        response = client.post(
            "/api/operator/run-step",
            json={
                "step": "capture_t60_core",
                "dry_run": False,
                "confirm_spend_quota": True,
                "selected_game_ids": [game_id],
            },
        )
    assert response.status_code == 200
    assert calls == [(game_id, {"market_mode": "core", "include_h2h": False, "dry_run": False, "confirm_spend_quota": True})]


def test_operator_t60_capture_can_preserve_props_only_mode(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    player_id = ensure_player("the_odds_api", "v095-props-only-player", "Props Only Player")
    game_id = _current_board_game(player_id, datetime.now(timezone.utc) + timedelta(minutes=60))
    calls: list[tuple[int, dict]] = []

    async def fake_refresh(selected_game_id: int, options: dict) -> dict:
        calls.append((selected_game_id, options))
        return {"status": "success", "actual_credits": 4}

    monkeypatch.setattr("app.services.operator.refresh_game", fake_refresh)
    with TestClient(app) as client:
        response = client.post(
            "/api/operator/run-step",
            json={
                "step": "capture_t60_core",
                "dry_run": False,
                "confirm_spend_quota": True,
                "include_game_context": False,
                "selected_game_ids": [game_id],
            },
        )
    assert response.status_code == 200
    assert calls == [(game_id, {"market_mode": "core_props_only", "include_h2h": False, "dry_run": False, "confirm_spend_quota": True})]


def test_grading_coverage_groups_missing_box_score_appearance(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "v094-missing-log", "Missing Log Player")
    with connect() as conn:
        odds_game = conn.execute(
            "INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status) VALUES ('the_odds_api','v094-odds-final','WNBA','2026-07-12T20:00:00Z','Home','Away','scheduled')"
        )
        espn_game = conn.execute(
            "INSERT INTO games(source,source_event_id,sport,game_date,home_team,away_team,status) VALUES ('espn','v094-espn-final','WNBA','2026-07-12','Home','Away','final')"
        )
        conn.execute(
            "INSERT INTO game_source_links(odds_game_id,espn_game_id,match_method,confidence) VALUES (?,?,'exact',1)",
            (int(odds_game.lastrowid), int(espn_game.lastrowid)),
        )
        prop = conn.execute(
            "INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key) VALUES ('the_odds_api','Book',?,?,'player_points',12.5,'player_points')",
            (int(odds_game.lastrowid), player_id),
        )
        projection = conn.execute(
            "INSERT INTO prop_projections(prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,confidence,inputs_hash) VALUES (?,'player_history_v3',13,0.55,0.45,60,'missing-log')",
            (int(prop.lastrowid),),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'LEAN','MORE','test')",
            (int(projection.lastrowid),),
        )
    groups = grading_coverage()["missing_player_log_groups"]
    assert groups[0]["classification"] == "no_box_score_appearance"
    assert groups[0]["player_name"] == "Missing Log Player"


def test_v3_2_quality_endpoints_are_safe_when_sample_is_empty(temp_db: Path) -> None:
    validation = v3_2_validation()
    assert validation["status"] == "shadow_only"
    assert validation["activation_eligible"] is False
    review = slate_review("2026-07-13")
    assert review["cluster_primary_count"] == 0
    with TestClient(app) as client:
        assert client.get("/api/model-quality/v3-2-validation").status_code == 200
        assert client.get("/api/model-quality/slate-review?game_date=bad").status_code == 422


def test_slate_review_reports_active_v3_without_shadow_rows(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "v095-active-only", "Active Only Player")
    with connect() as conn:
        game = conn.execute(
            """
            INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status)
            VALUES ('the_odds_api','v095-active-only-game','WNBA','2026-07-13T20:00:00Z','Home','Away','final')
            """
        )
        prop = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source,bookmaker,game_id,player_id,prop_type,line_value,market_key,ingested_at,over_price,under_price
            ) VALUES ('the_odds_api','Book',?,?,'player_points',15.5,'player_points','2026-07-13T18:00:00Z',-110,-110)
            """,
            (int(game.lastrowid), player_id),
        )
        projection = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,
              probability_more,probability_less,confidence,inputs_hash
            ) VALUES (?,'player_history_v3',17,0.62,0.38,0.62,0.38,72,'v095-active-only')
            """,
            (int(prop.lastrowid),),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')",
            (int(projection.lastrowid),),
        )
        conn.execute(
            "INSERT INTO outcomes(prop_snapshot_id,actual_value,result,graded_at) VALUES (?,18,'hit',CURRENT_TIMESTAMP)",
            (int(prop.lastrowid),),
        )
    review = slate_review("2026-07-13")
    assert review["active_v3"]["count"] == 1
    assert review["shadow_v3_2"]["count"] == 0
    assert review["shadow_coverage"] == {"eligible_count": 1, "available_count": 0, "missing_count": 1, "rate": 0.0}
    assert review["shadow_v3_3_coverage"] == {"eligible_count": 1, "available_count": 0, "missing_count": 1, "rate": 0.0}
    assert review["games"][0]["cluster_primary_count"] == 1
    assert review["games"][0]["shadow_v3_3"]["count"] == 0
    assert review["examples"][0]["shadow_v3_2"] is None
