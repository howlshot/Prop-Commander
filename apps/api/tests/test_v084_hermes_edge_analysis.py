from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player, ensure_team
from app.services.hermes_edge_analysis import run_edge_analysis
from app.services.queries import prop_evidence


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v084.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _prop_fixture() -> int:
    team_id = ensure_team("the_odds_api", "ny", "New York Liberty")
    player_id = ensure_player("the_odds_api", "player-1", "Test Player", team_id)
    with connect() as conn:
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', 'edge-game', 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
                """
            ).lastrowid
        )
        sync_id = int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 16.5, -110, -110, 'player_points', ?)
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
                VALUES (?, 'player_history_v1', 18, 18, 0.60, 0.40, 0.60, 0.40, 18, 72, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )
    return prop_id


def _stale_context_fixture() -> int:
    washington_id = ensure_team("the_odds_api", "wsh", "Washington Mystics")
    atlanta_id = ensure_team("espn", "atl", "Atlanta Dream")
    portland_id = ensure_team("espn", "por", "Portland Fire")
    player_id = ensure_player("the_odds_api", "shakira-austin-test", "Shakira Austin", washington_id)
    with connect() as conn:
        old_game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, game_date, home_team, away_team, status)
                VALUES ('espn', 'latest-old-portland', 'WNBA', '2026-06-28', 'Washington Mystics', 'Portland Fire', 'final')
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date,
              team_id, opponent_team_id, minutes, points, rebounds, assists
            )
            VALUES (?, ?, 'espn', 'latest-old-portland', 'shakira-austin-test', '2026-06-28', ?, ?, 28, 10, 8, 2)
            """,
            (player_id, old_game_id, washington_id, portland_id),
        )
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date,
              team_id, opponent_team_id, minutes, points, rebounds, assists
            )
            VALUES (?, ?, 'espn', 'allowed-atlanta', 'atl-test', '2026-06-20', ?, ?, 25, 12, 9, 3)
            """,
            (player_id, old_game_id, washington_id, atlanta_id),
        )
        game_id = int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', 'stale-context-game', 'WNBA', '2026-07-02T23:30:00Z', '2026-07-02', 'Washington Mystics', 'Atlanta Dream', 'scheduled')
                """
            ).lastrowid
        )
        sync_id = int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_rebounds', 7.5, -110, -110, 'player_rebounds', ?)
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
                  fair_line, confidence, inputs_hash, evidence_json
                )
                VALUES (?, 'player_history_v1', 9, 9, 0.60, 0.40, 0.60, 0.40, 9, 72, ?, ?)
                """,
                (
                    prop_id,
                    f"hash-stale-{prop_id}",
                    '{"opponent_context":{"opponent":"Portland Fire","notes":["stale opponent"]}}',
                ),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )
    return prop_id


def _fake_hermes(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-hermes-edge"
    script.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--version\" ]; then echo 'v-test'; exit 0; fi\n"
        "if [ \"$1\" = \"status\" ]; then echo 'Provider: OpenAI Codex'; echo 'Model: gpt-test'; exit 0; fi\n"
        f"cat <<'EOF'\n{body}\nEOF\n"
    )
    script.chmod(0o755)
    return script


def test_edge_analysis_dry_run_writes_no_rows(temp_db: Path) -> None:
    prop_id = _prop_fixture()
    result = asyncio.run(run_edge_analysis(prop_snapshot_id=prop_id, dry_run=True))
    assert result["dry_run"] is True
    assert result["packet"]["prop_snapshot_id"] == prop_id
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hermes_edge_analyses").fetchone()[0] == 0


def test_edge_analysis_disabled_writes_warning_row(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prop_id = _prop_fixture()
    monkeypatch.setenv("HERMES_ENABLED", "false")
    result = asyncio.run(run_edge_analysis(prop_snapshot_id=prop_id))
    assert result["analysis"]["status"] == "disabled"
    assert result["analysis"]["warnings"]
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hermes_edge_analyses").fetchone()[0] == 1


def test_edge_analysis_valid_json_stores_and_surfaces_in_evidence(
    temp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prop_id = _prop_fixture()
    script = _fake_hermes(
        tmp_path,
        """
        {
          "status":"success",
          "verdict":"clean",
          "confidence":"high",
          "recommended_action":"watch",
          "sources_checked":[{"label":"WNBA","url":"https://example.com","checked_at":"2026-06-30T00:00:00Z"}],
          "supporting_context":[{"claim":"Player role is stable.","source_url":"https://example.com","snippet":"Player expected to play normal role.","confidence":"medium"}],
          "risk_context":[],
          "what_would_change":["Late scratch"],
          "warnings":[]
        }
        """,
    )
    monkeypatch.setenv("HERMES_ENABLED", "true")
    monkeypatch.setenv("HERMES_BIN", str(script))
    result = asyncio.run(run_edge_analysis(prop_snapshot_id=prop_id))
    assert result["analysis"]["status"] == "success"
    assert result["analysis"]["verdict"] == "clean"
    evidence = prop_evidence(prop_id) or {}
    assert evidence["hermes_edge_analysis"]["verdict"] == "clean"
    assert evidence["hermes_edge_analysis"]["supporting_context"][0]["claim"] == "Player role is stable."


def test_edge_analysis_reuses_cached_success(temp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prop_id = _prop_fixture()
    script = _fake_hermes(
        tmp_path,
        '{"status":"success","verdict":"no_new_info","confidence":"low","recommended_action":"no_change","sources_checked":[],"supporting_context":[],"risk_context":[],"what_would_change":[],"warnings":[]}',
    )
    monkeypatch.setenv("HERMES_ENABLED", "true")
    monkeypatch.setenv("HERMES_BIN", str(script))
    first = asyncio.run(run_edge_analysis(prop_snapshot_id=prop_id))
    second = asyncio.run(run_edge_analysis(prop_snapshot_id=prop_id))
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["analysis"]["id"] == first["analysis"]["id"]
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM hermes_edge_analyses").fetchone()[0] == 1


def test_edge_analysis_does_not_caution_for_blocked_official_source_only(
    temp_db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prop_id = _prop_fixture()
    script = _fake_hermes(
        tmp_path,
        """
        {
          "status":"success",
          "verdict":"caution",
          "confidence":"medium",
          "recommended_action":"review_manually",
          "sources_checked":[],
          "supporting_context":[],
          "risk_context":[],
          "what_would_change":[],
          "warnings":["Official WNBA game page returned Access Denied, so no official check was verified there."]
        }
        """,
    )
    monkeypatch.setenv("HERMES_ENABLED", "true")
    monkeypatch.setenv("HERMES_BIN", str(script))
    result = asyncio.run(run_edge_analysis(prop_snapshot_id=prop_id))
    assert result["analysis"]["status"] == "success"
    assert result["analysis"]["verdict"] == "no_new_info"
    assert result["analysis"]["recommended_action"] == "no_change"


def test_prop_evidence_prefers_current_context_over_stale_projection_evidence(temp_db: Path) -> None:
    prop_id = _stale_context_fixture()
    evidence = prop_evidence(prop_id) or {}
    assert evidence["game"]["home_team"] == "Washington Mystics"
    assert evidence["game"]["away_team"] == "Atlanta Dream"
    assert evidence["opponent_context"]["opponent"] == "Atlanta Dream"
    assert evidence["opponent_context"]["opponent"] != "Portland Fire"
