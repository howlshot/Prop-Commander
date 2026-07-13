from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.notifications import create_notification, dismiss_all, dismiss_notification, list_active_notifications, list_notifications, mark_all_read, mark_notification_read
from app.services.scheduler import (
    _acquire_lock,
    _release_lock,
    list_scheduler_jobs,
    list_scheduler_runs,
    run_daily_cycle,
    run_scheduler_job,
    scheduler_status,
    update_scheduler_job,
)
from app.services.storage import retention_plan


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v06.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("SCHEDULER_MODE", "conservative")
    monkeypatch.setenv("SCHEDULER_ENABLE_BOVADA_CAPTURES", "false")
    monkeypatch.setenv("SCHEDULER_ENABLE_HERMES_REVIEWS", "false")
    monkeypatch.setenv("ODDS_REFRESH_DEFAULT_MODE", "major")
    monkeypatch.setenv("ODDS_INCLUDE_H2H_DEFAULT", "false")
    init_db()
    return db_path


def test_scheduler_schema_and_defaults(temp_db: Path) -> None:
    status = scheduler_status()
    assert status["enabled"] is False
    assert status["mode"] == "manual_only"
    assert status["background_removed"] is True
    assert any("removed" in warning for warning in status["warnings"])
    jobs = list_scheduler_jobs()["jobs"]
    assert {job["job_name"] for job in jobs} >= {
        "trusted_major_board_refresh",
        "trusted_watchlist_refresh",
        "bovada_source_capture",
        "hermes_context_review",
        "model_quality_activation",
    }
    assert all(job["enabled"] is False for job in jobs)
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM scheduler_jobs").fetchone()[0] >= 11


def test_hermes_scheduler_job_seeded_disabled_by_default(temp_db: Path) -> None:
    jobs = {job["job_name"]: job for job in list_scheduler_jobs()["jobs"]}
    job = jobs["hermes_context_review"]
    assert job["enabled"] is False
    assert job["config"]["include_hermes"] is True


def test_manual_dry_run_logs_without_domain_mutation(temp_db: Path) -> None:
    result = asyncio.run(run_scheduler_job("trusted_major_board_refresh", dry_run=True))
    assert result["status"] in {"dry_run", "warning", "success"}
    assert result["dry_run"] is True
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM player_prop_snapshots").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM scheduler_job_runs WHERE dry_run = 1").fetchone()[0] == 1


def test_quota_unknown_skips_live_scheduled_odds_job(temp_db: Path) -> None:
    result = asyncio.run(run_scheduler_job("trusted_game_context_refresh", trigger_type="scheduled", dry_run=False))
    assert result["status"] == "skipped"
    assert result["summary"]["reason"] == "unknown_quota"


def test_scheduler_lock_prevents_overlap(temp_db: Path) -> None:
    locked, owner = _acquire_lock("trusted_major_board_refresh")
    assert locked is True
    try:
        result = asyncio.run(run_scheduler_job("trusted_major_board_refresh", dry_run=True))
        assert result["status"] == "skipped"
        assert result["summary"]["reason"] == "already_running"
    finally:
        _release_lock("trusted_major_board_refresh", owner)


def test_scheduler_never_honors_all_mode_override(temp_db: Path) -> None:
    result = asyncio.run(
        run_scheduler_job(
            "trusted_major_board_refresh",
            dry_run=True,
            config_override={"market_mode": "all", "include_h2h": True},
        )
    )
    planned = result["summary"]["steps"]["odds"]["planned"]
    assert planned["market_mode"] == "core"


def test_bovada_capture_dry_run_works_when_scheduled_live_capture_disabled(temp_db: Path) -> None:
    result = asyncio.run(run_scheduler_job("bovada_source_capture", dry_run=True))
    assert result["status"] in {"success", "warning", "disabled"}
    assert result["summary"]["dry_run"] is True
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_coverage_snapshots").fetchone()[0] == 0


def test_hermes_scheduler_dry_run_writes_no_context_rows(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.scheduler._hermes_context_game_ids", lambda max_games=6: [1])
    result = asyncio.run(run_scheduler_job("hermes_context_review", dry_run=True))
    assert result["status"] == "dry_run"
    assert result["summary"]["game_ids"] == [1]
    assert result["summary"]["external_calls_attempted"] is False
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM context_refresh_runs").fetchone()[0] == 0


def test_hermes_scheduler_live_skip_requires_enable_or_force(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.scheduler._hermes_context_game_ids", lambda max_games=6: [1])
    result = asyncio.run(run_scheduler_job("hermes_context_review", dry_run=False))
    assert result["status"] == "skipped"
    assert result["summary"]["reason"] == "SCHEDULER_ENABLE_HERMES_REVIEWS is false."


def test_hermes_scheduler_manual_force_calls_context_refresh(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    async def fake_refresh(**kwargs):
        calls.append(kwargs)
        return {
            "status": "success",
            "run_id": 10,
            "games_checked": 1,
            "players_checked": 2,
            "affected_props": 3,
            "hermes": {"status": "success", "summary": {"sources_checked_count": 1}},
            "warnings": [],
        }

    monkeypatch.setattr("app.services.scheduler._hermes_context_game_ids", lambda max_games=6: [123])
    monkeypatch.setattr("app.services.scheduler.pre_game_context_refresh", fake_refresh)
    result = asyncio.run(run_scheduler_job("hermes_context_review", dry_run=False, force=True))
    assert result["status"] == "success"
    assert calls[0]["game_ids"] == [123]
    assert calls[0]["include_hermes"] is True
    assert calls[0]["include_ai"] is False
    assert result["summary"]["db_mutations_performed"] is True


def test_update_job_and_run_history(temp_db: Path) -> None:
    with pytest.raises(ValueError, match="Background scheduling has been removed"):
        update_scheduler_job("watchlist_summary_refresh", {"enabled": True, "schedule_type": "interval", "interval_minutes": 30})
    updated = update_scheduler_job("watchlist_summary_refresh", {"enabled": False, "schedule_type": "manual"})
    assert updated["enabled"] is False
    assert updated["schedule_type"] == "manual"
    assert updated["next_run_at"] is None
    asyncio.run(run_scheduler_job("watchlist_summary_refresh", dry_run=True))
    runs = list_scheduler_runs(job_name="watchlist_summary_refresh")["runs"]
    assert runs
    assert runs[0]["job_name"] == "watchlist_summary_refresh"


def test_daily_cycle_dry_run_shape(temp_db: Path) -> None:
    result = asyncio.run(run_daily_cycle(dry_run=True, include_trusted_odds=True, include_supplemental_sources=True))
    assert result["dry_run"] is True
    assert result["trusted_odds_calls_attempted"] is False
    assert result["supplemental_calls_attempted"] is False
    assert "trusted_major_board_refresh" in result["executed_jobs"]
    assert any(step["job_name"] == "model_quality_activation" for step in result["steps"])


def test_daily_cycle_excludes_trusted_odds_when_not_requested(temp_db: Path) -> None:
    result = asyncio.run(run_daily_cycle(dry_run=True, include_trusted_odds=False, include_supplemental_sources=False))
    assert not any(job in result["executed_jobs"] for job in {"trusted_major_board_refresh", "trusted_watchlist_refresh", "trusted_game_context_refresh", "secondary_markets_refresh"})
    skipped = {row["job_name"]: row["reason"] for row in result["skipped_jobs"]}
    assert skipped["trusted_major_board_refresh"] == "trusted_odds_excluded"
    assert skipped["trusted_watchlist_refresh"] == "trusted_odds_excluded"
    assert result["trusted_odds_calls_attempted"] is False


def test_daily_cycle_no_paid_calls_allows_local_jobs_only(temp_db: Path) -> None:
    result = asyncio.run(
        run_daily_cycle(
            dry_run=False,
            no_paid_calls=True,
            include_trusted_odds=True,
            include_supplemental_sources=True,
            include_local_jobs=True,
        )
    )
    assert result["no_paid_calls"] is True
    assert set(result["executed_jobs"]) == {"watchlist_summary_refresh", "closing_line_compute", "grade_final_games", "model_quality_activation"}
    assert result["external_calls_attempted"] is False
    assert result["trusted_odds_calls_attempted"] is False
    assert result["supplemental_calls_attempted"] is False


def test_scheduler_summary_fields_and_quota_notification(temp_db: Path) -> None:
    result = asyncio.run(run_scheduler_job("trusted_game_context_refresh", trigger_type="scheduled", dry_run=False))
    assert result["status"] == "skipped"
    assert result["summary"]["external_calls_attempted"] is False
    assert result["summary"]["trusted_odds_calls_attempted"] is False
    assert result["summary"]["quota_actual"]["latest_sync_run_id"] is None
    notifications = list_notifications()["notifications"]
    assert any(item["category"] == "quota" and "skipped" in item["title"] for item in notifications)


def test_notifications_crud_and_dedupe(temp_db: Path) -> None:
    first = create_notification(level="warning", category="scheduler", title="Quota", message="Unknown", dedupe_key="quota-test")
    second = create_notification(level="warning", category="scheduler", title="Quota", message="Unknown", dedupe_key="quota-test")
    assert first["id"] == second["id"]
    listed = list_notifications(unread_only=True)
    assert listed["unread_count"] == 1
    assert mark_notification_read(first["id"])["read"] is True
    assert mark_all_read()["updated"] == 0
    assert dismiss_notification(first["id"])["dismissed"] is True
    assert dismiss_all()["updated"] == 0


def test_active_notifications_exclude_history_before_latest_board(temp_db: Path) -> None:
    old = create_notification(level="warning", category="injury", title="Old warning", message="Superseded")
    with connect() as conn:
        conn.execute("UPDATE notifications SET created_at = '2026-01-01T00:00:00+00:00' WHERE id = ?", (old["id"],))
        conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, started_at, finished_at) VALUES ('the_odds_api', 'core', 'success', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
    current = create_notification(level="warning", category="readiness", title="Current warning", message="Review")
    active = list_active_notifications(since="2026-07-01T00:00:00+00:00")
    assert [row["id"] for row in active["notifications"]] == [current["id"]]
    assert scheduler_status()["active_notifications"]["count"] == 1


def test_retention_plan_is_report_only(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO raw_api_responses(source, endpoint, request_url_redacted, response_body, ingested_at)
            VALUES ('test', 'fixture', 'http://example.test', '{}', '2020-01-01T00:00:00Z')
            """
        )
    plan = retention_plan(keep_raw_days=1, keep_supplemental_days=1, keep_scheduler_runs_days=1)
    assert plan["dry_run"] is True
    raw = next(row for row in plan["candidates"] if row["table"] == "raw_api_responses")
    assert raw["rows_older_than_cutoff"] == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_api_responses").fetchone()[0] == 1


def test_lifespan_initializes_db_and_scheduler_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROP_COMMANDER_DB", str(tmp_path / "lifespan.db"))
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        status = client.get("/api/scheduler/status").json()
        assert status["enabled"] is False
        assert len(status["jobs"]) >= 11
        notifications = client.get("/api/notifications").json()
        assert notifications["unread_count"] == 0
        assert client.post("/api/notifications/read-all").json()["updated"] == 0
        retention = client.get("/api/storage/retention-plan").json()
        assert retention["dry_run"] is True
