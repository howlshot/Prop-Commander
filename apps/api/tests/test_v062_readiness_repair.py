from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.entity_matching import ensure_player, ensure_team
from app.services.injuries import manual_status
from app.services.notifications import list_notifications
from app.services.queries import prop_evidence
from app.services.readiness_repair import readiness_repair_plan, run_readiness_repair, watch_ready_edges_from_readiness


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v062.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    init_db()
    return db_path


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )


def _game(home: str = "New York Liberty", away: str = "Las Vegas Aces") -> int:
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES ('the_odds_api', 'book', 'Book')")
        book_id = int(conn.execute("SELECT id FROM bookmakers WHERE source = 'the_odds_api' AND bookmaker_key = 'book'").fetchone()["id"])
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', ?, 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', ?, ?, 'scheduled')
                """,
                (f"{away}-{home}", home, away),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id, bookmaker_id, market_key, outcome_name, point, price, source_updated_at)
            VALUES
              (?, ?, 'spreads', ?, -3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'spreads', ?, 3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Over', 166.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Under', 166.5, -110, '2026-06-01T00:00:00Z')
            """,
            (game_id, book_id, home, game_id, book_id, away, game_id, book_id, game_id, book_id),
        )
        return game_id


def _prop(game_id: int, player_id: int, sync_id: int, label: str = "PLAY") -> int:
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 10.5, -110, -110, 'player_points', ?)
                """,
                (game_id, player_id, sync_id),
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
                VALUES (?, 'player_history_v1', 13, 13, 0.59, 0.41, 0.59, 0.41, 13, 70, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, ?, 'MORE', 'test edge')",
            (projection_id, label),
        )
        return prop_id


def _log(player_id: int, source_player_id: str = "espn-player") -> None:
    team_id = ensure_team("espn", "ny", "New York Liberty")
    opp_id = ensure_team("espn", "lv", "Las Vegas Aces")
    with connect() as conn:
        for index in range(5):
            espn_game_id = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                    VALUES ('espn', ?, 'WNBA', ?, 'New York Liberty', 'Las Vegas Aces', 'final')
                    """,
                    (f"espn-{player_id}-{index}", f"2026-05-{25 + index:02d}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  team_id, opponent_team_id, minutes, points, rebounds, assists
                )
                VALUES (?, ?, 'espn', ?, ?, ?, ?, ?, 31, 20, 5, 4)
                """,
                (player_id, espn_game_id, f"espn-{player_id}-{index}", source_player_id, f"2026-05-{25 + index:02d}", team_id, opp_id),
            )


def _safe_identity_fixture() -> int:
    sync_id = _sync()
    prop_player = ensure_player("the_odds_api", "odds-review", "Review Player")
    stats_team = ensure_team("espn", "ny", "New York Liberty")
    stats_player = ensure_player("espn", "espn-review", "Review Player", stats_team)
    _log(stats_player, "espn-review")
    _prop(_game(), prop_player, sync_id)
    return prop_player


def _ready_fixture() -> None:
    sync_id = _sync()
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "odds-ready", "Ready Player", team_id)
    _log(player_id, "odds-ready")
    _prop(_game(), player_id, sync_id)
    manual_status({"player_name": "Ready Player", "team_name": "New York Liberty", "status": "available"})


def test_repair_plan_endpoint_and_next_action(temp_db: Path) -> None:
    _safe_identity_fixture()
    with TestClient(app) as client:
        result = client.get("/api/readiness/repair-plan")
    assert result.status_code == 200
    body = result.json()
    assert body["board"]["grouped_markets"] == 1
    assert body["matching"]["safe_to_verify"] == 1
    assert body["recommended_next_action"]["action"] == "verify_safe_identities"
    assert any(row["reason"] == "low_confidence_identity" for row in body["blockers"])


def test_repair_run_dry_run_does_not_mutate(temp_db: Path) -> None:
    _safe_identity_fixture()
    result = run_readiness_repair(dry_run=True, actions=["verify_safe_identities"])
    assert result["dry_run"] is True
    assert result["steps"][0]["summary"]["would_verify_players"] == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM identity_overrides").fetchone()[0] == 0


def test_repair_run_live_safe_identity_and_notification(temp_db: Path) -> None:
    _safe_identity_fixture()
    result = run_readiness_repair(dry_run=False, actions=["verify_safe_identities", "recompute_readiness"])
    assert result["steps_by_action"]["verify_safe_identities"]["summary"]["verified_count"] == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM identity_overrides WHERE active = 1").fetchone()[0] == 1
    notifications = list_notifications(category="readiness")["notifications"]
    assert any("repair" in item["title"].lower() or "ready" in item["title"].lower() for item in notifications)


def test_readiness_watch_ready_edges_wrapper_duplicate_safe(temp_db: Path) -> None:
    _ready_fixture()
    plan = readiness_repair_plan()
    assert plan["can_watch_ready_edges"] is True
    first = watch_ready_edges_from_readiness(all_ready=True)
    second = watch_ready_edges_from_readiness(all_ready=True)
    assert first["created_count"] == 1
    assert second["duplicate_count"] == 1


def test_prop_evidence_prefers_current_availability_over_stale_evidence(temp_db: Path) -> None:
    _ready_fixture()
    with connect() as conn:
        row = conn.execute("SELECT pps.id, pp.id AS projection_id FROM player_prop_snapshots pps JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id LIMIT 1").fetchone()
        conn.execute(
            "UPDATE prop_projections SET evidence_json = ? WHERE id = ?",
            (
                '{"availability":{"player_status":"unknown","freshness_status":"missing","warnings":["stale fixture"]}}',
                row["projection_id"],
            ),
        )
    evidence = prop_evidence(int(row["id"]))
    assert evidence is not None
    assert evidence["availability"]["player_status"] == "available"
    assert evidence["readiness"]["actionable"] is True
