"""v1.2.5 - surviving a crash without paying twice for it.

Ten unattended captures paid The Odds API in full and wrote nothing. Each opened
a database connection per prop-context lookup and never closed one: sqlite3's
``with`` block commits but does not close, and a Connection cannot be reclaimed by
refcounting because it holds its own statement cache in a reference cycle. Only
the garbage collector could close those files, and under launchd's 256-descriptor
limit the ingest lost that race about 400 connections in. Every manual run and all
350 tests had 1,048,576 descriptors, so nothing ever failed outside the agent.

That is the defect these tests pin, and the four that made it expensive rather
than merely broken: the failure handler needed a connection to record the
failure, so the runs stayed 'running' forever; the "already captured" guard read
an artifact written after the crash point while payment happened before it, so
every tick re-bought the same game; the board only unioned sync_type='game' runs,
so per-game captures discarded each other; and the daily ceiling rolled over on
UTC midnight, which is seven in the evening where the owner lives.

The descriptor test deliberately lowers RLIMIT_NOFILE. Without that, CI inherits
a limit four thousand times larger than production and this whole class of bug
stays invisible.
"""

from __future__ import annotations

import json
import os
import resource
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services import credit_budget
from app.services.credit_budget import (
    AUTO_MAX_CONSECUTIVE_FAILURES,
    _local_day_bounds_utc,
    breaker_begin_attempt,
    breaker_record_success,
    breaker_reset,
    breaker_state,
)
from app.services.odds_api import STALE_RUN_MINUTES, reap_stale_sync_runs
from app.services.queries import latest_sync


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "capture-resilience-v125.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    init_db()
    return path


def _open_fds() -> int:
    return len(os.listdir("/dev/fd"))


# ---------------------------------------------------------------- descriptors


def test_connections_close_on_block_exit(temp_db: Path) -> None:
    """The actual defect: descriptors must not accumulate across connect() calls.

    Deliberately runs with the garbage collector disabled. With it on, a leak is
    merely intermittent and a test can pass by luck; with it off, any connection
    that refcounting cannot reclaim shows up immediately - which is exactly the
    condition that killed the agent.
    """
    import gc

    gc.collect()
    gc.disable()
    try:
        baseline = _open_fds()
        for _ in range(200):
            with connect() as conn:
                conn.execute("SELECT 1").fetchone()
        leaked = _open_fds() - baseline
    finally:
        gc.enable()
    assert leaked <= 1, f"{leaked} descriptors leaked across 200 connect() calls"


def test_writes_survive_the_closing_connection(temp_db: Path) -> None:
    """Closing must happen after the commit, never instead of it.

    The obvious repair - a contextmanager that closes in a finally block - passes
    a descriptor test and silently discards every write, because sqlite3's
    __exit__ is what commits. There are hundreds of `with connect()` blocks here
    and almost no explicit commits, so this is the more dangerous failure.
    """
    with connect() as conn:
        conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status) VALUES ('the_odds_api','today','success')"
        )
    with connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM source_sync_runs").fetchone()[0]
    assert count == 1, "the write was rolled back - close() ran before the commit"


def test_rollback_still_works(temp_db: Path) -> None:
    with pytest.raises(ValueError):
        with connect() as conn:
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status) VALUES ('the_odds_api','today','success')"
            )
            raise ValueError("boom")
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_sync_runs").fetchone()[0] == 0


def test_many_connections_under_a_production_descriptor_limit(temp_db: Path) -> None:
    """Run with launchd's descriptor limit rather than the test runner's.

    CI and the developer shell both allow over a million open files. Production
    allows 256. Pinning the low limit here is the only reason this test can fail
    for the reason it exists.
    """
    import gc

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    gc.collect()
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
    # The collector is off for the same reason as above. Left on, it reclaims
    # leaked connections often enough that even the unfixed code survives this
    # loop, and the test would pass against the very bug it exists to catch.
    gc.disable()
    try:
        for _ in range(2000):
            with connect() as conn:
                conn.execute("SELECT 1").fetchone()
    finally:
        gc.enable()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


# ------------------------------------------------------------------- the reaper


def _insert_run(started_at: str, status: str = "running", credits: int = 4) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO source_sync_runs(source, sync_type, status, started_at, actual_credits)
            VALUES ('the_odds_api', 'today', ?, ?, ?)
            """,
            (status, started_at, credits),
        )
        return int(cur.lastrowid)


def test_reaper_closes_out_runs_that_died_before_recording_it(temp_db: Path) -> None:
    stale = (datetime.now(timezone.utc) - timedelta(minutes=STALE_RUN_MINUTES + 30)).strftime("%Y-%m-%d %H:%M:%S")
    run_id = _insert_run(stale)

    assert reap_stale_sync_runs() == 1

    with connect() as conn:
        row = conn.execute("SELECT status, finished_at, message FROM source_sync_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "failed"
    assert "Abandoned" in row["message"]
    # Derived from started_at, not stamped with "now": credit accounting buckets a
    # run by COALESCE(finished_at, started_at), so a wall-clock stamp would move a
    # hung run's credits onto the day of the cleanup and eat that day's ceiling.
    assert row["finished_at"].startswith(stale[:10])


def test_reaper_leaves_a_live_run_alone(temp_db: Path) -> None:
    fresh = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    run_id = _insert_run(fresh)
    assert reap_stale_sync_runs() == 0
    with connect() as conn:
        assert conn.execute("SELECT status FROM source_sync_runs WHERE id=?", (run_id,)).fetchone()["status"] == "running"


def test_latest_sync_ignores_a_run_that_never_finished(temp_db: Path) -> None:
    good = _insert_run("2026-08-01 10:00:00", status="success")
    _insert_run("2026-08-02 10:00:00", status="running")
    assert latest_sync("the_odds_api")["id"] == good
    # Still reachable when a caller asks for it by name.
    assert latest_sync("the_odds_api", "running") is not None


# ------------------------------------------------------------ credit accounting


def test_daily_window_follows_the_owners_midnight_not_utc(temp_db: Path) -> None:
    start, end = _local_day_bounds_utc(datetime(2026, 8, 2, 23, 30, tzinfo=timezone.utc))
    # 23:30 UTC on the 2nd is 18:30 on the 2nd in Chicago, so the window is still
    # the 2nd locally: 05:00 UTC that day through 05:00 UTC the next.
    assert start == "2026-08-02 05:00:00"
    assert end == "2026-08-03 05:00:00"


def test_spend_counts_when_actual_credits_defaulted_to_zero(temp_db: Path) -> None:
    """actual_credits is NOT NULL DEFAULT 0, so COALESCE could never fall through.

    Seventeen real runs carry actual_credits=0 with requests_last sitting in the
    same row. Those credits were spent; the ceiling counted them as nothing.
    """
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source, sync_type, status, started_at, actual_credits, requests_last)
            VALUES ('the_odds_api','today','success', datetime('now'), 0, 4)
            """
        )
    assert credit_budget._credits_spent_today() == 4


# ------------------------------------------------------------------ the breaker


def test_breaker_trips_when_attempts_keep_dying(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credit_budget, "BREAKER_PATH", tmp_path / "breaker.json")
    breaker_reset()
    # Each attempt records itself before spending and never clears it - a process
    # that dies outright cannot run a handler, so the marker left behind is the
    # only durable evidence the attempt happened.
    for _ in range(AUTO_MAX_CONSECUTIVE_FAILURES + 1):
        breaker_begin_attempt("Away @ Home")
    assert breaker_state()["consecutive_failures"] >= AUTO_MAX_CONSECUTIVE_FAILURES


def test_breaker_clears_after_a_capture_that_finishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(credit_budget, "BREAKER_PATH", tmp_path / "breaker.json")
    breaker_reset()
    breaker_begin_attempt("Away @ Home")
    breaker_begin_attempt("Away @ Home")
    assert breaker_state()["consecutive_failures"] == 1
    breaker_record_success()
    assert breaker_state()["consecutive_failures"] == 0
    assert breaker_state()["in_flight"] is None


def test_breaker_survives_a_corrupt_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "breaker.json"
    path.write_text("{ this is not json")
    monkeypatch.setattr(credit_budget, "BREAKER_PATH", path)
    assert breaker_state()["consecutive_failures"] == 0


def test_unknown_month_to_date_usage_blocks_instead_of_skipping(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing vendor header used to remove the monthly ceiling silently."""
    monkeypatch.setattr(credit_budget, "_credits_spent_today", lambda: 0)
    monkeypatch.setattr(
        credit_budget, "odds_quota_state", lambda: {"remaining": 4000, "used": None}, raising=False
    )
    import app.services.queries as queries

    monkeypatch.setattr(queries, "odds_quota_state", lambda: {"remaining": 4000, "used": None})
    import app.services.evaluation_integrity as integrity

    monkeypatch.setattr(integrity, "capture_readiness_status", lambda: {"learning_eligible_game_dates": 0})
    verdict = credit_budget.auto_capture_allowance(estimated_credits=4)
    assert verdict["allowed"] is False
    assert any("unknown" in reason.lower() for reason in verdict["blocked_by"])
