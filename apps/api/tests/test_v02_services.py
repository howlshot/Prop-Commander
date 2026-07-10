from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.db import connect, init_db, json_dumps
from app.services.entity_matching import ensure_player, ensure_team, find_player_match, normalize_name
from app.services.espn import _normalize_summary
from app.services.projections import project_prop
from app.services.grading import grade_final_games
from app.services.queries import prop_evidence


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_test.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _insert_game(source_event_id: str = "game-1") -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
            VALUES ('test', ?, 'WNBA', '2026-06-01', 'Home', 'Away', 'final')
            """,
            (source_event_id,),
        )
        return int(cur.lastrowid)


def _insert_player_logs(player_id: int, count: int = 10, points: int = 18, minutes: float = 30.0) -> int:
    game_id = 0
    with connect() as conn:
        for index in range(count):
            cur = conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                VALUES ('test', ?, 'WNBA', ?, 'Home', 'Away', 'final')
                """,
                (f"log-game-{player_id}-{index}", f"2026-06-{index + 1:02d}"),
            )
            game_id = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  minutes, points, rebounds, assists, steals, blocks, turnovers,
                  three_pointers_made, field_goals_made, field_goals_attempted,
                  free_throws_made, free_throws_attempted
                )
                VALUES (?, ?, 'test', ?, ?, ?, ?, ?, 6, 4, 1, 1, 2, 2, 7, 14, 2, 3)
                """,
                (
                    player_id,
                    game_id,
                    f"log-game-{player_id}-{index}",
                    str(player_id),
                    f"2026-06-{index + 1:02d}",
                    minutes,
                    points,
                ),
            )
    return game_id


def _insert_projected_prop(player_id: int, game_id: int, prop_type: str = "player_points", line: float = 15.5) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value, over_price, under_price, market_key
            )
            VALUES ('test', 'Test Book', ?, ?, ?, ?, -110, -110, ?)
            """,
            (game_id, player_id, prop_type, line, prop_type),
        )
        prop_id = int(cur.lastrowid)
        snapshot = dict(conn.execute("SELECT * FROM player_prop_snapshots WHERE id = ?", (prop_id,)).fetchone())
        projection = project_prop(snapshot)
        projection_cur = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over,
              prob_under, fair_line, confidence, inputs_hash, projected_minutes, season_rate,
              last5_rate, last10_rate, probability_more, probability_less, drivers_json,
              risks_json, missing_data_json, evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prop_id,
                projection.model_version,
                projection.projected_mean,
                projection.projected_median,
                projection.prob_over,
                projection.prob_under,
                projection.fair_line,
                projection.confidence,
                projection.inputs_hash,
                projection.projected_minutes,
                projection.season_rate,
                projection.last5_rate,
                projection.last10_rate,
                projection.probability_more,
                projection.probability_less,
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
                json_dumps(projection.missing_data),
                json_dumps(projection.evidence),
            ),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason, drivers_json, risks_json) VALUES (?, ?, ?, ?, ?, ?)",
            (
                int(projection_cur.lastrowid),
                projection.label,
                projection.side,
                projection.quick_reason,
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
            ),
        )
    return prop_id


def test_sqlite_initializes_from_scratch_with_v02_schema(temp_db: Path) -> None:
    with connect() as conn:
        player_columns = {row["name"] for row in conn.execute("PRAGMA table_info(players)").fetchall()}
        projection_columns = {row["name"] for row in conn.execute("PRAGMA table_info(prop_projections)").fetchall()}
        assert "schema_migrations" in {
            row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {"normalized_name", "source_id"}.issubset(player_columns)
    assert {"projected_minutes", "evidence_json", "missing_data_json"}.issubset(projection_columns)


def test_v01_database_upgrades_without_dropping_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "old.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE players(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, team_id INTEGER, sport TEXT);
            CREATE TABLE teams(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, sport TEXT);
            CREATE TABLE games(id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, source_event_id TEXT, status TEXT);
            CREATE TABLE entity_id_map(id INTEGER PRIMARY KEY AUTOINCREMENT, entity_type TEXT, internal_id INTEGER, source TEXT, source_id TEXT);
            CREATE TABLE player_game_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, player_id INTEGER, game_id INTEGER);
            CREATE TABLE prop_projections(id INTEGER PRIMARY KEY AUTOINCREMENT, prop_snapshot_id INTEGER, model_version TEXT, projected_mean REAL, prob_over REAL, prob_under REAL, confidence INTEGER, inputs_hash TEXT);
            CREATE TABLE graded_results(id INTEGER PRIMARY KEY AUTOINCREMENT, recommendation_id INTEGER, outcome_id INTEGER, hit INTEGER);
            INSERT INTO players(name, sport) VALUES ('Baseline Player', 'WNBA');
            """
        )
    init_db()
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) AS count FROM players").fetchone()["count"] == 1
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(entity_id_map)").fetchall()}
    assert {"canonical_id", "source_name", "confidence", "updated_at"}.issubset(columns)


def test_espn_fixture_normalizes_teams_players_games_and_logs(temp_db: Path) -> None:
    summary = {
        "header": {
            "competitions": [
                {
                    "date": "2026-06-01T00:00Z",
                    "status": {"type": {"completed": True}},
                    "competitors": [
                        {"homeAway": "home", "score": "84", "team": {"id": "1", "displayName": "Home Aces", "abbreviation": "HOM"}},
                        {"homeAway": "away", "score": "78", "team": {"id": "2", "displayName": "Away Wings", "abbreviation": "AWY"}},
                    ],
                }
            ]
        },
        "boxscore": {
            "players": [
                {
                    "team": {"id": "1", "displayName": "Home Aces", "abbreviation": "HOM"},
                    "statistics": [
                        {
                            "athletes": [
                                {
                                    "athlete": {
                                        "id": "99",
                                        "displayName": "Test Player",
                                        "position": {"name": "Center", "displayName": "Center", "abbreviation": "C"},
                                    },
                                    "starter": True,
                                    "stats": ["31", "20", "8-15", "2-5", "2-2", "7", "5", "2", "1", "1", "1", "6", "2", "+8"],
                                }
                            ]
                        }
                    ],
                }
            ]
        },
    }
    counts = _normalize_summary("401-test", summary)
    assert counts["games_upserted"] == 1
    assert counts["logs_upserted"] == 1
    assert counts["warnings"]
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) AS count FROM teams").fetchone()["count"] == 2
        assert conn.execute("SELECT COUNT(*) AS count FROM players").fetchone()["count"] == 1
        position = conn.execute("SELECT position_name, position_abbreviation FROM players").fetchone()
        log = conn.execute("SELECT points, rebounds, assists, three_pointers_made FROM player_game_logs").fetchone()
    assert dict(position) == {"position_name": "Center", "position_abbreviation": "C"}
    assert dict(log) == {"points": 20, "rebounds": 7, "assists": 5, "three_pointers_made": 2}


def test_entity_matching_resolves_normalized_names_and_reports_unmatched(temp_db: Path) -> None:
    team_id = ensure_team("test", "t1", "Las Vegas Aces", "LVA")
    player_id = ensure_player("test", "p1", "A'ja Wilson", team_id)
    assert normalize_name("A’ja   Wilson!") == "aja wilson"
    match = find_player_match("Aja Wilson", team_id)
    assert match["matched"] is True
    assert match["player_id"] == player_id
    assert find_player_match("No Match")["matched"] is False


def test_active_player_history_projection_includes_minutes_rates_and_missing_data(temp_db: Path) -> None:
    player_id = ensure_player("test", "p2", "History Player")
    _insert_player_logs(player_id, count=10, points=18, minutes=30)
    projection = project_prop(
        {
            "id": 1,
            "player_id": player_id,
            "prop_type": "player_points",
            "line_value": 15.5,
            "over_price": -110,
            "under_price": -110,
            "bookmaker": "Test Book",
        }
    )
    assert projection.model_version == "player_history_v3"
    assert projection.projected_minutes == 30
    assert projection.season_rate == pytest.approx(0.6)
    assert projection.evidence["minutes_projection"]["projected"] == 30
    assert projection.evidence["component_projection"]["kind"] == "single_stat_rate"
    assert projection.missing_data == []


def test_fallback_projection_and_evidence_work_when_logs_are_missing(temp_db: Path) -> None:
    player_id = ensure_player("test", "p3", "Fallback Player")
    game_id = _insert_game("fallback-game")
    prop_id = _insert_projected_prop(player_id, game_id)
    evidence = prop_evidence(prop_id)
    assert evidence is not None
    assert evidence["projection"]["model_version"] == "fallback_market_proxy_v0"
    assert "No player game logs available" in " ".join(evidence["missing_data"])


def test_avoid_label_can_be_produced_from_strong_model_disagreement(temp_db: Path) -> None:
    player_id = ensure_player("test", "p4", "Avoid Player")
    _insert_player_logs(player_id, count=10, points=5, minutes=30)
    projection = project_prop(
        {
            "id": 2,
            "player_id": player_id,
            "prop_type": "player_points",
            "line_value": 20.5,
            "over_price": -130,
            "under_price": 110,
            "bookmaker": "Test Book",
        }
    )
    assert projection.label == "AVOID"
    assert projection.side == "MORE"


def test_grading_creates_hit_miss_or_push_outcomes_from_logs(temp_db: Path) -> None:
    player_id = ensure_player("test", "p5", "Graded Player")
    game_id = _insert_player_logs(player_id, count=1, points=22, minutes=31)
    _insert_projected_prop(player_id, game_id, line=18.5)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO game_source_links(odds_game_id, espn_game_id, match_method, confidence)
            VALUES (?, ?, 'test_same_game', 1.0)
            """,
            (game_id, game_id),
        )
    result = grade_final_games()
    assert result["graded"] == 1
    with connect() as conn:
        outcome = conn.execute("SELECT actual_value, result FROM outcomes").fetchone()
        graded = conn.execute("SELECT hit, projection_error FROM graded_results").fetchone()
    assert outcome["actual_value"] == 22
    assert outcome["result"] in {"hit", "miss", "push", "tracked"}
    assert graded["projection_error"] is not None
