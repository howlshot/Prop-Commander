from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player, ensure_team
from app.services.hermes_agent import hermes_status, run_hermes_context_review
from app.services.injuries import manual_status
from app.services.pre_game_context import build_context_packet, context_status, pre_game_context_refresh


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v075.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )


def _game() -> int:
    with connect() as conn:
        conn.execute("INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES ('the_odds_api', 'book', 'Book')")
        book_id = int(conn.execute("SELECT id FROM bookmakers WHERE source = 'the_odds_api' AND bookmaker_key = 'book'").fetchone()["id"])
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', 'context-game', 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id, bookmaker_id, market_key, outcome_name, point, price, source_updated_at)
            VALUES
              (?, ?, 'spreads', 'New York Liberty', -3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'spreads', 'Las Vegas Aces', 3.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Over', 166.5, -110, '2026-06-01T00:00:00Z'),
              (?, ?, 'totals', 'Under', 166.5, -110, '2026-06-01T00:00:00Z')
            """,
            (game_id, book_id, game_id, book_id, game_id, book_id, game_id, book_id),
        )
        return game_id


def _logs(player_id: int, source_player_id: str, *, points: int, assists: int = 4, minutes: int = 32) -> None:
    team_id = ensure_team("espn", "lv", "Las Vegas Aces")
    opp_id = ensure_team("espn", "ny", "New York Liberty")
    with connect() as conn:
        for index in range(5):
            game_id = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                    VALUES ('espn', ?, 'WNBA', ?, 'New York Liberty', 'Las Vegas Aces', 'final')
                    """,
                    (f"espn-context-{source_player_id}-{index}", f"2026-05-{25 + index:02d}"),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id, game_id, source, source_game_id, source_player_id, game_date,
                  team_id, opponent_team_id, minutes, points, rebounds, assists
                )
                VALUES (?, ?, 'espn', ?, ?, ?, ?, ?, ?, ?, 6, ?)
                """,
                (
                    player_id,
                    game_id,
                    f"espn-context-{source_player_id}-{index}",
                    source_player_id,
                    f"2026-05-{25 + index:02d}",
                    team_id,
                    opp_id,
                    minutes,
                    points,
                    assists,
                ),
            )


def _fixture() -> tuple[int, int, int]:
    team_id = ensure_team("the_odds_api", "lv", "Las Vegas Aces")
    active_id = ensure_player("the_odds_api", "active-context", "Active Guard", team_id)
    absent_id = ensure_player("the_odds_api", "star-context", "Star Teammate", team_id)
    _logs(active_id, "active-context", points=17, assists=5)
    _logs(absent_id, "star-context", points=25, assists=4, minutes=35)
    game_id = _game()
    sync_id = _sync()
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 16.5, -110, -110, 'player_points', ?)
                """,
                (game_id, active_id, sync_id),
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
                VALUES (?, 'player_history_v1', 18, 18, 0.60, 0.40, 0.60, 0.40, 18, 72, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )
    manual_status({"player_name": "Star Teammate", "team_name": "Las Vegas Aces", "status": "out"})
    return game_id, active_id, absent_id


def test_context_refresh_dry_run_writes_no_rows(temp_db: Path) -> None:
    _fixture()
    result = asyncio.run(pre_game_context_refresh(include_ai=False, dry_run=True))
    assert result["dry_run"] is True
    assert result["players_checked"] == 1
    assert result["affected_props"] >= 1
    assert result["affected_teammates"]
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_refresh_runs").fetchone()[0] == 0


def test_context_packet_records_all_covered_games_when_unfiltered(temp_db: Path) -> None:
    game_id, _, _ = _fixture()
    packet = build_context_packet()
    assert packet["game_ids"] == [game_id]


def test_context_refresh_writes_run_and_prop_impacts(temp_db: Path) -> None:
    _fixture()
    result = asyncio.run(pre_game_context_refresh(include_ai=False, dry_run=False))
    assert result["run_id"]
    assert result["status"] == "success"
    assert result["affected_props"] >= 1
    status = context_status()
    assert status["latestRun"]["id"] == result["run_id"]
    assert status["latestRun"]["affected_props"] >= 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_player_updates").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM context_prop_impacts").fetchone()[0] >= 1


def test_hermes_disabled_returns_clean_status(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_ENABLED", "false")
    status = asyncio.run(hermes_status())
    assert status["enabled"] is False
    assert status["available"] is False
    result = asyncio.run(run_hermes_context_review({"task": "test"}))
    assert result["status"] == "disabled"
    assert result["warnings"]


def test_hermes_missing_binary_returns_unavailable(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_ENABLED", "true")
    monkeypatch.setenv("HERMES_BIN", str(temp_db.parent / "missing-hermes"))
    status = asyncio.run(hermes_status())
    assert status["status"] == "unavailable"
    result = asyncio.run(run_hermes_context_review({"task": "test"}))
    assert result["status"] == "unavailable"


def _fake_hermes(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-hermes"
    script.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--version\" ]; then echo 'v-test'; exit 0; fi\n"
        "if [ \"$1\" = \"status\" ]; then echo 'Provider: OpenAI Codex'; echo 'Model: gpt-test'; exit 0; fi\n"
        f"cat <<'EOF'\n{body}\nEOF\n"
    )
    script.chmod(0o755)
    return script


def test_hermes_valid_json_is_parsed(temp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _fake_hermes(
        tmp_path,
        '{"status":"success","confidence":"high","sources_checked":[{"label":"WNBA","url":"https://example.com","checked_at":"2026-06-30T00:00:00Z"}],"status_updates":[],"role_shift_notes":[],"ready_edge_warnings":[],"warnings":[]}',
    )
    monkeypatch.setenv("HERMES_ENABLED", "true")
    monkeypatch.setenv("HERMES_BIN", str(script))
    result = asyncio.run(run_hermes_context_review({"task": "test"}))
    assert result["status"] == "success"
    assert result["output"]["confidence"] == "high"
    assert result["output"]["sources_checked"][0]["label"] == "WNBA"


def test_hermes_invalid_json_returns_warning(temp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = _fake_hermes(tmp_path, "not json")
    monkeypatch.setenv("HERMES_ENABLED", "true")
    monkeypatch.setenv("HERMES_BIN", str(script))
    result = asyncio.run(run_hermes_context_review({"task": "test"}))
    assert result["status"] == "invalid_json"
    assert result["warnings"]


def test_context_refresh_with_hermes_stores_advisory_impacts_only(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture()

    async def fake_hermes(packet: dict) -> dict:
        return {
            "available": True,
            "status": "success",
            "warnings": [],
            "prompt_version": "test",
            "output": {
                "status": "success",
                "confidence": "high",
                "sources_checked": [{"label": "source", "url": "https://example.com", "checked_at": "2026-06-30T00:00:00Z"}],
                "status_updates": [
                    {
                        "player_name": "Active Guard",
                        "team_name": "Las Vegas Aces",
                        "status": "questionable",
                        "confidence": "high",
                        "source_url": "https://example.com/injury",
                        "snippet": "Active Guard is listed questionable.",
                        "note": "Late status risk.",
                    }
                ],
                "role_shift_notes": [],
                "ready_edge_warnings": [],
                "warnings": [],
            },
        }

    monkeypatch.setattr("app.services.pre_game_context.run_hermes_context_review", fake_hermes)
    result = asyncio.run(pre_game_context_refresh(include_ai=False, include_hermes=True, dry_run=False))
    assert result["hermes"]["status"] == "success"
    assert result["hermes"]["summary"]["status_update_count"] == 1
    assert result["hermes"]["summary"]["sources_checked_count"] == 1
    assert any(impact["impact_type"] == "hermes_status_update" for impact in result["prop_impacts"])
    status = context_status()
    assert status["hermes"]["status_update_count"] == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_prop_impacts WHERE impact_type = 'hermes_status_update'").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM player_status_snapshots").fetchone()[0] == 1


def test_context_refresh_sanitizes_unmatched_hermes_status_updates(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture()

    async def fake_hermes(packet: dict) -> dict:
        return {
            "available": True,
            "status": "success",
            "warnings": [],
            "prompt_version": "test",
            "output": {
                "status": "success",
                "confidence": "medium",
                "sources_checked": [{"label": "source", "url": "https://example.com", "checked_at": "2026-06-30T00:00:00Z"}],
                "status_updates": [
                    {
                        "player_name": "Non Board Player",
                        "team_name": "Las Vegas Aces",
                        "status": "questionable",
                        "confidence": "medium",
                        "source_url": "https://example.com/injury",
                        "snippet": "Non Board Player is listed questionable.",
                        "note": "Should not become a current prop-player status note.",
                    }
                ],
                "role_shift_notes": [],
                "ready_edge_warnings": [],
                "warnings": [],
            },
        }

    monkeypatch.setattr("app.services.pre_game_context.run_hermes_context_review", fake_hermes)
    result = asyncio.run(pre_game_context_refresh(include_ai=False, include_hermes=True, dry_run=False))
    assert result["hermes"]["summary"]["status_update_count"] == 0
    assert any("Ignored 1 Hermes status update" in warning for warning in result["warnings"])
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_prop_impacts WHERE impact_type = 'hermes_status_update'").fetchone()[0] == 0


def test_context_refresh_drops_blocked_official_wnba_warning_noise(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fixture()

    async def fake_hermes(packet: dict) -> dict:
        return {
            "available": True,
            "status": "success",
            "warnings": ["WNBA official injury report returned Access Denied."],
            "prompt_version": "test",
            "output": {
                "status": "success",
                "confidence": "medium",
                "sources_checked": [],
                "status_updates": [],
                "role_shift_notes": [],
                "ready_edge_warnings": [],
                "warnings": ["Official WNBA page blocked with 403; no verified update found."],
            },
        }

    monkeypatch.setattr("app.services.pre_game_context.run_hermes_context_review", fake_hermes)
    result = asyncio.run(pre_game_context_refresh(include_ai=False, include_hermes=True, dry_run=False))
    combined_warnings = " ".join(result["warnings"] + result["hermes"]["summary"]["warnings"])
    assert "Access Denied" not in combined_warnings
    assert "blocked with 403" not in combined_warnings
