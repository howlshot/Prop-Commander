from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from app.db import connect, init_db
from app.services.odds_api import (
    _recent_duplicate,
    _refresh_fingerprint,
    _update_sync_quota,
    estimate_refresh,
    refresh_today,
    resolve_market_plan,
)
from app.services.queries import dashboard
from app.services.scheduler import disable_background_schedules


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "v091.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("ODDS_API_KEY", "fixture-key")
    monkeypatch.setenv("ODDS_REFRESH_DEFAULT_MODE", "core")
    monkeypatch.setenv("ODDS_MIN_REQUESTS_REMAINING", "0")
    init_db()
    return db_path


def test_live_refresh_requires_explicit_quota_confirmation_before_provider_call(temp_db: Path) -> None:
    with pytest.raises(RuntimeError, match="confirm_spend_quota=true"):
        asyncio.run(refresh_today({"market_mode": "core"}))
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_sync_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM raw_api_responses").fetchone()[0] == 0


def test_watchlist_estimate_targets_only_active_watched_games(temp_db: Path) -> None:
    with connect() as conn:
        game_id = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, home_team, away_team)
            VALUES ('the_odds_api', 'event-watch-1', 'WNBA', 'Home', 'Away')
            """
        ).lastrowid
        player_id = conn.execute("INSERT INTO players(name, sport, normalized_name) VALUES ('Player One', 'WNBA', 'player one')").lastrowid
        prop_id = conn.execute(
            """
            INSERT INTO player_prop_snapshots(source, bookmaker, game_id, player_id, prop_type, line_value, market_key)
            VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 10.5, 'player_points')
            """,
            (game_id, player_id),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO watchlist_items(prop_snapshot_id, game_id, player_id, prop_type, status)
            VALUES (?, ?, ?, 'player_points', 'active')
            """,
            (prop_id, game_id, player_id),
        )
    estimate = estimate_refresh({"market_mode": "watchlist_only"})
    assert estimate["event_count"] == 1
    assert estimate["target_event_ids"] == ["event-watch-1"]
    assert estimate["estimated_total_credits"] == 1


def test_quota_headers_accumulate_actual_cost_and_preserve_before_after(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, requests_used, requests_remaining) VALUES ('the_odds_api', 'today', 'success', 100, 400)"
        )
        run_id = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status) VALUES ('the_odds_api', 'today', 'running')"
        ).lastrowid
    _update_sync_quota(run_id, httpx.Headers({"x-requests-used": "106", "x-requests-remaining": "394", "x-requests-last": "6"}))
    _update_sync_quota(run_id, httpx.Headers({"x-requests-used": "108", "x-requests-remaining": "392", "x-requests-last": "2"}))
    with connect() as conn:
        row = conn.execute("SELECT * FROM source_sync_runs WHERE id = ?", (run_id,)).fetchone()
    assert row["actual_credits"] == 8
    assert row["quota_used_before"] == 100
    assert row["quota_used_after"] == 108
    assert row["quota_remaining_before"] == 400
    assert row["quota_remaining_after"] == 392
    assert row["untracked_quota_gap"] == 0


def test_duplicate_fingerprint_detects_recent_identical_refresh(temp_db: Path) -> None:
    plan = resolve_market_plan({"market_mode": "core"})
    fingerprint = _refresh_fingerprint(plan, ["event-1", "event-2"])
    with connect() as conn:
        run_id = conn.execute(
            """
            INSERT INTO source_sync_runs(source, sync_type, status, refresh_fingerprint)
            VALUES ('the_odds_api', 'today', 'success', ?)
            """,
            (fingerprint,),
        ).lastrowid
    duplicate = _recent_duplicate(fingerprint)
    assert duplicate is not None
    assert duplicate["id"] == run_id


def test_background_schedule_rows_are_migrated_to_manual_disabled(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO scheduler_jobs(job_name, label, enabled, schedule_type, interval_minutes, next_run_at)
            VALUES ('legacy-test', 'Legacy', 1, 'interval', 30, '2026-07-10T12:00:00+00:00')
            """
        )
    disable_background_schedules()
    with connect() as conn:
        row = conn.execute("SELECT * FROM scheduler_jobs WHERE job_name = 'legacy-test'").fetchone()
    assert row["enabled"] == 0
    assert row["schedule_type"] == "manual"
    assert row["interval_minutes"] is None
    assert row["next_run_at"] is None


def test_legacy_dashboard_returns_more_than_300_latest_offers(temp_db: Path) -> None:
    with connect() as conn:
        sync_id = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status) VALUES ('the_odds_api', 'today', 'success')"
        ).lastrowid
        game_id = conn.execute(
            "INSERT INTO games(source, source_event_id, sport, home_team, away_team) VALUES ('the_odds_api', 'event-1', 'WNBA', 'Home', 'Away')"
        ).lastrowid
        player_id = conn.execute("INSERT INTO players(name, sport, normalized_name) VALUES ('Player', 'WNBA', 'player')").lastrowid
        conn.executemany(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value, market_key, sync_run_id
            ) VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', ?, 'player_points', ?)
            """,
            [(game_id, player_id, 1.0 + index / 10, sync_id) for index in range(305)],
        )
    result = dashboard(include_secondary=False)
    assert len(result["props"]) == 305
