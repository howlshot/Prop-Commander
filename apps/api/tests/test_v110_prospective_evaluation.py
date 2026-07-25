from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.db import connect, init_db
from app.services import market_baseline, odds_api
from app.services.decision_records import store_prediction_decision
from app.services.entity_matching import ensure_player
from app.services.evaluation_integrity import (
    evaluation_source_category,
    record_evaluation_candidate,
    t60_capture_plan,
)
from app.services.projections import ProjectionResult


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "prospective-v110.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    monkeypatch.setenv("ODDS_EXCLUDED_BOOKMAKERS", "BetRivers")
    init_db()
    return path


def _projection(probability: float, *, prop_type: str) -> ProjectionResult:
    return ProjectionResult(
        projected_mean=12.0,
        projected_median=12.0,
        prob_over=probability,
        prob_under=1 - probability,
        fair_line=12.0,
        confidence=76,
        label="PLAY",
        side="MORE",
        quick_reason="test",
        drivers=[],
        risks=[],
        inputs_hash=f"v110-{prop_type}-{probability}",
        model_version="player_history_v3",
        probability_more=probability,
        probability_less=1 - probability,
        raw_probability_more=probability + 0.01,
        raw_probability_less=1 - probability - 0.01,
        evidence={
            "raw_model": {
                "recommendation": "PLAY",
                "side": "MORE",
                "confidence": 80,
            },
            "calibration": {
                "original_label": "PLAY",
                "calibrated_label": "PLAY",
            },
            "projection_provenance": {
                "as_of": "2026-07-25T19:00:00Z",
                "feature_cutoff": "2026-07-25T19:00:00Z",
                "feature_set_version": "player_history_v3_features",
            },
        },
    )


def _decision_row(
    *,
    game_id: int,
    player_id: int,
    sync_run_id: int,
    prop_type: str,
    probability: float,
) -> tuple[int, int, int]:
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source,bookmaker,game_id,player_id,prop_type,line_value,over_price,under_price,
                  market_key,sync_run_id,ingested_at,source_updated_at
                ) VALUES ('the_odds_api','FanDuel',?,?,?,10.5,-110,-110,?,?,?,?)
                """,
                (
                    game_id,
                    player_id,
                    prop_type,
                    prop_type,
                    sync_run_id,
                    "2026-07-25T19:00:00Z",
                    "2026-07-25T19:00:00Z",
                ),
            ).lastrowid
        )
        projection = _projection(probability, prop_type=prop_type)
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id,model_version,projected_mean,projected_median,prob_over,prob_under,
                  probability_more,probability_less,raw_probability_more,raw_probability_less,
                  confidence,inputs_hash,as_of_time,feature_cutoff_time,feature_set_version,evidence_json
                ) VALUES (?,'player_history_v3',12,12,?,?,?,?,?,?,76,?,
                  '2026-07-25T19:00:00Z','2026-07-25T19:00:00Z','player_history_v3_features',?)
                """,
                (
                    prop_id,
                    probability,
                    1 - probability,
                    probability,
                    1 - probability,
                    probability + 0.01,
                    1 - probability - 0.01,
                    projection.inputs_hash,
                    json.dumps(projection.evidence),
                ),
            ).lastrowid
        )
        recommendation_id = int(
            conn.execute(
                "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')",
                (projection_id,),
            ).lastrowid
        )
        snapshot = dict(
            conn.execute(
                """
                SELECT pps.*,g.home_team,g.away_team,g.commence_time,g.game_date
                FROM player_prop_snapshots pps JOIN games g ON g.id=pps.game_id
                WHERE pps.id=?
                """,
                (prop_id,),
            ).fetchone()
        )
    store_prediction_decision(
        snapshot=snapshot,
        projection=projection,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
        context={
            "availability": {
                "player_status": "available",
                "source": "availability_default_policy",
                "freshness_status": "policy_default",
                "policy_default": True,
            },
            "game_context": {"spread": -3.5, "total": 164.5},
            "projection_provenance": projection.evidence["projection_provenance"],
        },
    )
    return prop_id, projection_id, recommendation_id


def _game_and_sync() -> tuple[int, int, int]:
    player_id = ensure_player("the_odds_api", "v110-player", "Prospective Player")
    with connect() as conn:
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(
                  source,source_event_id,sport,commence_time,game_date,home_team,away_team,status
                ) VALUES ('the_odds_api','v110-game','WNBA','2026-07-25T20:00:00Z',
                  '2026-07-25','Home','Away','scheduled')
                """
            ).lastrowid
        )
        sync_run_id = int(
            conn.execute(
                """
                INSERT INTO source_sync_runs(
                  source,sync_type,status,started_at,finished_at,market_mode,metadata_json
                ) VALUES ('the_odds_api','game','success','2026-07-25T19:00:00Z',
                  '2026-07-25T19:00:01Z','core','{}')
                """
            ).lastrowid
        )
    return game_id, player_id, sync_run_id


def test_source_categories_are_explicit_and_non_promotional() -> None:
    assert evaluation_source_category(
        source="the_odds_api", sample_mode="prospective", eligibility_status="t60_qualified"
    ) == "trusted_prospective_t60"
    assert evaluation_source_category(
        source="the_odds_api", sample_mode="prospective", eligibility_status="early_pregame"
    ) == "trusted_early_pregame"
    assert evaluation_source_category(
        source="bovada_experimental", sample_mode="prospective", eligibility_status="t60_qualified"
    ) == "experimental_bovada_observational"
    assert evaluation_source_category(
        source="the_odds_api", sample_mode="retrospective", eligibility_status="t60_qualified"
    ) == "retrospective"
    assert evaluation_source_category(
        source="the_odds_api", sample_mode="prospective", eligibility_status="post_tip_ineligible"
    ) == "posttip"


def test_prediction_decision_freezes_full_decision_context(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    prop_id, _, _ = _decision_row(
        game_id=game_id,
        player_id=player_id,
        sync_run_id=sync_run_id,
        prop_type="player_points",
        probability=0.64,
    )
    with connect() as conn:
        row = dict(conn.execute("SELECT * FROM prediction_decisions WHERE prop_snapshot_id=?", (prop_id,)).fetchone())
    frozen = json.loads(row["decision_snapshot_json"])
    assert row["decision_key"] == frozen["decision_key"]
    assert row["source"] == "the_odds_api"
    assert row["source_trust"] == "primary"
    assert row["source_sync_run_id"] == sync_run_id
    assert frozen["entity"]["game_id"] == game_id
    assert frozen["entity"]["player_id"] == player_id
    assert frozen["entity"]["prop_type"] == "player_points"
    assert frozen["market"]["bookmaker"] == "FanDuel"
    assert frozen["market"]["line"] == 10.5
    assert frozen["raw_model"]["probability_more"] == pytest.approx(0.65)
    assert frozen["decision"]["probability_more"] == pytest.approx(0.64)
    assert frozen["readiness"]["status"] in {"ready", "limited", "needs_review"}
    assert frozen["conviction"]["label"]
    assert frozen["availability"]["freshness_status"] == "policy_default"
    assert frozen["projection_provenance"]["feature_cutoff"] == "2026-07-25T19:00:00Z"
    assert frozen["inputs_hash"]


def test_t60_samples_freeze_source_and_cluster_primary(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    low = _decision_row(
        game_id=game_id,
        player_id=player_id,
        sync_run_id=sync_run_id,
        prop_type="player_points",
        probability=0.61,
    )
    high = _decision_row(
        game_id=game_id,
        player_id=player_id,
        sync_run_id=sync_run_id,
        prop_type="player_threes",
        probability=0.72,
    )
    for prop_id, projection_id, recommendation_id in (low, high):
        record_evaluation_candidate(
            prop_snapshot_id=prop_id,
            projection_id=projection_id,
            recommendation_id=recommendation_id,
        )
    with connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT * FROM model_evaluation_samples
                ORDER BY prop_type
                """
            ).fetchall()
        ]
    assert len(rows) == 2
    assert {row["evaluation_source_category"] for row in rows} == {"trusted_prospective_t60"}
    assert {row["source_trust"] for row in rows} == {"primary"}
    assert all(row["learning_eligible"] == 1 for row in rows)
    assert all(row["cluster_family"] == "points_family" for row in rows)
    primary = next(row for row in rows if row["cluster_primary"] == 1)
    assert primary["prop_type"] == "player_threes"
    frozen = json.loads(primary["selection_snapshot_json"])
    assert frozen["cluster"]["primary"] is True
    assert frozen["capture"]["source_sync_run_id"] == sync_run_id
    assert frozen["prediction_decision"]["decision_key"]


def test_t60_duplicate_cooldown_is_not_capture_eligible(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    _decision_row(
        game_id=game_id,
        player_id=player_id,
        sync_run_id=sync_run_id,
        prop_type="player_points",
        probability=0.64,
    )
    plan = t60_capture_plan(
        selected_game_ids=[game_id],
        now="2026-07-25T19:05:00Z",
    )
    game = plan["games"][0]
    assert game["status"] == "window_open"
    assert game["duplicate_cooldown_warning"] is True
    assert game["capture_eligible"] is False
    assert plan["eligible_game_ids"] == []
    assert plan["estimated_credits"] == 0
    assert any("duplicate cooldown" in warning for warning in plan["warnings"])


def test_per_game_core_capture_uses_one_request_and_normalizes_context_first(
    temp_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ODDS_API_KEY", "test-key")
    game_id, _, _ = _game_and_sync()
    calls: list[dict] = []
    normalization_order: list[str] = []

    class FakeAsyncClient:
        def __init__(self, **_: object) -> None:
            pass

        async def __aenter__(self) -> "FakeAsyncClient":
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def get(self, url: str, *, params: dict) -> httpx.Response:
            calls.append(params)
            request = httpx.Request("GET", url, params=params)
            return httpx.Response(
                200,
                request=request,
                headers={
                    "x-requests-used": "6",
                    "x-requests-remaining": "494",
                    "x-requests-last": "6",
                },
                json={
                    "id": "v110-game",
                    "commence_time": "2026-07-25T20:00:00Z",
                    "home_team": "Home",
                    "away_team": "Away",
                    "bookmakers": [],
                },
            )

    monkeypatch.setattr(odds_api.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        odds_api,
        "_normalize_game_odds",
        lambda *_args, **_kwargs: normalization_order.append("game_context") or 2,
    )
    monkeypatch.setattr(
        odds_api,
        "_normalize_event_odds",
        lambda *_args, **_kwargs: normalization_order.append("props") or 4,
    )
    monkeypatch.setattr(odds_api, "reconcile_games", lambda: {"status": "ok"})

    result = asyncio.run(
        odds_api.refresh_game(
            game_id,
            {
                "market_mode": "core",
                "include_h2h": False,
                "confirm_spend_quota": True,
            },
        )
    )

    assert len(calls) == 1
    assert calls[0]["markets"].split(",") == [
        "player_points",
        "player_rebounds",
        "player_assists",
        "player_threes",
        "spreads",
        "totals",
    ]
    assert normalization_order == ["game_context", "props"]
    assert result["estimated_credits"] == 6
    assert result["actual_credits"] == 6
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_api_responses").fetchone()[0] == 1


def test_prospective_reliability_has_review_and_monotonicity_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = []
    for index in range(50):
        probability = (0.52, 0.57, 0.62, 0.69)[index % 4]
        edge = (0.01, 0.035, 0.065, 0.10)[index % 4]
        hit = 1 if index % 5 not in {0, 1} else 0
        line = 10.5
        actual = 12.0 if hit else 9.0
        rows.append(
            {
                "id": index + 1,
                "game_id": index // 5 + 1,
                "player_id": index + 1,
                "prop_type": "player_points" if index % 2 else "player_rebounds",
                "market_family": "points" if index % 2 else "rebounds",
                "cluster_family": "points_family" if index % 2 else "rebounds_family",
                "cluster_primary": 1,
                "game_date": f"2026-07-{20 + (index % 5):02d}",
                "active_mean": 11.5,
                "active_more": probability,
                "active_less": 1 - probability,
                "active_side": "MORE",
                "active_model_market_edge": edge,
                "v32_mean": 11.4,
                "v32_more": max(0.5, probability - 0.01),
                "v32_less": min(0.5, 1 - probability + 0.01),
                "v32_side": "MORE",
                "line_value": line,
                "over_price": -110,
                "under_price": -110,
                "actual_value": actual,
                "median_line": line,
                "consensus_probability_more": 0.5,
                "minutes_to_tip": 60.0,
                "context_review_status": "clean",
                "bookmaker_count": 4,
                "source_sync_run_id": 100 + index,
            }
        )
    monkeypatch.setattr(market_baseline, "_prospective_rows", lambda: rows)
    result = market_baseline.prospective_reliability()
    assert result["summary"]["prospective_t60_count"] == 50
    assert result["summary"]["game_date_count"] == 5
    assert result["early_review"]["ready"] is True
    assert result["early_review"]["activation_allowed"] is False
    assert result["activation"]["automatic_activation_available"] is False
    assert len(result["by_probability_bucket"]) == 4
    assert len(result["by_edge_bucket"]) == 4
    assert "hit_rate_monotonic" in result["probability_monotonicity"]
    assert result["activation"]["gates"]["prospective_samples_200"] is False
