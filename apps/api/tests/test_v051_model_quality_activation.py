from __future__ import annotations

from pathlib import Path
import asyncio

import pytest

from app.db import connect, init_db, json_dumps
from app.services.closing_lines import closing_lines_summary, compute_closing_lines
from app.services.entity_matching import ensure_player
from app.services.model_quality import clv_readiness, probability_coverage
from app.services.model_quality_activation import activate_model_quality
from app.services.reconciliation_audit import reconciliation_audit, score_candidate


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v051.db"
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


def _game(
    source: str,
    source_event_id: str,
    home: str = "New York Liberty",
    away: str = "Las Vegas Aces",
    *,
    status: str = "scheduled",
    start: str = "2026-06-01T22:00:00Z",
    game_date: str = "2026-06-01",
) -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES (?, ?, 'WNBA', ?, ?, ?, ?, ?)
                """,
                (source, source_event_id, start, game_date, home, away, status),
            ).lastrowid
        )


def _prop(
    game_id: int,
    player_id: int,
    *,
    line: float = 10.5,
    source_updated_at: str = "2026-06-01T21:30:00Z",
    side: str = "MORE",
    with_probability: bool = True,
) -> tuple[int, int]:
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id, source_updated_at
                )
                VALUES ('the_odds_api', 'Book A', ?, ?, 'player_points', ?, -110, -110, 'player_points', ?, ?)
                """,
                (game_id, player_id, line, _sync(), source_updated_at),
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
                VALUES (?, 'player_history_v1', ?, ?, ?, ?, ?, ?, ?, 72, ?)
                """,
                (
                    prop_id,
                    line + 2,
                    line + 2,
                    0.61 if with_probability else None,
                    0.39 if with_probability else None,
                    0.61 if with_probability else None,
                    0.39 if with_probability else None,
                    line + 2,
                    f"hash-{prop_id}",
                ),
            ).lastrowid
        )
        rec_id = int(
            conn.execute(
                "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', ?, 'test')",
                (projection_id, side),
            ).lastrowid
        )
    return prop_id, rec_id


def _graded(prop_id: int, rec_id: int | None) -> None:
    with connect() as conn:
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


def test_reconciliation_candidate_scoring_alias_date_tolerance_and_ambiguity(temp_db: Path) -> None:
    odds_game = _game("the_odds_api", "odds-1", home="NY", away="LV", start="2026-06-02T00:30:00Z", game_date="2026-06-02")
    espn_game = _game("espn", "espn-1", home="New York Liberty", away="Las Vegas Aces", start="2026-06-01T23:30:00Z", game_date="2026-06-01")
    _game("espn", "espn-2", home="New York Liberty", away="Las Vegas Aces", start="2026-06-01T23:40:00Z", game_date="2026-06-01")
    player_id = ensure_player("the_odds_api", "p1", "Alias Player")
    _prop(odds_game, player_id)

    with connect() as conn:
        odds = dict(conn.execute("SELECT * FROM games WHERE id = ?", (odds_game,)).fetchone())
        espn = dict(conn.execute("SELECT * FROM games WHERE id = ?", (espn_game,)).fetchone())
    candidate = score_candidate(odds, espn)
    assert candidate is not None
    assert candidate["candidate_score"] >= 80
    assert "both_teams_match" in candidate["match_reasons"]

    audit = reconciliation_audit()
    row = audit["unlinked_odds_games"][0]
    assert row["candidate_count"] == 2
    assert row["ambiguous"] is True
    assert row["prop_count"] == 1


def test_closing_line_idempotency_dry_run_and_reason_reporting(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "Closing Player")
    missing_start = _game("the_odds_api", "odds-missing-start", start="", game_date="2026-06-01")
    valid_game = _game("the_odds_api", "odds-valid")
    _prop(missing_start, player_id, source_updated_at="2026-06-01T18:00:00Z")
    _prop(valid_game, player_id, source_updated_at="2026-06-01T21:00:00Z")

    dry = compute_closing_lines({"dry_run": True})
    assert dry["dry_run"] is True
    assert closing_lines_summary()["summary"]["total"] == 0

    first = compute_closing_lines()
    second = compute_closing_lines()
    assert first["processed"] == second["processed"] == 2
    summary = closing_lines_summary()
    assert summary["summary"]["total"] == 2
    assert summary["summary"]["available"] == 1
    reasons = {row["unavailable_reason"] for row in summary["by_method"]}
    assert "missing_game_start" in reasons


def test_probability_coverage_reports_side_specific_and_missing_rows(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "Probability Player")
    game_id = _game("the_odds_api", "odds-1")
    prop_with, rec_with = _prop(game_id, player_id, with_probability=True)
    prop_missing, _ = _prop(game_id, player_id, with_probability=True)
    _graded(prop_with, rec_with)
    _graded(prop_missing, None)

    coverage = probability_coverage()
    assert coverage["summary"]["graded_rows"] == 2
    assert coverage["summary"]["with_probability"] == 1
    assert coverage["summary"]["missing_probability"] == 1
    assert coverage["missing_reasons"][0]["reason"] == "missing_side_and_probability"


def test_clv_readiness_explains_missing_and_overlap(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "CLV Ready Player")
    game_id = _game("the_odds_api", "odds-1")
    prop_id, rec_id = _prop(game_id, player_id)
    _graded(prop_id, rec_id)

    before = clv_readiness()
    assert before["summary"]["graded_with_closing"] == 0
    assert before["missing_reasons"][0]["reason"] == "closing_proxies_not_computed"

    compute_closing_lines()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO closing_line_snapshots(
              group_key, game_id, player_id, prop_type, bookmaker, closing_prop_snapshot_id,
              closing_line_value, selection_method
            ) VALUES (?, ?, ?, 'player_points', 'Book B', ?, 10.5, 'latest_before_start')
            """,
            (f"{game_id}:{player_id}:player_points:Book B", game_id, player_id, prop_id),
        )
    after = clv_readiness()
    assert after["summary"]["closing_snapshots"] == 2
    assert after["summary"]["graded_with_closing"] == 1
    assert after["summary"]["overlap_rate"] == pytest.approx(1.0)


def test_future_unlinked_games_are_not_grade_eligible_reconciliation_work(temp_db: Path) -> None:
    future_game = _game(
        "the_odds_api",
        "future-game",
        start="2099-07-15T22:00:00Z",
        game_date="2099-07-15",
    )
    player_id = ensure_player("the_odds_api", "future-player", "Future Player")
    _prop(future_game, player_id)
    audit = reconciliation_audit()
    assert audit["summary"]["unlinked_odds_games"] == 1
    assert audit["summary"]["grade_eligible_unlinked_odds_games"] == 0
    assert audit["summary"]["scheduled_unlinked_odds_games"] == 1
    assert audit["recommendations"] == []


def test_model_quality_activation_runs_without_live_refresh(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "Activation Player")
    _prop(_game("the_odds_api", "odds-1"), player_id)
    result = asyncio.run(activate_model_quality(auto_reconcile=True, compute_closing=True, grade_finals=True, refresh_board=False))
    assert result["ok"] is True
    assert result["after"]["closing_snapshots"] == 1
    assert {step["name"] for step in result["steps"]} == {"reconciliation", "closing_lines", "grading"}
