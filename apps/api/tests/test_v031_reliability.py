from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.db import connect, init_db, json_dumps
from app.services.entity_matching import (
    create_identity_override,
    delete_identity_override,
    ensure_player,
    ensure_team,
    matching_candidates,
    matching_status,
    update_identity_override,
)
from app.services.injuries import expire_status_snapshot, injury_report_raw, latest_availability, manual_status, update_status_snapshot
from app.services.odds_api import _normalize_event_odds
from app.services.queries import model_readiness_coverage, projection_audit, settings_status


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v031.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _sync(source: str = "the_odds_api") -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES (?, 'test', 'success', '{}')",
            (source,),
        )
        return int(cur.lastrowid)


def _game(source: str = "the_odds_api", event_id: str = "game-1") -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, game_date, commence_time, home_team, away_team, status)
            VALUES (?, ?, 'WNBA', '2026-06-01', '2026-06-01T00:00:00Z', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
            """,
            (source, event_id),
        )
        return int(cur.lastrowid)


def _prop(player_id: int, sync_run_id: int | None = None) -> int:
    game_id = _game(event_id=f"prop-game-{player_id}-{sync_run_id}")
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value,
              over_price, under_price, market_key, sync_run_id
            )
            VALUES ('the_odds_api', 'Test Book', ?, ?, 'player_points', 10.5, -110, -110, 'player_points', ?)
            """,
            (game_id, player_id, sync_run_id),
        )
        prop_id = int(cur.lastrowid)
        projection = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over, prob_under,
              fair_line, confidence, inputs_hash
            )
            VALUES (?, 'player_history_v1', 12, 12, 0.6, 0.4, 12, 70, ?)
            """,
            (prop_id, f"hash-{prop_id}"),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test')",
            (int(projection.lastrowid),),
        )
        return prop_id


def _player_log(player_id: int, game_id: int | None = None, team_id: int | None = None) -> None:
    game_id = game_id or _game(source="espn", event_id=f"espn-game-{player_id}")
    team_id = team_id or ensure_team("espn", f"team-{player_id}", "New York Liberty")
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date, team_id,
              minutes, points, rebounds, assists
            )
            VALUES (?, ?, 'espn', ?, ?, '2026-06-01', ?, 30, 20, 5, 4)
            """,
            (player_id, game_id, f"espn-game-{game_id}", f"espn-player-{player_id}", team_id),
        )


def test_matching_override_create_update_delete_and_candidates(temp_db: Path) -> None:
    prop_player = ensure_player("the_odds_api", "odds-player", "Match Candidate")
    stats_player = ensure_player("espn", "espn-player", "Match Candidate")
    _player_log(stats_player)
    _prop(prop_player, _sync())

    candidates = matching_candidates("Match Candidate")
    assert candidates[0]["stats_player_id"] == stats_player
    assert candidates[0]["logs_sample_size"] == 1

    override = create_identity_override(prop_player, "Match Candidate", None, "espn-player", stats_player_id=stats_player)
    status = matching_status()
    assert status["summary"]["manual_overrides"] == 1
    assert status["summary"]["low_confidence_matches"] == 0

    updated = update_identity_override(int(override["id"]), notes="verified in UI")
    assert updated is not None
    assert updated["notes"] == "verified in UI"

    deleted = delete_identity_override(int(override["id"]))
    assert deleted is not None
    assert matching_status()["summary"]["manual_overrides"] == 0


def test_settings_status_trims_raw_injury_report_and_raw_endpoint_returns_it(temp_db: Path) -> None:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO injury_reports(source, source_report_id, raw_text, raw_payload_json)
            VALUES ('wnba_official', 'report-1', ?, ?)
            """,
            ("<html>" + "x" * 5000 + "</html>", json_dumps({"parsed_rows": 2, "warnings": ["one"]})),
        )
        report_id = int(cur.lastrowid)
    status = settings_status(True, {"available": False})
    latest = status["injuries"]["latestReport"]
    assert "raw_text" not in latest
    assert "raw_payload_json" not in latest
    assert latest["raw_text_length"] > 5000
    raw = injury_report_raw(report_id)
    assert raw is not None
    assert raw["raw_text"].startswith("<html>")


def test_odds_normalization_assigns_sync_run_id_to_new_snapshots(temp_db: Path) -> None:
    sync_id = _sync()
    with connect() as conn:
        raw_id = int(
            conn.execute(
                """
                INSERT INTO raw_api_responses(sync_run_id, source, endpoint, request_url_redacted, response_body)
                VALUES (?, 'the_odds_api', 'event_odds', 'https://example.test', '{}')
                """,
                (sync_id,),
            ).lastrowid
        )
    inserted = _normalize_event_odds(
        {
            "id": "odds-event-1",
            "commence_time": "2026-06-01T00:00:00Z",
            "home_team": "New York Liberty",
            "away_team": "Las Vegas Aces",
            "bookmakers": [
                {
                    "key": "book",
                    "title": "Book",
                    "markets": [
                        {
                            "key": "player_points",
                            "last_update": "2026-06-01T00:00:00Z",
                            "outcomes": [
                                {"name": "Over", "description": "Sync Player", "point": 12.5, "price": -110},
                                {"name": "Under", "description": "Sync Player", "point": 12.5, "price": -110},
                            ],
                        }
                    ],
                }
            ],
        },
        raw_id,
        sync_id,
    )
    assert inserted == 1
    with connect() as conn:
        rows = conn.execute("SELECT sync_run_id FROM player_prop_snapshots").fetchall()
    assert [row["sync_run_id"] for row in rows] == [sync_id]


def test_coverage_metrics_use_latest_board(temp_db: Path) -> None:
    latest_sync = _sync()
    player = ensure_player("the_odds_api", "odds-player", "Coverage Player")
    _prop(player, latest_sync)
    coverage = model_readiness_coverage()
    assert coverage["sync"]["latest_props"] == 1
    assert coverage["sync"]["props_with_sync_run_id"] == 1
    assert coverage["identity"]["total_markets"] == 1
    audit = projection_audit()
    assert audit["coverage"]["sync"]["latest_sync_run_id"] == latest_sync


def test_manual_injury_update_expire_and_freshness(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "strict_unknown_blocks")
    row = manual_status({"player_name": "Status Player", "team": "New York Liberty", "status": "Questionable"})
    status_id = int(row["id"])
    availability = latest_availability(int(row["player_id"]))
    assert availability["freshness_status"] == "fresh"
    assert availability["expires_at"]

    stale_time = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    updated = update_status_snapshot(status_id, {"status": "Available", "expires_at": stale_time})
    assert updated is not None
    assert latest_availability(int(row["player_id"]))["freshness_status"] == "stale"

    expired = expire_status_snapshot(status_id)
    assert expired is not None
    assert latest_availability(int(row["player_id"]))["expired_at"] is not None
