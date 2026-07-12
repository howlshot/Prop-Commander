from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player
from app.services.evaluation_integrity import classify_evaluation_snapshot, evaluation_integrity_status, record_evaluation_candidate
from app.services.queries import _context_coverage_status
from app.services.grading import grade_final_games
from app.services.matchup_context import _rank_block
from app.services.player_splits import player_logs
from app.services.probability_calibration import _selected_probability, apply_isotonic, fit_isotonic, rebuild_probability_calibration


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "integrity.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    init_db()
    return path


def test_rank_one_by_most_allowed_has_high_percentile(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.matchup_context._league_distribution",
        lambda _role, _stat, as_of=None: [
            {"team_id": 1, "average": 20},
            {"team_id": 2, "average": 15},
            {"team_id": 3, "average": 10},
            {"team_id": 4, "average": 5},
        ],
    )
    assert _rank_block(1, "wing_scorer", "points")["percentile_high_allowed"] == 100
    assert _rank_block(4, "wing_scorer", "points")["percentile_high_allowed"] == 0


def test_player_logs_exclude_target_and_future_games(temp_db: Path) -> None:
    player_id = ensure_player("espn", "as-of-player", "As Of Player")
    with connect() as conn:
        for index, date in enumerate(("2026-06-01", "2026-06-05", "2026-06-10"), start=1):
            game_id = int(
                conn.execute(
                    "INSERT INTO games(source,source_event_id,sport,game_date,status) VALUES ('espn',?,'WNBA',?,'final')",
                    (f"g-{index}", date),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(player_id,game_id,source,source_game_id,source_player_id,game_date,minutes,points)
                VALUES (?,?,'espn',?,?,?,30,?)
                """,
                (player_id, game_id, f"g-{index}", "as-of-player", date, index * 10),
            )
    logs = player_logs(player_id, limit=20, as_of="2026-06-05T17:00:00Z")
    assert [row["game_date"] for row in logs] == ["2026-06-01"]


def test_grading_skips_linked_game_until_final(temp_db: Path) -> None:
    player_id = ensure_player("espn", "grade-player", "Grade Player")
    with connect() as conn:
        odds_game = int(conn.execute("INSERT INTO games(source,source_event_id,status) VALUES ('the_odds_api','odds','scheduled')").lastrowid)
        espn_game = int(conn.execute("INSERT INTO games(source,source_event_id,status) VALUES ('espn','espn','in_progress')").lastrowid)
        conn.execute("INSERT INTO game_source_links(odds_game_id,espn_game_id,match_method,confidence) VALUES (?,?,'test',1.0)", (odds_game, espn_game))
        conn.execute(
            "INSERT INTO player_game_logs(player_id,game_id,source,source_game_id,source_player_id,game_date,minutes,points) VALUES (?,?,'espn','espn','grade-player','2026-07-10',10,8)",
            (player_id, espn_game),
        )
        prop_id = int(conn.execute("INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key) VALUES ('the_odds_api','Book',?,?,'player_points',10.5,'player_points')", (odds_game, player_id)).lastrowid)
        projection_id = int(conn.execute("INSERT INTO prop_projections(prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,confidence,inputs_hash) VALUES (?,'player_history_v3',12,0.6,0.4,70,'hash')", (prop_id,)).lastrowid)
        conn.execute("INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')", (projection_id,))
    result = grade_final_games()
    assert result["graded"] == 0
    assert result["skipped_reasons"][0]["reason"] == "game_not_final"


def test_calibration_uses_empirical_probability_and_standard_pav(temp_db: Path) -> None:
    row = {
        "side": "MORE",
        "raw_probability_more": 0.9,
        "empirical_probability_more": 0.62,
        "probability_more": 0.7,
    }
    assert _selected_probability(row) == pytest.approx(0.62)
    knots = fit_isotonic([(0.5, 0), (0.6, 1), (0.7, 0), (0.8, 1)])
    values = [apply_isotonic(value, knots) for value in (0.5, 0.6, 0.7, 0.8)]
    assert values == sorted(values)
    assert values[0] == 0
    assert values[-1] == 1


def test_profile_activation_requires_walk_forward_improvement(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {
            "game_date": f"2026-06-{index // 10 + 1:02d}",
            "game_id": index // 10 + 1,
            "player_id": index % 10 + 1,
            "prop_snapshot_id": index + 1,
            "prop_type": "player_points",
            "market_family": "points",
            "side": "MORE",
            "label": "PLAY",
            "confidence": 70,
            "probability": 0.6,
            "hit": index % 2,
        }
        for index in range(200)
    ]
    monkeypatch.setattr("app.services.probability_calibration._training_rows", lambda _version: rows)
    monkeypatch.setattr(
        "app.services.probability_calibration._walk_forward_metrics",
        lambda _rows: {"evaluated_rows": 100, "evaluated_game_dates": 10, "raw_brier": 0.25, "calibrated_brier": 0.24, "warning": None},
    )
    assert rebuild_probability_calibration(dry_run=True)["active_profiles"] > 0
    monkeypatch.setattr(
        "app.services.probability_calibration._walk_forward_metrics",
        lambda _rows: {"evaluated_rows": 100, "evaluated_game_dates": 10, "raw_brier": 0.25, "calibrated_brier": 0.26, "warning": None},
    )
    assert rebuild_probability_calibration(dry_run=True)["active_profiles"] == 0


def test_t60_sample_keeps_closest_trusted_pregame_snapshot(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "sample-player", "Sample Player")
    with connect() as conn:
        game_id = int(conn.execute("INSERT INTO games(source,source_event_id,commence_time,game_date,status) VALUES ('the_odds_api','game','2026-07-11T20:00:00Z','2026-07-11','scheduled')").lastrowid)

    def insert(decision_time: str) -> tuple[int, int, int]:
        with connect() as conn:
            prop_id = int(conn.execute("INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key,ingested_at) VALUES ('the_odds_api','Book',?,?,'player_points',10.5,'player_points',?)", (game_id, player_id, decision_time)).lastrowid)
            projection_id = int(conn.execute("INSERT INTO prop_projections(prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,confidence,inputs_hash,as_of_time) VALUES (?,'player_history_v3',12,0.6,0.4,70,?,?)", (prop_id, f"hash-{prop_id}", decision_time)).lastrowid)
            recommendation_id = int(conn.execute("INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')", (projection_id,)).lastrowid)
        return prop_id, projection_id, recommendation_id

    first = insert("2026-07-11T18:00:00Z")
    second = insert("2026-07-11T19:05:00Z")
    record_evaluation_candidate(prop_snapshot_id=first[0], projection_id=first[1], recommendation_id=first[2])
    record_evaluation_candidate(prop_snapshot_id=second[0], projection_id=second[1], recommendation_id=second[2])
    status = evaluation_integrity_status()
    assert status["samples"][0]["count"] == 1
    with connect() as conn:
        selected = conn.execute("SELECT prop_snapshot_id,distance_seconds FROM model_evaluation_samples").fetchone()
    assert selected["prop_snapshot_id"] == second[0]
    assert selected["distance_seconds"] == 300


def test_evaluation_classifies_t60_early_and_post_tip() -> None:
    start = "2026-07-11T20:00:00Z"
    assert classify_evaluation_snapshot("2026-07-11T19:05:00Z", start)["eligibility_status"] == "t60_qualified"
    assert classify_evaluation_snapshot("2026-07-11T03:00:00Z", start)["eligibility_status"] == "early_pregame"
    assert classify_evaluation_snapshot("2026-07-11T20:23:00Z", start)["eligibility_status"] == "post_tip_ineligible"


def test_context_coverage_requires_same_game_and_current_board(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTEXT_FRESHNESS_MINUTES", "180")
    latest = {
        "game_ids": [10],
        "started_at": "2026-07-11T18:00:00Z",
        "finished_at": "2026-07-11T18:05:00Z",
    }
    assert _context_coverage_status(latest, 11, "2026-07-11T17:00:00Z")["status"] == "missing"
    assert _context_coverage_status(latest, 10, "2026-07-11T19:00:00Z")["status"] == "stale"
