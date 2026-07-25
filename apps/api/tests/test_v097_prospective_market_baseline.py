from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db, json_dumps
from app.main import app
from app.services.entity_matching import ensure_player, ensure_team
from app.services.espn import _upsert_scoreboard_event, normalize_espn_game_status
from app.services.evaluation_integrity import (
    record_evaluation_candidate,
    refresh_evaluation_context_provenance,
    t60_capture_plan,
)
from app.services.grading import grade_final_games
from app.services.grading_audit import grading_coverage
from app.services.market_baseline import (
    compute_market_consensus,
    compute_market_consensus_for_sync,
    market_baseline_status,
    rebuild_market_baselines,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v097.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("ODDS_EXCLUDED_BOOKMAKERS", "BetRivers")
    init_db()
    return db_path


def _game(source: str, source_id: str, *, status: str = "scheduled", start: str = "2026-07-20T20:00:00Z") -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                VALUES (?,?, 'WNBA',?,'2026-07-20','Home','Away',?)
                """,
                (source, source_id, start, status),
            ).lastrowid
        )


def _sync(started_at: str = "2026-07-20T17:50:00Z") -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO source_sync_runs(source,sync_type,status,started_at,finished_at,market_mode,metadata_json)
                VALUES ('the_odds_api','game','success',?,?, 'core','{}')
                """,
                (started_at, started_at),
            ).lastrowid
        )


def _prop(
    *,
    game_id: int,
    player_id: int,
    sync_run_id: int | None,
    bookmaker: str,
    line: float,
    over: int = -110,
    under: int = -110,
    ingested_at: str = "2026-07-20T19:00:00Z",
) -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source,bookmaker,game_id,player_id,prop_type,line_value,over_price,under_price,
                  market_key,sync_run_id,ingested_at,source_updated_at
                ) VALUES ('the_odds_api',?,?,?,'player_points',?,?,?,'player_points',?,?,?)
                """,
                (bookmaker, game_id, player_id, line, over, under, sync_run_id, ingested_at, ingested_at),
            ).lastrowid
        )


def _projection(prop_snapshot_id: int, *, context: dict | None = None) -> tuple[int, int]:
    with connect() as conn:
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,
                  probability_more,probability_less,confidence,inputs_hash,as_of_time,context_snapshot_json
                ) VALUES (?,'player_history_v3',12,0.62,0.38,0.62,0.38,70,?,?,?)
                """,
                (prop_snapshot_id, f"hash-{prop_snapshot_id}", "2026-07-20T19:00:00Z", json_dumps(context or {})),
            ).lastrowid
        )
        recommendation_id = int(
            conn.execute(
                "INSERT INTO recommendations(projection_id,label,side,quick_reason) VALUES (?,'PLAY','MORE','test')",
                (projection_id,),
            ).lastrowid
        )
        decision_time = conn.execute(
            "SELECT ingested_at FROM player_prop_snapshots WHERE id=?",
            (prop_snapshot_id,),
        ).fetchone()[0]
        conn.execute(
            """
            INSERT INTO prediction_decisions(
              prop_snapshot_id,projection_id,recommendation_id,model_version,decision_time,
              label,side,confidence,probability_more,probability_less,decision_snapshot_json
            ) VALUES (?,?,?,'player_history_v3',?,'PLAY','MORE',70,0.62,0.38,?)
            """,
            (
                prop_snapshot_id,projection_id,recommendation_id,decision_time,
                json_dumps({"decision": {"label": "PLAY", "side": "MORE", "confidence": 70}}),
            ),
        )
    return projection_id, recommendation_id


def test_espn_game_status_normalization_covers_terminal_states() -> None:
    assert normalize_espn_game_status({"type": {"state": "pre", "name": "STATUS_POSTPONED"}}) == "postponed"
    assert normalize_espn_game_status({"type": {"state": "pre", "name": "STATUS_CANCELED"}}) == "cancelled"
    assert normalize_espn_game_status({"type": {"state": "in"}}) == "in_progress"
    assert normalize_espn_game_status({"type": {"state": "post", "completed": True}}) == "final"


def test_nonfinal_scoreboard_event_is_stored_without_box_score(temp_db: Path) -> None:
    event = {
        "id": "scoreboard-in-progress",
        "date": "2026-07-20T20:00:00Z",
        "status": {"type": {"state": "in", "name": "STATUS_IN_PROGRESS"}},
        "competitions": [
            {
                "date": "2026-07-20T20:00:00Z",
                "status": {"type": {"state": "in", "name": "STATUS_IN_PROGRESS"}},
                "competitors": [
                    {"homeAway": "home", "team": {"id": "home", "displayName": "Home", "abbreviation": "HOM"}},
                    {"homeAway": "away", "team": {"id": "away", "displayName": "Away", "abbreviation": "AWY"}},
                ],
            }
        ],
    }
    game_id = _upsert_scoreboard_event(event)
    assert game_id is not None
    with connect() as conn:
        game = conn.execute("SELECT status,home_team,away_team FROM games WHERE id=?", (game_id,)).fetchone()
        assert conn.execute("SELECT COUNT(*) FROM player_game_logs WHERE game_id=?", (game_id,)).fetchone()[0] == 0
    assert dict(game) == {"status": "in_progress", "home_team": "Home", "away_team": "Away"}


def test_grading_separates_postponed_and_roster_confirmed_dnp(temp_db: Path) -> None:
    postponed_odds = _game("the_odds_api", "postponed-odds")
    postponed_espn = _game("espn", "postponed-espn", status="postponed")
    final_odds = _game("the_odds_api", "final-odds")
    final_espn = _game("espn", "final-espn", status="final")
    team_id = ensure_team("espn", "home-team", "Home")
    odds_player = ensure_player("the_odds_api", "odds-player", "Roster Player")
    ensure_player("espn", "espn-player", "Roster Player", team_id=team_id)
    with connect() as conn:
        conn.execute("UPDATE games SET home_team_id=? WHERE id IN (?,?)", (team_id, postponed_espn, final_espn))
        conn.execute(
            "INSERT INTO game_source_links(odds_game_id,espn_game_id,match_method,confidence) VALUES (?,?,'test',1.0)",
            (postponed_odds, postponed_espn),
        )
        conn.execute(
            "INSERT INTO game_source_links(odds_game_id,espn_game_id,match_method,confidence) VALUES (?,?,'test',1.0)",
            (final_odds, final_espn),
        )
    postponed_prop = _prop(game_id=postponed_odds, player_id=odds_player, sync_run_id=None, bookmaker="FanDuel", line=10.5)
    final_prop = _prop(game_id=final_odds, player_id=odds_player, sync_run_id=None, bookmaker="FanDuel", line=10.5)
    _projection(postponed_prop)
    _projection(final_prop)

    result = grade_final_games()
    reasons = {row["reason"] for row in result["skipped_reasons"]}
    assert reasons == {"game_postponed_void", "player_dnp_void"}
    coverage = grading_coverage()
    assert coverage["summary"]["voided"] == 2
    assert coverage["summary"]["eligible_for_grading"] == 0
    assert coverage["summary"]["ungraded"] == 0


def test_t60_plan_distinguishes_too_early_and_postponed(temp_db: Path) -> None:
    sync_run_id = _sync("2026-07-20T10:00:00Z")
    player_id = ensure_player("the_odds_api", "plan-player", "Plan Player")
    early_game = _game("the_odds_api", "early-game", start="2026-07-21T20:00:00Z")
    postponed_game = _game("the_odds_api", "plan-postponed", status="postponed", start="2026-07-20T20:00:00Z")
    _prop(game_id=early_game, player_id=player_id, sync_run_id=sync_run_id, bookmaker="FanDuel", line=10.5)
    _prop(game_id=postponed_game, player_id=player_id, sync_run_id=sync_run_id, bookmaker="FanDuel", line=10.5)

    plan = t60_capture_plan(now="2026-07-20T12:00:00Z")
    statuses = {row["game_id"]: row["status"] for row in plan["games"]}
    assert statuses[early_game] == "too_early"
    assert statuses[postponed_game] == "postponed"
    assert plan["summary"]["too_early"] == 1
    assert plan["summary"]["postponed"] == 1


def test_t60_plan_consolidates_latest_per_game_refresh_batch(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,started_at,finished_at,market_mode)
            VALUES ('the_odds_api','today','success','2026-07-20T10:00:00Z','2026-07-20T10:00:01Z','core')
            """
        )
    player_id = ensure_player("the_odds_api", "batch-player", "Batch Player")
    game_one = _game("the_odds_api", "batch-game-one")
    game_two = _game("the_odds_api", "batch-game-two", start="2026-07-20T21:00:00Z")
    sync_one = _sync("2026-07-20T18:00:00Z")
    _prop(game_id=game_one, player_id=player_id, sync_run_id=sync_one, bookmaker="FanDuel", line=10.5)
    sync_two = _sync("2026-07-20T18:05:00Z")
    _prop(game_id=game_two, player_id=player_id, sync_run_id=sync_two, bookmaker="FanDuel", line=10.5)

    plan = t60_capture_plan(now="2026-07-20T18:10:00Z")
    assert {row["game_id"] for row in plan["games"]} == {game_one, game_two}
    assert plan["latest_board_sync_run_ids"] == [sync_one, sync_two]


def test_t60_sample_persists_frozen_capture_provenance(temp_db: Path) -> None:
    sync_run_id = _sync()
    player_id = ensure_player("the_odds_api", "capture-player", "Capture Player")
    game_id = _game("the_odds_api", "capture-game")
    prop_id = _prop(game_id=game_id, player_id=player_id, sync_run_id=sync_run_id, bookmaker="FanDuel", line=10.5)
    _prop(game_id=game_id, player_id=player_id, sync_run_id=sync_run_id, bookmaker="DraftKings", line=10.5)
    projection_id, recommendation_id = _projection(
        prop_id,
        context={
            "availability": {
                "player_status": "available",
                "source": "availability_default_policy",
                "freshness_status": "policy_default",
                "policy_default": True,
            },
            "game_context": {"spread": -3.5, "total": 164.5},
        },
    )

    sample = record_evaluation_candidate(
        prop_snapshot_id=prop_id,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
    )
    assert sample is not None
    assert sample["minutes_to_tip"] == pytest.approx(60.0)
    assert sample["source_sync_run_id"] == sync_run_id
    assert sample["bookmaker_count"] == 2
    assert sample["offer_count"] == 2
    assert sample["availability_policy_default"] == 1
    assert sample["context_review_status"] == "missing"

    with connect() as conn:
        context_run_id = int(
            conn.execute(
                """
                INSERT INTO context_refresh_runs(
                  status,started_at,finished_at,game_ids_json,include_ai,dry_run,metadata_json
                    ) VALUES ('success','2026-07-20T18:50:00Z','2026-07-20T18:55:00Z',?,0,0,?)
                """,
                (json_dumps([game_id]), json_dumps({"hermes": {"status": "success"}})),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO context_player_updates(
              context_run_id,game_id,player_id,player_name,status,freshness_status,source,policy_default
            ) VALUES (?,?,?,'Capture Player','available','fresh','manual_review',0)
            """,
            (context_run_id, game_id, player_id),
        )
    refreshed = refresh_evaluation_context_provenance([game_id])
    assert refreshed["updated"] == 1
    with connect() as conn:
        updated = conn.execute("SELECT * FROM model_evaluation_samples WHERE id=?", (sample["id"],)).fetchone()
    assert updated["context_run_id"] == context_run_id
    assert updated["context_review_status"] == "clean"
    assert updated["availability_source"] == "manual_review"
    assert updated["availability_policy_default"] == 0
    assert updated["hermes_reviewed"] == 1

    compute_market_consensus_for_sync(sync_run_id, game_id=game_id)
    with connect() as conn:
        conn.execute("UPDATE model_evaluation_samples SET source_sync_run_id=NULL WHERE id=?", (sample["id"],))
    baseline = market_baseline_status()["summary"]
    assert baseline["prospective_covered_count"] == 1
    assert baseline["prospective_coverage_rate"] == pytest.approx(1.0)


def test_market_consensus_excludes_betrivers_and_keeps_lines_separate(temp_db: Path) -> None:
    sync_run_id = _sync()
    player_id = ensure_player("the_odds_api", "consensus-player", "Consensus Player")
    game_id = _game("the_odds_api", "consensus-game")
    target = _prop(game_id=game_id, player_id=player_id, sync_run_id=sync_run_id, bookmaker="FanDuel", line=10.5)
    _prop(game_id=game_id, player_id=player_id, sync_run_id=sync_run_id, bookmaker="DraftKings", line=10.5, over=-105, under=-115)
    _prop(game_id=game_id, player_id=player_id, sync_run_id=sync_run_id, bookmaker="BetMGM", line=11.5, over=100, under=-120)
    _prop(game_id=game_id, player_id=player_id, sync_run_id=sync_run_id, bookmaker="BetRivers", line=15.5, over=100, under=-120)
    _projection(target)

    result = compute_market_consensus(target, store=True)
    assert result is not None and result["available"] is True
    assert result["bookmaker_count"] == 3
    assert result["same_line_book_count"] == 2
    assert result["median_line"] == pytest.approx(10.5)
    assert result["max_line"] == pytest.approx(11.5)
    assert result["best_less"]["bookmaker"] == "BetMGM"
    assert result["excluded_offer_count"] == 1
    assert result["consensus_probability_more"] is not None
    assert "BetRivers" in result["excluded_bookmakers"]

    batch = compute_market_consensus_for_sync(sync_run_id, game_id=game_id)
    assert batch["candidates"] == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM market_consensus_snapshots").fetchone()[0] == 1

    with connect() as conn:
        before = int(conn.execute("SELECT COUNT(*) FROM market_consensus_snapshots").fetchone()[0])
    dry_run = rebuild_market_baselines(dry_run=True)
    with connect() as conn:
        after = int(conn.execute("SELECT COUNT(*) FROM market_consensus_snapshots").fetchone()[0])
    assert dry_run["provider_calls"] == 0
    assert dry_run["written"] == 0
    assert before == after


def test_market_baseline_endpoints_are_backward_safe(temp_db: Path) -> None:
    with TestClient(app) as client:
        status = client.get("/api/model-quality/market-baseline")
        reliability = client.get("/api/model-quality/prospective-reliability")
        rebuild = client.post("/api/model-quality/market-baseline/rebuild", json={"dry_run": True})
    assert status.status_code == 200
    assert reliability.status_code == 200
    assert rebuild.status_code == 200
    assert rebuild.json()["provider_calls"] == 0
    assert market_baseline_status()["summary"]["snapshot_count"] == 0
