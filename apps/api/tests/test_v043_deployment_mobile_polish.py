from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import SPAStaticFiles
from app.services.availability_inference import availability_inference_decisions
from app.services.entity_matching import ensure_player, ensure_team
from app.services.queries import dashboard_grouped, prop_evidence, projection_audit
from app.services.team_repair import repair_current_board_teams


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v043.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def test_spa_fallback_serves_deep_links_without_swallowing_api(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<div id='root'>Prop Commander</div>", encoding="utf-8")
    (dist / "app.js").write_text("console.log('ok')", encoding="utf-8")
    app = FastAPI()

    @app.get("/api/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    app.mount("/", SPAStaticFiles(directory=dist, html=True), name="web")
    client = TestClient(app)

    for path in ["/dashboard", "/settings", "/watchlist", "/results", "/props/123"]:
        response = client.get(path)
        assert response.status_code == 200
        assert "Prop Commander" in response.text
    assert client.get("/api/health").json() == {"ok": True}
    assert client.get("/missing.js").status_code == 404


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )


def _game(home: str = "New York Liberty", away: str = "Las Vegas Aces") -> int:
    start = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES ('the_odds_api', 'book', 'Book')")
        book_id = int(conn.execute("SELECT id FROM bookmakers WHERE bookmaker_key = 'book'").fetchone()["id"])
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', 'game-v043', 'WNBA', ?, ?, ?, ?, 'scheduled')
                """,
                (start, start[:10], home, away),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id, bookmaker_id, market_key, outcome_name, point, price, source_updated_at)
            VALUES
              (?, ?, 'spreads', ?, -3.5, -110, ?),
              (?, ?, 'spreads', ?, 3.5, -110, ?),
              (?, ?, 'totals', 'Over', 166.5, -110, ?),
              (?, ?, 'totals', 'Under', 166.5, -110, ?)
            """,
            (game_id, book_id, home, start, game_id, book_id, away, start, game_id, book_id, start, game_id, book_id, start),
        )
        return game_id


def _prop(game_id: int, player_id: int, sync_id: int) -> int:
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
                  fair_line, confidence, inputs_hash, missing_data_json
                )
                VALUES (?, 'player_history_v1', 13, 13, 0.59, 0.41, 0.59, 0.41, 13, 70, ?, '[]')
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason, drivers_json, risks_json) VALUES (?, 'PLAY', 'MORE', 'edge', '[\"driver\"]', '[]')",
            (projection_id,),
        )
        return prop_id


def _logged_stats_player(name: str, team: str = "New York Liberty") -> int:
    team_id = ensure_team("espn", f"espn-{team}", team)
    opp_id = ensure_team("espn", "espn-lv", "Las Vegas Aces")
    player_id = ensure_player("espn", f"espn-{name}", name, team_id)
    with connect() as conn:
        espn_game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                VALUES ('espn', ?, 'WNBA', '2026-06-01', ?, 'Las Vegas Aces', 'final')
                """,
                (f"espn-game-{name}", team),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date,
              team_id, opponent_team_id, minutes, points, rebounds, assists
            )
            VALUES (?, ?, 'espn', ?, ?, '2026-06-01', ?, ?, 30, 20, 5, 4)
            """,
            (player_id, espn_game_id, f"espn-game-{name}", f"espn-{name}", team_id, opp_id),
        )
    return player_id


def test_team_repair_assigns_safe_logged_team_and_exposes_provenance(temp_db: Path) -> None:
    sync_id = _sync()
    game_id = _game()
    prop_player = ensure_player("the_odds_api", "odds-teamless", "Repair Player", None)
    _logged_stats_player("Repair Player", "New York Liberty")
    prop_id = _prop(game_id, prop_player, sync_id)

    result = repair_current_board_teams()
    assert result["players_repaired"] == 1
    assert result["markets_repaired"] == 1

    grouped = dashboard_grouped()
    market = grouped["markets"][0]
    assert market["team"] == "New York Liberty"
    assert market["team_assignment"]["assignment_method"] in {
        "single_logged_game_team_candidate",
        "matched_logged_team:normalized_name",
        "matched_logged_team:team_name",
    }
    assert "missing_team" not in (grouped["blockers"]["counts"] or {})

    evidence = prop_evidence(prop_id)
    assert evidence is not None
    assert evidence["team_assignment"]["team_name"] == "New York Liberty"


def test_team_repair_skips_off_game_candidate_and_blockers_report_missing_team(temp_db: Path) -> None:
    sync_id = _sync()
    game_id = _game()
    prop_player = ensure_player("the_odds_api", "odds-offgame", "Offgame Player", None)
    _logged_stats_player("Offgame Player", "Seattle Storm")
    _prop(game_id, prop_player, sync_id)

    result = repair_current_board_teams()
    assert result["players_repaired"] == 0
    assert result["skipped_reasons"]["stats_team_not_current_game"] == 1

    grouped = dashboard_grouped()
    assert grouped["blockers"]["counts"]["missing_team"] == 1
    assert projection_audit()["blockers"]["counts"]["missing_team"] == 1


def test_repaired_team_removes_missing_team_availability_skip(temp_db: Path) -> None:
    sync_id = _sync()
    game_id = _game()
    prop_player = ensure_player("the_odds_api", "odds-infer-teamless", "Inference Repair Player", None)
    _logged_stats_player("Inference Repair Player", "New York Liberty")
    _prop(game_id, prop_player, sync_id)

    before = availability_inference_decisions()["decisions"][0]
    assert before["skip_reason"] in {"missing_report", "missing_team"}
    repair_current_board_teams()
    after = availability_inference_decisions()["decisions"][0]
    assert after["skip_reason"] != "missing_team"
