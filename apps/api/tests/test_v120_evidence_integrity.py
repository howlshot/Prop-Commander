"""v1.2 - trusted capture proof and honest evidence separation.

These tests lock in the guarantees the v1.1 audit found missing: that reported
metrics cannot silently mix evidence categories, that a capture which produced no
learning evidence cannot be reported as a success, that a graded cluster primary
cannot be retroactively reassigned, and that every surface reads the same quota.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.evaluation_integrity import (
    MISSING_EDGE_SENTINEL,
    PREGAME_MAX_MINUTES_TO_TIP,
    PREGAME_MIN_MINUTES_TO_TIP,
    _cluster_score,
    capture_readiness_status,
    capture_self_check,
    classify_evaluation_snapshot,
    evaluation_integrity_status,
    record_evaluation_candidate,
)
from app.services.model_quality import (
    EVIDENCE_LEGACY_UNFILTERED,
    EVIDENCE_PROSPECTIVE_T60,
    EVIDENCE_RETROSPECTIVE,
    _legacy_graded_rows,
    evidence_block,
    production_skill_check,
)
from app.services.queries import _board_staleness, odds_quota_state


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "evidence-v120.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    monkeypatch.setenv("ODDS_EXCLUDED_BOOKMAKERS", "BetRivers")
    init_db()
    return path


# --------------------------------------------------------------------------- #
# Cluster primary selection
# --------------------------------------------------------------------------- #


def test_zero_market_edge_is_not_treated_as_missing() -> None:
    """A 0.0 edge is market-neutral, not absent, and must outrank a negative edge."""
    neutral = {"id": 1, "side": "MORE", "model_market_edge": 0.0, "probability_more": 0.55, "confidence": 70}
    negative = {"id": 2, "side": "MORE", "model_market_edge": -0.5, "probability_more": 0.99, "confidence": 99}
    assert max([neutral, negative], key=_cluster_score)["id"] == 1
    assert _cluster_score(neutral)[0] == 0.0


def test_missing_market_edge_sorts_below_every_real_edge() -> None:
    missing = {"id": 1, "side": "MORE", "model_market_edge": None, "probability_more": 0.99, "confidence": 99}
    negative = {"id": 2, "side": "MORE", "model_market_edge": -0.9, "probability_more": 0.5, "confidence": 20}
    assert _cluster_score(missing)[0] == MISSING_EDGE_SENTINEL
    assert max([missing, negative], key=_cluster_score)["id"] == 2


def test_cluster_score_uses_the_selected_side_probability() -> None:
    less_side = {"id": 1, "side": "LESS", "model_market_edge": 0.1, "probability_more": 0.2, "probability_less": 0.8, "confidence": 70}
    assert _cluster_score(less_side)[1] == 0.8


def test_graded_cluster_primary_cannot_be_reassigned_later(temp_db: Path) -> None:
    """Once a cluster has been scored, a later capture must not move the primary."""
    game_id, player_id, sync_run_id = _game_and_sync()
    points = _sample_row(game_id, player_id, sync_run_id, "player_points", edge=0.01)
    record_evaluation_candidate(
        prop_snapshot_id=points["prop_snapshot_id"],
        projection_id=points["projection_id"],
        recommendation_id=points["recommendation_id"],
    )
    assert _primary_prop_ids(game_id, player_id) == {points["prop_snapshot_id"]}

    _grade(points["prop_snapshot_id"])

    # A far stronger candidate arrives after the fact and must be recorded but ignored.
    threes = _sample_row(game_id, player_id, sync_run_id, "player_threes", edge=0.99)
    record_evaluation_candidate(
        prop_snapshot_id=threes["prop_snapshot_id"],
        projection_id=threes["projection_id"],
        recommendation_id=threes["recommendation_id"],
    )
    assert _primary_prop_ids(game_id, player_id) == {points["prop_snapshot_id"]}

    with connect() as conn:
        frozen = conn.execute(
            "SELECT COUNT(*) FROM model_evaluation_samples WHERE cluster_primary_frozen_at IS NOT NULL"
        ).fetchone()[0]
    assert frozen >= 1


def test_ungraded_cluster_primary_still_tracks_the_best_candidate(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    weak = _sample_row(game_id, player_id, sync_run_id, "player_points", edge=0.01)
    record_evaluation_candidate(
        prop_snapshot_id=weak["prop_snapshot_id"],
        projection_id=weak["projection_id"],
        recommendation_id=weak["recommendation_id"],
    )
    strong = _sample_row(game_id, player_id, sync_run_id, "player_threes", edge=0.40)
    record_evaluation_candidate(
        prop_snapshot_id=strong["prop_snapshot_id"],
        projection_id=strong["projection_id"],
        recommendation_id=strong["recommendation_id"],
    )
    assert _primary_prop_ids(game_id, player_id) == {strong["prop_snapshot_id"]}


# --------------------------------------------------------------------------- #
# T-60 window
# --------------------------------------------------------------------------- #


def test_pregame_band_runs_from_four_hours_out_to_thirty_minutes() -> None:
    """The band was widened from T-60 +/- 30 once availability was measured: injury
    news arrives a day or more early, so a capture four hours out carries the same
    information while a narrow band collects nothing."""
    assert PREGAME_MIN_MINUTES_TO_TIP == 30
    assert PREGAME_MAX_MINUTES_TO_TIP == 240
    start = "2026-07-25T20:00:00Z"
    # Both edges of the band and the middle all qualify.
    for decision in ("2026-07-25T16:00:00Z", "2026-07-25T19:00:00Z", "2026-07-25T19:30:00Z"):
        assert classify_evaluation_snapshot(decision, start)["t60_qualified"] is True
    # Too early on one side, too close to tip on the other.
    for decision in ("2026-07-25T15:30:00Z", "2026-07-25T19:40:00Z"):
        classified = classify_evaluation_snapshot(decision, start)
        assert classified["pregame_eligible"] is True
        assert classified["t60_qualified"] is False
        assert classified["eligibility_status"] == "early_pregame"
    post = classify_evaluation_snapshot("2026-07-25T20:30:00Z", start)
    assert post["eligibility_status"] == "post_tip_ineligible"
    assert post["pregame_eligible"] is False


def test_distance_to_tip_is_recorded_so_the_band_can_be_tested_later() -> None:
    """Widening only stays defensible if near-tip captures can be compared against
    early ones, which needs the distance on every sample."""
    classified = classify_evaluation_snapshot("2026-07-25T17:00:00Z", "2026-07-25T20:00:00Z")
    assert classified["minutes_to_tip"] == pytest.approx(180.0)


def test_integrity_status_reports_a_distance_histogram(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    _sample_row(game_id, player_id, sync_run_id, "player_points", edge=0.05)
    status = evaluation_integrity_status()
    assert status["capture_band_minutes"]["max_minutes_to_tip"] == 240
    assert "T-240" in status["window_description"]
    histogram = status["distance_histogram"]
    assert sum(bucket["count"] for bucket in histogram) >= 1
    # Nothing outside the band may be counted as qualified.
    for bucket in histogram:
        if bucket["min_minutes"] >= 240:
            assert bucket["qualified_count"] == 0


# --------------------------------------------------------------------------- #
# Evidence separation
# --------------------------------------------------------------------------- #


def test_only_prospective_t60_evidence_is_activation_eligible() -> None:
    assert evidence_block(EVIDENCE_PROSPECTIVE_T60)["activation_eligible"] is True
    assert evidence_block(EVIDENCE_RETROSPECTIVE)["activation_eligible"] is False
    assert evidence_block(EVIDENCE_LEGACY_UNFILTERED)["activation_eligible"] is False
    for category in (EVIDENCE_PROSPECTIVE_T60, EVIDENCE_RETROSPECTIVE, EVIDENCE_LEGACY_UNFILTERED):
        assert evidence_block(category)["note"]


def test_legacy_coverage_always_excludes_untrusted_offers(temp_db: Path) -> None:
    """Excluded bookmakers and supplemental sources are never trusted board data."""
    game_id, player_id, sync_run_id = _game_and_sync()
    keep = _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="FanDuel")
    _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="BetRivers")
    _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="DraftKings", source="bovada_experimental")

    kept_ids = {row["prop_snapshot_id"] for row in _legacy_graded_rows()}
    assert kept_ids == {keep}


def test_strict_temporal_mode_also_drops_post_tip_and_uncut_rows(temp_db: Path) -> None:
    """Rows that would corrupt a skill claim are dropped where skill is scored."""
    game_id, player_id, sync_run_id = _game_and_sync()
    keep = _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="FanDuel")
    post_tip = _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="DraftKings", ingested_at="2026-07-25T21:00:00Z")
    no_cutoff = _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="DraftKings", as_of_time=None)

    coverage_ids = {row["prop_snapshot_id"] for row in _legacy_graded_rows()}
    assert {keep, post_tip, no_cutoff} <= coverage_ids

    strict_ids = {row["prop_snapshot_id"] for row in _legacy_graded_rows(strict_temporal=True)}
    assert strict_ids == {keep}


def test_production_skill_check_never_scores_post_tip_rows(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    _graded_snapshot(game_id, player_id, sync_run_id, bookmaker="DraftKings", ingested_at="2026-07-25T21:00:00Z")
    assert production_skill_check()["count"] == 0


def test_production_skill_check_reports_both_baselines(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    for index in range(4):
        _graded_snapshot(
            game_id,
            player_id,
            sync_run_id,
            bookmaker="FanDuel",
            prop_type=f"player_points_{index}",
            probability=0.7,
            actual_value=1.0,
        )
    skill = production_skill_check()
    assert skill["count"] == 4
    assert skill["evidence"]["category"] == EVIDENCE_RETROSPECTIVE
    assert skill["evidence"]["activation_eligible"] is False
    assert skill["coin_flip_baseline"]["brier"] == pytest.approx(0.25)
    # A confident model that is always wrong must not be reported as beating a coin flip.
    assert skill["beats_coin_flip"] is False
    assert skill["notice"]


def test_production_skill_check_is_empty_without_rows(temp_db: Path) -> None:
    skill = production_skill_check()
    assert skill["count"] == 0
    assert skill["notice"] is None
    assert skill["beats_coin_flip"] is None


# --------------------------------------------------------------------------- #
# Capture self-check
# --------------------------------------------------------------------------- #


def test_capture_self_check_reports_no_capture_on_empty_database(temp_db: Path) -> None:
    check = capture_self_check()
    assert check["status"] == "no_capture"
    assert check["checks"][0]["passed"] is False
    assert check["checks"][0]["remediation"]


def test_capture_self_check_fails_when_no_immutable_decisions_exist(temp_db: Path) -> None:
    """The exact v1.1 failure: snapshots and projections land, decisions never do."""
    game_id, player_id, sync_run_id = _game_and_sync()
    _sample_row(game_id, player_id, sync_run_id, "player_points", edge=0.05, with_decision=False)

    check = capture_self_check(sync_run_id)
    assert check["status"] == "fail"
    assert "immutable_decisions_written" in check["failed_checks"]
    assert "learning_eligible_present" in check["failed_checks"]
    assert check["counts"]["snapshots"] == 1
    assert check["counts"]["decisions"] == 0
    assert check["warnings"]


def test_capture_self_check_passes_on_a_complete_chain(temp_db: Path) -> None:
    game_id, player_id, sync_run_id = _game_and_sync()
    row = _sample_row(game_id, player_id, sync_run_id, "player_points", edge=0.05)
    _market_consensus(game_id, player_id, sync_run_id, row["prop_snapshot_id"])
    record_evaluation_candidate(
        prop_snapshot_id=row["prop_snapshot_id"],
        projection_id=row["projection_id"],
        recommendation_id=row["recommendation_id"],
    )
    check = capture_self_check(sync_run_id)
    assert check["status"] == "pass", check["failed_checks"]
    assert check["counts"]["learning_eligible"] >= 1
    assert check["counts"]["cluster_primary"] >= 1

    readiness = capture_readiness_status()
    assert readiness["chain_proven"] is True
    assert readiness["trusted_immutable_decisions"] >= 1
    assert readiness["samples_remaining"] == 200 - readiness["learning_eligible_cluster_primary"]


def test_capture_readiness_is_not_proven_without_learning_rows(temp_db: Path) -> None:
    readiness = capture_readiness_status()
    assert readiness["chain_proven"] is False
    assert readiness["learning_eligible_cluster_primary"] == 0
    assert "never produced" in readiness["message"]


# --------------------------------------------------------------------------- #
# Quota and board staleness
# --------------------------------------------------------------------------- #


def test_quota_reads_the_most_recent_reading_even_from_a_failed_run(temp_db: Path) -> None:
    """A failed run that burned the quota must not be hidden behind an older success."""
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,requests_used,requests_remaining)
            VALUES ('the_odds_api','today','success',400,100)
            """
        )
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,requests_used,requests_remaining)
            VALUES ('the_odds_api','today','failed',500,0)
            """
        )
    quota = odds_quota_state()
    assert quota["remaining"] == 0
    assert quota["exhausted"] is True
    assert quota["source_sync_status"] == "failed"
    assert any("exhausted" in warning for warning in quota["warnings"])


def test_quota_ignores_runs_that_never_reported_a_count(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,requests_used,requests_remaining)
            VALUES ('the_odds_api','today','success',400,120)
            """
        )
        conn.execute(
            "INSERT INTO source_sync_runs(source,sync_type,status) VALUES ('the_odds_api','game','failed')"
        )
    assert odds_quota_state()["remaining"] == 120


def test_quota_state_is_empty_without_any_reading(temp_db: Path) -> None:
    quota = odds_quota_state()
    assert quota["remaining"] is None
    assert quota["exhausted"] is False
    assert quota["warnings"]


def test_next_action_refuses_workflow_steps_on_a_dead_slate() -> None:
    from app.services.operator import _next_action

    board = {
        "summary": {"games": 4, "markets": 128, "offers": 355},
        "ready_edges": [],
        "board_staleness": _board_staleness(13306, past_games=4, upcoming_games=0),
    }
    capture = {"eligible_game_ids": [1, 2]}
    live_quota = {"quota": {"remaining": 120, "exhausted": False}}
    dead_quota = {"quota": {"remaining": 0, "exhausted": True}}

    assert _next_action(board, {}, {}, {}, capture, live_quota) == "refresh_board_slate_complete"
    assert _next_action(board, {}, {}, {}, capture, dead_quota) == "restore_odds_quota"

    live_board = {**board, "board_staleness": _board_staleness(20, past_games=0, upcoming_games=4)}
    assert _next_action(live_board, {}, {}, {}, capture, live_quota) == "capture_t60_core"
    assert _next_action(live_board, {}, {}, {}, capture, dead_quota) == "restore_odds_quota"


def test_completed_slate_is_not_reported_as_upcoming() -> None:
    stale = _board_staleness(13306, past_games=4, upcoming_games=0)
    assert stale["status"] == "slate_complete"
    assert stale["level"] == "danger"
    assert stale["actionable"] is False

    warning = _board_staleness(60 * 24, past_games=0, upcoming_games=3)
    assert warning["status"] == "stale"
    assert warning["actionable"] is True

    fresh = _board_staleness(15, past_games=0, upcoming_games=3)
    assert fresh["status"] == "fresh"
    assert fresh["level"] == "info"

    unknown = _board_staleness(None, past_games=0, upcoming_games=0)
    assert unknown["status"] == "unknown"
    assert unknown["actionable"] is False


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _game_and_sync() -> tuple[int, int, int]:
    from app.services.entity_matching import ensure_player

    player_id = ensure_player("the_odds_api", "v120-player", "Evidence Player")
    with connect() as conn:
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                VALUES ('the_odds_api','v120-game','WNBA','2026-07-25T20:00:00Z','2026-07-25','Home','Away','scheduled')
                """
            ).lastrowid
        )
        sync_run_id = int(
            conn.execute(
                """
                INSERT INTO source_sync_runs(source,sync_type,status,started_at,finished_at,market_mode,metadata_json)
                VALUES ('the_odds_api','game','success','2026-07-25T19:00:00Z','2026-07-25T19:00:01Z','core','{}')
                """
            ).lastrowid
        )
    return game_id, player_id, sync_run_id


def _insert_snapshot(
    game_id: int,
    player_id: int,
    sync_run_id: int,
    *,
    prop_type: str,
    bookmaker: str = "FanDuel",
    source: str = "the_odds_api",
    ingested_at: str = "2026-07-25T19:00:00Z",
    line_value: float = 10.5,
) -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source,bookmaker,game_id,player_id,prop_type,line_value,over_price,under_price,
                  market_key,sync_run_id,ingested_at,source_updated_at
                ) VALUES (?,?,?,?,?,?,-110,-110,?,?,?,?)
                """,
                (source, bookmaker, game_id, player_id, prop_type, line_value, prop_type, sync_run_id, ingested_at, ingested_at),
            ).lastrowid
        )


def _insert_projection(prop_id: int, *, probability: float = 0.62, as_of_time: str | None = "2026-07-25T19:00:00Z") -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id,model_version,projected_mean,projected_median,prob_over,prob_under,
                  probability_more,probability_less,confidence,inputs_hash,as_of_time,
                  feature_cutoff_time,feature_set_version,evidence_json
                ) VALUES (?,'player_history_v3',12,12,?,?,?,?,76,?,?,?,'player_history_v3_features','{}')
                """,
                (
                    prop_id,
                    probability,
                    1 - probability,
                    probability,
                    1 - probability,
                    f"v120-{prop_id}",
                    as_of_time,
                    as_of_time,
                ),
            ).lastrowid
        )


def _sample_row(
    game_id: int,
    player_id: int,
    sync_run_id: int,
    prop_type: str,
    *,
    edge: float,
    with_decision: bool = True,
) -> dict[str, int]:
    prop_id = _insert_snapshot(game_id, player_id, sync_run_id, prop_type=prop_type)
    projection_id = _insert_projection(prop_id)
    with connect() as conn:
        recommendation_id = int(
            conn.execute(
                "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')",
                (projection_id,),
            ).lastrowid
        )
        if with_decision:
            conn.execute(
                """
                INSERT INTO prediction_decisions(
                  prop_snapshot_id,projection_id,recommendation_id,decision_key,model_version,decision_time,
                  source,source_trust,source_sync_run_id,label,side,confidence,
                  probability_more,probability_less,model_market_edge,positive_market_edge,
                  decision_snapshot_json
                ) VALUES (?,?,?,?,'player_history_v3','2026-07-25T19:00:00Z','the_odds_api','primary',?,
                  'PLAY','MORE',76,0.62,0.38,?,?,?)
                """,
                (
                    prop_id,
                    projection_id,
                    recommendation_id,
                    f"decision-{prop_id}",
                    sync_run_id,
                    edge,
                    1 if edge > 0 else 0,
                    json.dumps({"schema_version": "test", "prop_snapshot_id": prop_id}),
                ),
            )
    return {"prop_snapshot_id": prop_id, "projection_id": projection_id, "recommendation_id": recommendation_id}


def _market_consensus(game_id: int, player_id: int, sync_run_id: int, prop_id: int) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO market_consensus_snapshots(
              prop_snapshot_id,game_id,player_id,prop_type,source_sync_run_id,main_prop_snapshot_id,
              main_bookmaker,main_line,bookmaker_count,offer_count,same_line_book_count
            ) VALUES (?,?,?,'player_points',?,?, 'FanDuel',10.5,3,3,3)
            """,
            (prop_id, game_id, player_id, sync_run_id, prop_id),
        )


def _grade(prop_id: int, *, actual_value: float = 14.0, result: str = "hit") -> int:
    with connect() as conn:
        outcome_id = int(
            conn.execute(
                "INSERT INTO outcomes(prop_snapshot_id,actual_value,result) VALUES (?,?,?)",
                (prop_id, actual_value, result),
            ).lastrowid
        )
        recommendation_id = conn.execute(
            """
            SELECT r.id FROM recommendations r
            JOIN prop_projections pp ON pp.id=r.projection_id
            WHERE pp.prop_snapshot_id=? ORDER BY r.id DESC LIMIT 1
            """,
            (prop_id,),
        ).fetchone()
        if recommendation_id:
            conn.execute(
                "INSERT INTO graded_results(recommendation_id,outcome_id,hit,projection_error) VALUES (?,?,?,?)",
                (int(recommendation_id[0]), outcome_id, 1 if result == "hit" else 0, 2.0),
            )
    return outcome_id


def _graded_snapshot(
    game_id: int,
    player_id: int,
    sync_run_id: int,
    *,
    bookmaker: str,
    source: str = "the_odds_api",
    ingested_at: str = "2026-07-25T19:00:00Z",
    as_of_time: str | None = "2026-07-25T19:00:00Z",
    prop_type: str = "player_points",
    probability: float = 0.62,
    actual_value: float = 14.0,
) -> int:
    prop_id = _insert_snapshot(
        game_id, player_id, sync_run_id, prop_type=prop_type, bookmaker=bookmaker, source=source, ingested_at=ingested_at
    )
    projection_id = _insert_projection(prop_id, probability=probability, as_of_time=as_of_time)
    with connect() as conn:
        conn.execute(
            "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')",
            (projection_id,),
        )
    _grade(prop_id, actual_value=actual_value)
    return prop_id


def _primary_prop_ids(game_id: int, player_id: int) -> set[int]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT prop_snapshot_id FROM model_evaluation_samples
            WHERE game_id=? AND player_id=? AND cluster_primary=1
            """,
            (game_id, player_id),
        ).fetchall()
    return {int(row[0]) for row in rows}
