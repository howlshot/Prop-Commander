from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db, json_dumps
from app.services.closing_lines import closing_lines_summary, compute_closing_lines
from app.services.clv import clv_block, side_adjusted_delta
from app.services.entity_matching import ensure_player
from app.services.grading_audit import grading_coverage
from app.services.evaluation_integrity import record_evaluation_candidate
from app.services.model_quality import calibration, performance
from app.services.reconciliation_audit import create_manual_link, reconciliation_audit, unlink_game


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v05.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', ?)",
                (json_dumps({}),),
            ).lastrowid
        )


def _game(source: str, source_event_id: str, *, status: str = "scheduled", start: str = "2026-06-01T22:00:00Z") -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES (?, ?, 'WNBA', ?, '2026-06-01', 'New York Liberty', 'Las Vegas Aces', ?)
                """,
                (source, source_event_id, start, status),
            ).lastrowid
        )


def _prop(game_id: int, player_id: int, sync_id: int, *, line: float, source_updated_at: str, bookmaker: str = "Book A") -> tuple[int, int]:
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id, source_updated_at, ingested_at
                )
                VALUES ('the_odds_api', ?, ?, ?, 'player_points', ?, -110, -110, 'player_points', ?, ?, ?)
                """,
                (bookmaker, game_id, player_id, line, sync_id, source_updated_at, source_updated_at),
            ).lastrowid
        )
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id, model_version, projected_mean, projected_median,
                  prob_over, prob_under, probability_more, probability_less,
                  fair_line, confidence, inputs_hash
                )
                VALUES (?, 'player_history_v1', ?, ?, 0.60, 0.40, 0.60, 0.40, ?, 72, ?)
                """,
                (prop_id, line + 2, line + 2, line + 2, f"hash-{prop_id}"),
            ).lastrowid
        )
        rec_id = int(
            conn.execute(
                "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test')",
                (projection_id,),
            ).lastrowid
        )
    return prop_id, rec_id


def _freeze_evaluation(prop_id: int, recommendation_id: int) -> None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT pp.id AS projection_id,pp.model_version,pp.confidence,pp.probability_more,
              pp.probability_less,r.label,r.side,pps.ingested_at
            FROM recommendations r
            JOIN prop_projections pp ON pp.id=r.projection_id
            JOIN player_prop_snapshots pps ON pps.id=pp.prop_snapshot_id
            WHERE r.id=?
            """,
            (recommendation_id,),
        ).fetchone()
        decision_id = int(
            conn.execute(
                """
                INSERT INTO prediction_decisions(
                  prop_snapshot_id,projection_id,recommendation_id,model_version,decision_time,
                  label,side,confidence,probability_more,probability_less,decision_snapshot_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    prop_id,row["projection_id"],recommendation_id,row["model_version"],row["ingested_at"],
                    row["label"],row["side"],row["confidence"],row["probability_more"],row["probability_less"],
                    json_dumps({"decision": {"label": row["label"], "side": row["side"]}}),
                ),
            ).lastrowid
        )
    sample = record_evaluation_candidate(
        prop_snapshot_id=prop_id,
        projection_id=int(row["projection_id"]),
        recommendation_id=recommendation_id,
    )
    assert sample and sample["prediction_decision_id"] == decision_id


def test_reconciliation_audit_manual_link_and_unlink(temp_db: Path) -> None:
    odds_game = _game("the_odds_api", "odds-1")
    espn_game = _game("espn", "espn-1")

    audit = reconciliation_audit()
    assert audit["summary"]["unlinked_odds_games"] == 1
    assert audit["unlinked_odds_games"][0]["candidate_count"] == 1

    link = create_manual_link(odds_game, espn_game, notes="verified test")
    assert link["manual"] == 1
    assert reconciliation_audit()["summary"]["linked_games"] == 1

    unlinked = unlink_game(int(link["id"]))
    assert unlinked is not None
    assert reconciliation_audit()["summary"]["linked_games"] == 0


def test_closing_line_proxy_selects_latest_snapshot_before_start(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "Quality Player")
    game_id = _game("the_odds_api", "odds-1", start="2026-06-01T22:00:00Z")
    first_sync = _sync()
    second_sync = _sync()
    third_sync = _sync()
    _prop(game_id, player_id, first_sync, line=10.5, source_updated_at="2026-06-01T18:00:00Z")
    selected_prop_id, _ = _prop(game_id, player_id, second_sync, line=11.5, source_updated_at="2026-06-01T21:30:00Z")
    _prop(game_id, player_id, third_sync, line=12.5, source_updated_at="2026-06-01T22:30:00Z")

    result = compute_closing_lines()
    assert result["processed"] == 1
    assert result["unavailable"] == 0
    summary = closing_lines_summary()
    assert summary["summary"]["available"] == 1
    closing = summary["examples"][0]
    assert closing["closing_prop_snapshot_id"] == selected_prop_id
    assert closing["closing_line_value"] == pytest.approx(11.5)
    assert closing["selection_method"] == "latest_before_start"


def test_side_aware_clv_more_and_less(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "CLV Player")
    game_id = _game("the_odds_api", "odds-1")
    sync_id = _sync()
    _prop(game_id, player_id, sync_id, line=11.5, source_updated_at="2026-06-01T21:30:00Z")
    compute_closing_lines()

    assert side_adjusted_delta("MORE", 10.5, 11.5) == pytest.approx(1.0)
    assert side_adjusted_delta("LESS", 12.5, 11.5) == pytest.approx(1.0)
    more = clv_block(game_id=game_id, player_id=player_id, prop_type="player_points", side="MORE", watched_line=10.5, watched_bookmaker="Book A")
    less = clv_block(game_id=game_id, player_id=player_id, prop_type="player_points", side="LESS", watched_line=12.5, watched_bookmaker="Book A")
    assert more["beat_closing_line"] is True
    assert less["beat_closing_line"] is True


def test_grading_coverage_calibration_and_performance(
    temp_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    player_id = ensure_player("the_odds_api", "p1", "Graded Player")
    odds_game = _game("the_odds_api", "odds-1", status="final")
    espn_game = _game("espn", "espn-1", status="final")
    create_manual_link(odds_game, espn_game)
    prop_id, rec_id = _prop(odds_game, player_id, _sync(), line=10.5, source_updated_at="2026-06-01T21:30:00Z")
    _freeze_evaluation(prop_id, rec_id)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(player_id, game_id, source, source_game_id, source_player_id, game_date, minutes, points)
            VALUES (?, ?, 'espn', 'espn-1', 'p1', '2026-06-01', 31, 14)
            """,
            (player_id, espn_game),
        )
        outcome_id = int(
            conn.execute(
                "INSERT INTO outcomes(prop_snapshot_id, actual_value, result, graded_at) VALUES (?, 14, 'hit', CURRENT_TIMESTAMP)",
                (prop_id,),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO graded_results(recommendation_id, outcome_id, hit, projection_error) VALUES (?, ?, 1, 1.5)",
            (rec_id, outcome_id),
        )

    coverage = grading_coverage()
    assert coverage["summary"]["eligible_for_grading"] == 1
    assert coverage["summary"]["graded"] == 1
    assert coverage["summary"]["coverage_rate"] == pytest.approx(1.0)

    calls = 0

    def counted_clv(**_kwargs):
        nonlocal calls
        calls += 1
        return {"available": False, "missing_reason": "test"}

    monkeypatch.setattr("app.services.model_quality.clv_block", counted_clv)
    calibration_data = calibration({"min_count": 1})
    performance_data = performance({"min_count": 1})
    assert calibration_data["summary"]["graded_count"] == 1
    assert performance_data["by_recommendation"][0]["hit_rate"] == pytest.approx(1.0)
    assert calls == 1
