from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.context_adjustment_profiles import rebuild_context_adjustment_profiles
from app.services.corroboration import build_signals
from app.services.decision_policy import market_edge_decision, reliability_from_uncertainty
from app.services.decision_records import prediction_decision_for_prop, store_prediction_decision
from app.services.entity_matching import ensure_player
from app.services.evaluation_integrity import record_evaluation_candidate
from app.services.matchup_context import _role_filtered_values, clear_matchup_context_cache
from app.services.market_baseline import prospective_reliability
from app.services.model_quality import grouped_performance, probability_coverage
from app.services.projections import ProjectionResult
from app.services.prop_context import prop_context, teammate_context_for_prop
from app.services.queries import prop_evidence


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "model-reliability.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    init_db()
    clear_matchup_context_cache()
    return path


def _projection(*, label: str = "LEAN", side: str = "MORE", confidence: int = 68) -> ProjectionResult:
    return ProjectionResult(
        projected_mean=12.0,
        projected_median=12.0,
        prob_over=0.61,
        prob_under=0.39,
        fair_line=12.0,
        confidence=confidence,
        label=label,
        side=side,
        quick_reason="test",
        drivers=[],
        risks=[],
        inputs_hash="immutable-test",
        model_version="player_history_v3",
        probability_more=0.61,
        probability_less=0.39,
        evidence={
            "raw_model": {"recommendation": "PLAY", "side": "MORE", "confidence": 75},
            "calibration": {
                "original_label": "PLAY",
                "original_side": "MORE",
                "original_confidence": 75,
                "calibrated_label": label,
                "calibrated_side": side,
                "calibrated_confidence": confidence,
                "reasons": ["prediction-time calibration"],
            },
        },
    )


def _decision_fixture() -> tuple[int, int, int, dict, ProjectionResult]:
    player_id = ensure_player("the_odds_api", "decision-player", "Decision Player")
    with connect() as conn:
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,home_team,away_team,commence_time,game_date,status)
                VALUES ('the_odds_api','decision-game','Home','Away','2026-07-22T20:00:00Z','2026-07-22','scheduled')
                """
            ).lastrowid
        )
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source,bookmaker,game_id,player_id,prop_type,line_value,over_price,under_price,
                  market_key,ingested_at
                ) VALUES ('the_odds_api','Book',?,?,'player_points',10.5,-110,-110,
                  'player_points','2026-07-22T19:00:00Z')
                """,
                (game_id, player_id),
            ).lastrowid
        )
        projection = _projection()
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id,model_version,projected_mean,projected_median,prob_over,prob_under,
                  probability_more,probability_less,confidence,inputs_hash,evidence_json
                ) VALUES (?,'player_history_v3',12,12,.61,.39,.61,.39,68,'immutable-test',?)
                """,
                (prop_id, json.dumps(projection.evidence)),
            ).lastrowid
        )
        recommendation_id = int(
            conn.execute(
                "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'LEAN','MORE','test')",
                (projection_id,),
            ).lastrowid
        )
        snapshot = dict(conn.execute("SELECT * FROM player_prop_snapshots WHERE id=?", (prop_id,)).fetchone())
    return prop_id, projection_id, recommendation_id, snapshot, projection


def test_prediction_decision_is_immutable_and_attached_to_t60_sample(temp_db: Path) -> None:
    prop_id, projection_id, recommendation_id, snapshot, projection = _decision_fixture()
    first = store_prediction_decision(
        snapshot=snapshot,
        projection=projection,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
        context={"projection_provenance": {"feature_cutoff": snapshot["ingested_at"]}},
    )
    changed = _projection(label="PLAY", confidence=90)
    second = store_prediction_decision(
        snapshot=snapshot,
        projection=changed,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
        context={"changed": True},
    )
    assert second["id"] == first["id"]
    stored = prediction_decision_for_prop(prop_id)
    assert stored and stored["label"] == "LEAN"
    sample = record_evaluation_candidate(
        prop_snapshot_id=prop_id,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
    )
    assert sample and sample["prediction_decision_id"] == first["id"]
    assert json.loads(sample["decision_snapshot_json"])["decision"]["label"] == "LEAN"


def test_prediction_decision_respects_caller_transaction(temp_db: Path) -> None:
    prop_id, projection_id, recommendation_id, snapshot, projection = _decision_fixture()
    conn = connect()
    try:
        stored = store_prediction_decision(
            snapshot=snapshot,
            projection=projection,
            projection_id=projection_id,
            recommendation_id=recommendation_id,
            context={},
            conn=conn,
        )
        assert stored["prop_snapshot_id"] == prop_id
        conn.rollback()
    finally:
        conn.close()
    assert prediction_decision_for_prop(prop_id) is None


def test_context_completed_after_prediction_is_not_attached_retroactively(temp_db: Path) -> None:
    prop_id, projection_id, recommendation_id, snapshot, projection = _decision_fixture()
    decision = store_prediction_decision(
        snapshot=snapshot,
        projection=projection,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
        context={},
    )
    with connect() as conn:
        game_id = int(conn.execute("SELECT game_id FROM player_prop_snapshots WHERE id=?", (prop_id,)).fetchone()[0])
        conn.execute(
            """
            INSERT INTO context_refresh_runs(
              status,started_at,finished_at,game_ids_json,include_ai,dry_run,metadata_json
            ) VALUES ('success','2026-07-22T19:04:00Z','2026-07-22T19:05:00Z',?,0,0,'{}')
            """,
            (json.dumps([game_id]),),
        )
    sample = record_evaluation_candidate(
        prop_snapshot_id=prop_id,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
    )
    assert sample and sample["prediction_decision_id"] == decision["id"]
    assert sample["context_run_id"] is None
    assert sample["context_review_status"] == "missing"


def test_grouped_performance_ignores_posthoc_calibration_snapshots(temp_db: Path) -> None:
    prop_id, projection_id, recommendation_id, snapshot, projection = _decision_fixture()
    decision = store_prediction_decision(
        snapshot=snapshot,
        projection=projection,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
        context={},
    )
    record_evaluation_candidate(
        prop_snapshot_id=prop_id,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
    )
    with connect() as conn:
        outcome_id = int(
            conn.execute(
                "INSERT INTO outcomes(prop_snapshot_id,actual_value,result,graded_at) VALUES (?,12,'hit','2026-07-23T02:00:00Z')",
                (prop_id,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO graded_results(recommendation_id,outcome_id,hit,projection_error) VALUES (?,?,1,0)",
            (recommendation_id, outcome_id),
        )
        conn.execute(
            """
            INSERT INTO calibration_snapshots(
              prop_snapshot_id,projection_id,recommendation_id,original_label,calibrated_label,
              original_confidence,calibrated_confidence,payload_json,created_at
            ) VALUES (?,?,?,'LEAN','PLAY',68,95,'{}','2026-07-23T03:00:00Z')
            """,
            (prop_id, projection_id, recommendation_id),
        )
    result = grouped_performance({"min_count": 1})
    assert result["evaluation_mode"] == "frozen_prospective_t60"
    assert result["summary"]["count"] == 1
    assert [(row["key"], row["count"]) for row in result["by_recommendation"]] == [("LEAN", 1)]
    assert decision["label"] == "LEAN"


def test_prop_evidence_read_does_not_store_calibration_or_conviction(temp_db: Path) -> None:
    prop_id, _, _, _, _ = _decision_fixture()
    with connect() as conn:
        before = tuple(
            conn.execute(
                "SELECT (SELECT COUNT(*) FROM calibration_snapshots),(SELECT COUNT(*) FROM prop_conviction_snapshots)"
            ).fetchone()
        )
    assert prop_evidence(prop_id) is not None
    assert prop_evidence(prop_id) is not None
    with connect() as conn:
        after = tuple(
            conn.execute(
                "SELECT (SELECT COUNT(*) FROM calibration_snapshots),(SELECT COUNT(*) FROM prop_conviction_snapshots)"
            ).fetchone()
        )
    assert after == before


def test_current_game_opponent_replaces_previous_opponent_fallback(temp_db: Path) -> None:
    with connect() as conn:
        team_a = int(conn.execute("INSERT INTO teams(name,sport,normalized_name) VALUES ('Team A','WNBA','team a')").lastrowid)
        team_b = int(conn.execute("INSERT INTO teams(name,sport,normalized_name) VALUES ('Team B','WNBA','team b')").lastrowid)
        team_c = int(conn.execute("INSERT INTO teams(name,sport,normalized_name) VALUES ('Team C','WNBA','team c')").lastrowid)
        player_id = int(conn.execute("INSERT INTO players(name,team_id,sport,normalized_name) VALUES ('Context Player',?,'WNBA','context player')", (team_a,)).lastrowid)
        old_game = int(conn.execute("INSERT INTO games(source,source_event_id,game_date,status) VALUES ('espn','old','2026-07-20','final')").lastrowid)
        conn.execute(
            """
            INSERT INTO player_game_logs(player_id,game_id,team_id,opponent_team_id,source,game_date,minutes,points)
            VALUES (?,?,?,?,'espn','2026-07-20',30,12)
            """,
            (player_id, old_game, team_a, team_b),
        )
        current_game = int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,home_team,away_team,commence_time,status)
                VALUES ('the_odds_api','current','Team A','Team C','2026-07-22T20:00:00Z','scheduled')
                """
            ).lastrowid
        )
    context = prop_context(
        {"game_id": current_game, "player_id": player_id, "prop_type": "player_points", "ingested_at": "2026-07-22T18:00:00Z"},
        as_of="2026-07-22T18:00:00Z",
    )
    assert context["opponent_context"]["opponent"] == "Team C"
    assert context["role_matchup_context"]["opponent"]["name"] == "Team C"


def test_teammate_status_maps_prop_player_to_linked_stats_player(temp_db: Path) -> None:
    with connect() as conn:
        team_id = int(conn.execute("INSERT INTO teams(name,sport,normalized_name) VALUES ('Team A','WNBA','team a')").lastrowid)
        opponent_id = int(conn.execute("INSERT INTO teams(name,sport,normalized_name) VALUES ('Team B','WNBA','team b')").lastrowid)
        subject_id = int(conn.execute("INSERT INTO players(name,team_id,sport,normalized_name) VALUES ('Subject',?,'WNBA','subject')", (team_id,)).lastrowid)
        stats_teammate_id = int(conn.execute("INSERT INTO players(name,team_id,sport,normalized_name) VALUES ('Key Teammate',?,'WNBA','key teammate')", (team_id,)).lastrowid)
        prop_teammate_id = int(conn.execute("INSERT INTO players(name,team_id,sport,normalized_name) VALUES ('Key Teammate',NULL,'WNBA','key teammate')").lastrowid)
        old_game = int(conn.execute("INSERT INTO games(source,source_event_id,game_date,status) VALUES ('espn','team-log','2026-07-20','final')").lastrowid)
        current_game = int(conn.execute("INSERT INTO games(source,source_event_id,home_team,away_team,commence_time,status) VALUES ('the_odds_api','team-current','Team A','Team B','2026-07-22T20:00:00Z','scheduled')").lastrowid)
        for player_id, points in ((subject_id, 14), (stats_teammate_id, 20)):
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id,game_id,team_id,opponent_team_id,source,game_date,minutes,points,rebounds,assists
                ) VALUES (?,?,?,?,'espn','2026-07-20',32,?,6,4)
                """,
                (player_id, old_game, team_id, opponent_id, points),
            )
        conn.execute(
            """
            INSERT INTO player_status_snapshots(
              player_id,source,source_player_name,status,game_id,fetched_at,freshness_status,confidence
            ) VALUES (?,'manual','Key Teammate','out',?,'2026-07-22T17:00:00Z','fresh',1.0)
            """,
            (prop_teammate_id, current_game),
        )
    context = teammate_context_for_prop(
        {"game_id": current_game, "player_id": subject_id, "prop_type": "player_points"},
        subject_id,
        as_of="2026-07-22T18:00:00Z",
    )
    assert [(row["player_id"], row["status"]) for row in context["out_teammates"]] == [(stats_teammate_id, "out")]


def test_role_allowance_aggregates_one_total_per_team_game(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with connect() as conn:
        opponent = int(conn.execute("INSERT INTO teams(name,sport) VALUES ('Opponent','WNBA')").lastrowid)
        offense = int(conn.execute("INSERT INTO teams(name,sport) VALUES ('Offense','WNBA')").lastrowid)
        game_id = int(conn.execute("INSERT INTO games(source,source_event_id,game_date,status) VALUES ('espn','role-game','2026-07-20','final')").lastrowid)
        players = [
            int(conn.execute("INSERT INTO players(name,team_id,sport) VALUES (?,?,'WNBA')", (name, offense)).lastrowid)
            for name in ("Wing One", "Wing Two")
        ]
        for player_id, points in zip(players, (10, 5), strict=True):
            conn.execute(
                """
                INSERT INTO player_game_logs(player_id,game_id,team_id,opponent_team_id,source,game_date,minutes,points)
                VALUES (?,?,?,?,'espn','2026-07-20',30,?)
                """,
                (player_id, game_id, offense, opponent, points),
            )
    monkeypatch.setattr(
        "app.services.matchup_context.classify_player_role",
        lambda _player_id, as_of=None: {"role": "wing_scorer"},
    )
    clear_matchup_context_cache()
    assert _role_filtered_values(opponent, "wing_scorer", "points") == [15.0]


def test_context_profile_residual_adjustment_uses_correct_sign(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {
            "game_id": index,
            "player_id": index,
            "prop_type": "player_points",
            "game_date": f"2026-07-{index % 10 + 1:02d}",
            "projected_mean": 10.0,
            "projection_error": 2.0,
            "label": "PLAY",
            "confidence": 70,
            "prop_snapshot_id": index,
            "evidence_json": json.dumps({"role_matchup_context": {"rating": "favorable"}}),
        }
        for index in range(1, 81)
    ]
    monkeypatch.setattr("app.services.context_adjustment_profiles._training_rows", lambda _version: rows)
    result = rebuild_context_adjustment_profiles(dry_run=True)
    profile = next(row for row in result["profiles"] if row["factor"] == "matchup" and row["segment"] == "favorable")
    assert profile["residual_mean"] > 0
    assert profile["adjustment_percent"] > 0


def test_corroboration_marks_opposing_direction_as_conflict() -> None:
    signals = build_signals(
        {
            "projection": {},
            "minutes": {"projected": 34, "season_avg": 29},
            "rates": {"projected_per_min": 0.5, "season_per_min": 0.4, "last_5_per_min": 0.5},
            "recent_logs": [{"minutes": 34}, {"minutes": 33}, {"minutes": 31}, {"minutes": 30}, {"minutes": 29}],
            "availability": {"player_status": "available", "freshness_status": "fresh"},
            "teammate_context": {},
            "opponent_context": {},
            "role_matchup_context": {},
            "game_context": {"spread": -2, "total": 160},
            "readiness": {"status": "ready"},
        },
        {"model_side": "LESS"},
    )
    minutes = next(signal for signal in signals if signal["name"] == "minutes")
    rate = next(signal for signal in signals if signal["name"] == "rate")
    recent_role = next(signal for signal in signals if signal["name"] == "recent_role")
    assert (minutes["direction"], minutes["score"]) == ("conflicting", -15)
    assert rate["direction"] == "conflicting" and rate["score"] < 0
    assert recent_role["direction"] == "conflicting" and recent_role["score"] < 0


def test_market_decision_requires_positive_no_vig_edge_and_separate_reliability() -> None:
    reliability = reliability_from_uncertainty(
        sample_count=10,
        minutes_confidence=85,
        uncertainty_scale=1.0,
        availability_freshness="fresh",
        context_complete=True,
        role_matchup_available=True,
        identity_verified=True,
    )
    assert reliability.score >= 80
    no_edge = market_edge_decision(
        probability_more=0.60,
        probability_less=0.40,
        market_probability_more=0.62,
        market_probability_less=0.38,
        reliability=reliability,
        noisy_market=False,
    )
    assert (no_edge.label, no_edge.side) == ("PASS", "NONE")
    positive = market_edge_decision(
        probability_more=0.60,
        probability_less=0.40,
        market_probability_more=0.52,
        market_probability_less=0.48,
        reliability=reliability,
        noisy_market=False,
    )
    assert (positive.label, positive.side) == ("PLAY", "MORE")
    assert positive.model_market_edge == pytest.approx(0.08)


class _ConstantModel:
    def __init__(self, value: float) -> None:
        self.value = value

    def predict(self, values):
        import numpy as np

        return np.full(len(values), self.value, dtype=float)