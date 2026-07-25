from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.board_sources import (
    activate_bovada_fallback,
    board_source_status,
    deactivate_bovada_fallback,
)
from app.services.grading import grade_final_games
from app.services.queries import dashboard_grouped
from app.services.source_coverage import source_coverage


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "app.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("EXPERIMENTAL_BOVADA_ENABLED", "true")
    init_db()
    return db_path


def _seed_supplemental_run() -> int:
    with connect() as conn:
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,home_team,away_team,status)
                VALUES ('the_odds_api','event-1','WNBA','2027-07-22T23:00:00Z','New York Liberty','Chicago Sky','scheduled')
                """
            ).lastrowid
        )
        player_id = int(
            conn.execute(
                """
                INSERT INTO players(name,sport,normalized_name,source,source_id)
                VALUES ('Sample Player','WNBA','sample player','the_odds_api','player-1')
                """
            ).lastrowid
        )
        run_id = int(
            conn.execute(
                """
                INSERT INTO supplemental_source_runs(
                  source,provider,status,started_at,finished_at,fetched_events,
                  fetched_markets,parsed_offers,parse_failures
                ) VALUES (
                  'bovada_experimental','bovada','success','2027-07-22T12:00:00+00:00',
                  '2027-07-22T12:01:00+00:00',1,1,1,0
                )
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO supplemental_prop_offers(
              source,provider,source_event_id,source_market_id,source_selection_id,
              source_start_time,source_home_team,source_away_team,game_id,player_id,
              player_name,team_name,opponent_name,prop_type,market_label,line_value,
              over_price,under_price,bookmaker,source_updated_at,fetched_at,confidence,
              parse_status,supplemental_run_id
            ) VALUES (
              'bovada_experimental','bovada','event-1','market-1','over:under',
              '2027-07-22T23:00:00Z','New York Liberty','Chicago Sky',?,?,
              'Sample Player','New York Liberty','Chicago Sky','player_points','Total Points',18.5,
              -110,-110,'Bovada','2027-07-22T12:00:00Z','2027-07-22 12:00:30',0.95,
              'parsed',?
            )
            """,
            (game_id, player_id, run_id),
        )
    return run_id


def _fake_projection_builder(prop_snapshot_id: int) -> None:
    with connect() as conn:
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id,model_version,projected_mean,projected_median,
                  prob_over,prob_under,fair_line,confidence,inputs_hash,
                  probability_more,probability_less,evidence_json
                ) VALUES (?, 'player_history_v3', 20.0, 20.0, 0.60, 0.40, 20.0, 70, ?, 0.60, 0.40, '{}')
                """,
                (prop_snapshot_id, f"fallback-{prop_snapshot_id}"),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO recommendations(projection_id,label,side,quick_reason,drivers_json,risks_json)
            VALUES (?, 'PLAY', 'MORE', 'Fixture projection', '[]', '[]')
            """,
            (projection_id,),
        )


def test_fallback_dry_run_and_confirmation_are_non_mutating(temp_db: Path) -> None:
    run_id = _seed_supplemental_run()
    preview = activate_bovada_fallback(supplemental_run_id=run_id, dry_run=True)
    assert preview["status"] == "dry_run"
    assert preview["plan"]["offers"] == 1
    assert preview["plan"]["learning_eligible"] is False
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM player_prop_snapshots").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM board_source_activations").fetchone()[0] == 0

    with pytest.raises(ValueError, match="confirm_experimental"):
        activate_bovada_fallback(supplemental_run_id=run_id, dry_run=False)
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM player_prop_snapshots").fetchone()[0] == 0


def test_fallback_activation_is_source_tagged_reversible_and_idempotent(temp_db: Path) -> None:
    run_id = _seed_supplemental_run()
    result = activate_bovada_fallback(
        supplemental_run_id=run_id,
        dry_run=False,
        confirm_experimental=True,
        projection_builder=_fake_projection_builder,
    )
    assert result["status"] == "success"
    assert result["promoted_offers"] == 1
    assert result["board_source"]["provisional"] is True

    with connect() as conn:
        snapshot = conn.execute("SELECT * FROM player_prop_snapshots").fetchone()
        assert snapshot["source"] == "bovada_experimental"
        assert snapshot["bookmaker"] == "Bovada"
        assert conn.execute("SELECT COUNT(*) FROM model_evaluation_samples").fetchone()[0] == 0

    board = dashboard_grouped()
    assert board["board_source"]["source"] == "bovada_experimental"
    assert board["board_source"]["learning_eligible"] is False
    assert board["markets"][0]["odds_source"]["provisional"] is True
    assert board["markets"][0]["best_offer"]["source"] == "bovada_experimental"
    assert source_coverage()["policy"]["supplemental_affects_board"] is True

    duplicate = activate_bovada_fallback(
        supplemental_run_id=run_id,
        dry_run=False,
        confirm_experimental=True,
        projection_builder=_fake_projection_builder,
    )
    assert duplicate["duplicate"] is True
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM player_prop_snapshots").fetchone()[0] == 1

    deactivated = deactivate_bovada_fallback()
    assert deactivated["deactivated_count"] == 1
    assert board_source_status()["provisional"] is False
    assert source_coverage()["policy"]["supplemental_affects_board"] is False


def test_provisional_snapshots_are_excluded_from_grading(temp_db: Path) -> None:
    run_id = _seed_supplemental_run()
    activate_bovada_fallback(
        supplemental_run_id=run_id,
        dry_run=False,
        confirm_experimental=True,
        projection_builder=_fake_projection_builder,
    )
    result = grade_final_games()
    assert result["graded"] == 0
    assert result["skipped"] == 0
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM grading_skips").fetchone()[0] == 0


def test_activation_links_legacy_offers_to_their_source_run(temp_db: Path) -> None:
    run_id = _seed_supplemental_run()
    with connect() as conn:
        conn.execute("UPDATE supplemental_prop_offers SET supplemental_run_id=NULL,confidence=0.78")

    preview = activate_bovada_fallback(supplemental_run_id=run_id, dry_run=True)
    assert preview["plan"]["offers"] == 1
    activate_bovada_fallback(
        supplemental_run_id=run_id,
        dry_run=False,
        confirm_experimental=True,
        projection_builder=_fake_projection_builder,
    )
    with connect() as conn:
        offer = conn.execute("SELECT * FROM supplemental_prop_offers").fetchone()
        assert offer["supplemental_run_id"] == run_id
        assert offer["promoted_to_prop_snapshot_id"] is not None


def test_moderate_identity_is_rejected_when_source_team_is_off_game(temp_db: Path) -> None:
    run_id = _seed_supplemental_run()
    with connect() as conn:
        conn.execute("UPDATE supplemental_prop_offers SET confidence=0.78,team_name='Las Vegas Aces'")
    with pytest.raises(ValueError, match="no safely matched offers"):
        activate_bovada_fallback(supplemental_run_id=run_id, dry_run=True)
