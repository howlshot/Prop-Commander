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
    #
    # Asserted as an exact offset from started_at rather than as a shared calendar
    # date. The date-prefix version of this check passed for months and then failed
    # the first time the run was reaped within 90 minutes of UTC midnight, because
    # started_at and started_at + 90 minutes legitimately fall on different days.
    finished = datetime.strptime(row["finished_at"], "%Y-%m-%d %H:%M:%S")
    started = datetime.strptime(stale, "%Y-%m-%d %H:%M:%S")
    assert finished - started == timedelta(minutes=STALE_RUN_MINUTES)
    # And decisively: nowhere near the wall clock, which is what the bug would look like.
    assert abs((datetime.now(timezone.utc).replace(tzinfo=None) - finished).total_seconds()) > 60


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


# ----------------------------------------------------- targeted vs full refresh


def test_a_targeted_run_records_that_it_was_targeted(temp_db: Path) -> None:
    """The board decides supersede-vs-accumulate on this column.

    The estimate is built from the refresh options, and target_event_ids was not
    among the fields copied across - so a per-game capture reached the database
    claiming to be a full-slate refresh, and the board went on discarding the
    previous capture exactly as before.
    """
    from app.services.odds_api import _insert_sync_run

    targeted = _insert_sync_run("today", {"target_event_ids": ["evt-a", "evt-b"], "estimated_total_credits": 8})
    full = _insert_sync_run("today", {"estimated_total_credits": 40})
    with connect() as conn:
        rows = dict(
            conn.execute(
                "SELECT id, targeted_event_count FROM source_sync_runs WHERE id IN (?, ?)", (targeted, full)
            ).fetchall()
        )
    assert rows[targeted] == 2
    assert rows[full] == 0


def test_refresh_options_carry_targets_into_the_estimate(temp_db: Path) -> None:
    from app.services.odds_api import RefreshOptions, _assert_refresh_allowed

    options = RefreshOptions(
        market_mode="core_props_only",
        confirm_spend_quota=True,
        target_event_ids=("evt-a", "evt-b"),
    )
    estimate = _assert_refresh_allowed(options)
    assert estimate.get("target_event_ids") == ["evt-a", "evt-b"]


def test_free_probes_between_captures_do_not_split_the_board(temp_db: Path) -> None:
    """A quota probe must not end the slate the board is assembling.

    The board resets its union at the last full-slate refresh. Free probes write
    successful runs that ingest nothing and fire every few minutes, so counting
    them as a reset meant the boundary was always seconds old and no earlier
    capture could survive it. Three games captured across one evening rendered
    as one, and the other two - already paid for - were invisible.
    """
    from app.services.entity_matching import ensure_player
    from app.services.queries import dashboard

    def _probe() -> None:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO source_sync_runs(source, sync_type, status, started_at, finished_at)
                VALUES ('the_odds_api','quota_check','success', datetime('now'), datetime('now'))
                """
            )

    def _capture(seq: int) -> int:
        player = ensure_player("test", f"v125-board-{seq}", f"Board Player {seq}")
        with connect() as conn:
            game = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, commence_time, home_team, away_team, status)
                    VALUES ('the_odds_api', ?, 'WNBA', ?, ?, ?, 'scheduled')
                    """,
                    (f"board-evt-{seq}", f"2026-09-0{seq}T23:00:00Z", f"Home {seq}", f"Away {seq}"),
                ).lastrowid
            )
            run = int(
                conn.execute(
                    """
                    INSERT INTO source_sync_runs(
                      source, sync_type, status, started_at, finished_at, targeted_event_count
                    )
                    VALUES ('the_odds_api','today','success', datetime('now'), datetime('now'), 1)
                    """
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value, market_key, sync_run_id
                )
                VALUES ('the_odds_api','FanDuel',?,?,'player_points',15.5,'player_points',?)
                """,
                (game, player, run),
            )
        return game

    # A full-slate refresh establishes the boundary, then two targeted captures
    # with free probes interleaved exactly as the live agent produces them.
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source, sync_type, status, started_at, finished_at, targeted_event_count)
            VALUES ('the_odds_api','today','success', datetime('now'), datetime('now'), 0)
            """
        )
    _probe()
    first = _capture(1)
    _probe()
    _probe()
    second = _capture(2)
    _probe()

    board = dashboard()
    assert {int(prop["game_id"]) for prop in board["props"]} == {first, second}


# --------------------------------------------------------- date independence


def _eligible_sample(game_id: int, commence_time: str, player_seq: int) -> None:
    from app.services.entity_matching import ensure_player

    player = ensure_player("test", f"v125-p{player_seq}", f"Player {player_seq}")
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(id, source, source_event_id, sport, commence_time, home_team, away_team, status)
            VALUES (?, 'the_odds_api', ?, 'WNBA', ?, 'Home', 'Away', 'scheduled')
            """,
            (game_id, f"evt-{game_id}", commence_time),
        )
        snapshot = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value, market_key
                )
                VALUES ('the_odds_api', 'FanDuel', ?, ?, 'player_points', 15.5, 'player_points')
                """,
                (game_id, player),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO model_evaluation_samples(
              policy, sample_mode, game_id, player_id, prop_type, model_version, prop_snapshot_id,
              target_time, decision_time, as_of_time, distance_seconds, selection_method,
              created_at, updated_at, eligibility_status, pregame_eligible, t60_qualified,
              availability_policy_default, hermes_reviewed, bookmaker_count, offer_count,
              game_context_snapshot_json, capture_metadata_json, decision_snapshot_json,
              evaluation_source_category, source_trust, learning_eligible, cluster_primary,
              selection_snapshot_json, game_date
            )
            VALUES ('t60','prospective',?,?,'player_points','v3',?,?,?,?,0,'nearest',
                    datetime('now'),datetime('now'),'eligible',1,1,0,0,1,1,'{}','{}','{}',
                    'prospective_t60','primary',1,1,'{}', substr(?,1,10))
            """,
            (game_id, player, snapshot, commence_time, commence_time, commence_time, commence_time),
        )
        # Graded, because only a graded sample counts toward the activation gate.
        conn.execute(
            "INSERT INTO outcomes(prop_snapshot_id, actual_value, result, graded_at) "
            "VALUES (?, 20.0, 'over', datetime('now'))",
            (snapshot,),
        )


def test_one_evening_counts_as_one_game_date(temp_db: Path) -> None:
    """Two tips on the same night are not two independent dates.

    game_date is UTC, which rolls over at 19:00 in Chicago - in the middle of a
    slate. A 18:00 and a 19:30 tip on the same evening therefore landed on
    different UTC dates and the activation gate counted them as two, overstating
    the independence it exists to guarantee.
    """
    from app.services.evaluation_integrity import capture_readiness_status

    _eligible_sample(9001, "2026-08-02T23:00:00Z", 1)  # 18:00 Chicago
    _eligible_sample(9002, "2026-08-03T00:30:00Z", 2)  # 19:30 Chicago, same night
    assert capture_readiness_status()["learning_eligible_game_dates"] == 1


def test_separate_evenings_still_count_separately(temp_db: Path) -> None:
    from app.services.evaluation_integrity import capture_readiness_status

    _eligible_sample(9003, "2026-08-02T23:00:00Z", 1)
    _eligible_sample(9004, "2026-08-03T23:00:00Z", 2)
    assert capture_readiness_status()["learning_eligible_game_dates"] == 2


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
