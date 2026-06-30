from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .availability_inference import infer_current_board_availability
from .closing_lines import compute_closing_lines
from .espn import refresh_recent
from .game_reconciliation import reconcile_games
from .grading import grade_final_games
from .grading_audit import grading_coverage
from .injuries import injuries_status, refresh_injuries
from .model_quality import model_quality_status
from .model_quality_activation import activate_model_quality
from .odds_api import estimate_refresh, refresh_today
from .ops import refresh_current_board
from .queries import latest_sync
from .source_validation import capture_history, capture_sources, source_validation
from .team_repair import repair_current_board_teams
from .watchlist import list_watchlist_items, refresh_watchlist_items


ODDS_JOBS = {"trusted_major_board_refresh", "trusted_game_context_refresh", "trusted_watchlist_refresh", "secondary_markets_refresh"}
NO_FORCE_JOBS = ODDS_JOBS
RUNNING_TASK: asyncio.Task[None] | None = None
STOP_EVENT: asyncio.Event | None = None


JOB_DEFINITIONS: dict[str, dict[str, Any]] = {
    "trusted_major_board_refresh": {
        "label": "Trusted major board refresh",
        "description": "Refresh The Odds API major WNBA prop board plus spreads/totals.",
        "config": {"market_mode": "major", "include_h2h": False},
    },
    "trusted_game_context_refresh": {
        "label": "Trusted game context refresh",
        "description": "Refresh spreads/totals only for game environment context.",
        "config": {"market_mode": "game_context_only", "include_h2h": False},
    },
    "trusted_watchlist_refresh": {
        "label": "Trusted watchlist refresh",
        "description": "Refresh active watchlist markets and recompute watchlist movement summaries.",
        "config": {"market_mode": "watchlist_only", "include_h2h": False},
    },
    "secondary_markets_refresh": {
        "label": "Secondary markets refresh",
        "description": "Refresh noisy/secondary markets only. Opt-in because it spends Odds API credits.",
        "config": {"market_mode": "secondary_only", "include_h2h": False},
    },
    "bovada_source_capture": {
        "label": "Bovada source capture",
        "description": "Capture experimental Bovada supplemental coverage without mutating trusted board rows.",
        "config": {"cadence_slot": "manual", "run_bovada": True, "store_raw": True},
    },
    "injury_refresh": {
        "label": "Injury refresh",
        "description": "Refresh WNBA injury report and optionally run safe availability inference.",
        "config": {"infer_availability": False},
    },
    "stats_refresh": {
        "label": "ESPN stats refresh",
        "description": "Refresh recent ESPN player logs.",
        "config": {"days": 45},
    },
    "watchlist_summary_refresh": {
        "label": "Watchlist summary refresh",
        "description": "Recompute watchlist item summaries/events from stored data.",
        "config": {},
    },
    "closing_line_compute": {
        "label": "Closing-line compute",
        "description": "Compute idempotent closing-line proxies from stored trusted snapshots.",
        "config": {},
    },
    "grade_final_games": {
        "label": "Grade final games",
        "description": "Grade prop outcomes for final reconciled games.",
        "config": {},
    },
    "model_quality_activation": {
        "label": "Model Quality activation",
        "description": "Refresh model-quality analytics without refreshing the board by default.",
        "config": {"refresh_board": False, "auto_reconcile": True, "compute_closing": True, "grade_finals": True},
    },
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat()


def _loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        import json

        return json.loads(value)
    except Exception:
        return fallback


def _row(row: dict[str, Any]) -> dict[str, Any]:
    row["enabled"] = bool(row.get("enabled"))
    row["config"] = _loads(row.pop("config_json", None), {})
    row["last_warnings"] = _loads(row.pop("last_warnings_json", None), [])
    return row


def _run_row(row: dict[str, Any]) -> dict[str, Any]:
    row["summary"] = _loads(row.pop("summary_json", None), {})
    row["warnings"] = _loads(row.pop("warnings_json", None), [])
    row["dry_run"] = bool(row.get("dry_run"))
    return row


def seed_scheduler_jobs() -> None:
    settings = get_settings()
    with connect() as conn:
        for job_name, definition in JOB_DEFINITIONS.items():
            conn.execute(
                """
                INSERT INTO scheduler_jobs(job_name, label, description, timezone, config_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(job_name) DO UPDATE SET
                  label=excluded.label,
                  description=excluded.description,
                  updated_at=CURRENT_TIMESTAMP
                """,
                (
                    job_name,
                    definition["label"],
                    definition["description"],
                    settings.scheduler_timezone,
                    json_dumps(definition.get("config") or {}),
                ),
            )


def _jobs() -> list[dict[str, Any]]:
    seed_scheduler_jobs()
    with connect() as conn:
        rows = rows_to_dicts(conn.execute("SELECT * FROM scheduler_jobs ORDER BY id").fetchall())
    return [_row(row) for row in rows]


def _job(job_name: str) -> dict[str, Any] | None:
    seed_scheduler_jobs()
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM scheduler_jobs WHERE job_name = ?", (job_name,)).fetchone())
    return _row(row) if row else None


def _recent_runs(job_name: str | None = None, status: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
    params: list[Any] = []
    clauses: list[str] = []
    if job_name:
        clauses.append("job_name = ?")
        params.append(job_name)
    if status:
        clauses.append("status = ?")
        params.append(status)
    params.append(max(1, min(int(limit or 25), 250)))
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT *
                FROM scheduler_job_runs
                {where}
                ORDER BY datetime(started_at) DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        )
    return [_run_row(row) for row in rows]


def list_scheduler_jobs() -> dict[str, Any]:
    return {"jobs": _jobs()}


def list_scheduler_runs(job_name: str | None = None, status: str | None = None, limit: int = 50) -> dict[str, Any]:
    return {"runs": _recent_runs(job_name=job_name, status=status, limit=limit)}


def update_scheduler_job(job_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    if job_name not in JOB_DEFINITIONS:
        raise ValueError(f"Unknown scheduler job: {job_name}")
    existing = _job(job_name)
    if not existing:
        seed_scheduler_jobs()
        existing = _job(job_name)
    config = {**((existing or {}).get("config") or {}), **(payload.get("config") or {})}
    schedule_type = str(payload.get("schedule_type") or (existing or {}).get("schedule_type") or "manual")
    if schedule_type not in {"manual", "interval", "daily_slots"}:
        raise ValueError("schedule_type must be manual, interval, or daily_slots")
    with connect() as conn:
        conn.execute(
            """
            UPDATE scheduler_jobs
            SET enabled = COALESCE(?, enabled),
                schedule_type = ?,
                interval_minutes = ?,
                run_window_start = ?,
                run_window_end = ?,
                config_json = ?,
                next_run_at = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE job_name = ?
            """,
            (
                None if "enabled" not in payload else (1 if payload.get("enabled") else 0),
                schedule_type,
                payload.get("interval_minutes", (existing or {}).get("interval_minutes")),
                payload.get("run_window_start", (existing or {}).get("run_window_start")),
                payload.get("run_window_end", (existing or {}).get("run_window_end")),
                json_dumps(config),
                _next_run_at(
                    {
                        **(existing or {}),
                        "schedule_type": schedule_type,
                        "interval_minutes": payload.get("interval_minutes", (existing or {}).get("interval_minutes")),
                        "run_window_start": payload.get("run_window_start", (existing or {}).get("run_window_start")),
                    }
                ),
                job_name,
            ),
        )
    return _job(job_name) or {}


def _settings_status() -> dict[str, Any]:
    settings = get_settings()
    return {
        "enabled": settings.scheduler_enabled,
        "mode": settings.scheduler_mode,
        "timezone": settings.scheduler_timezone,
        "run_on_startup": settings.scheduler_run_on_startup,
        "min_odds_requests_remaining": settings.scheduler_min_odds_requests_remaining,
        "daily_odds_request_budget": settings.scheduler_daily_odds_request_budget,
        "bovada_captures_enabled": settings.scheduler_enable_bovada_captures,
    }


def storage_usage() -> dict[str, Any]:
    settings = get_settings()
    tables = [
        "player_prop_snapshots",
        "supplemental_prop_offers",
        "raw_api_responses",
        "source_coverage_snapshots",
        "closing_line_snapshots",
        "scheduler_job_runs",
    ]
    counts: dict[str, int] = {}
    with connect() as conn:
        for table in tables:
            counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] or 0)
    return {
        "db_path": str(settings.db_path),
        "db_size_bytes": settings.db_path.stat().st_size if settings.db_path.exists() else 0,
        "counts": counts,
    }


def scheduler_status() -> dict[str, Any]:
    latest_odds = latest_sync("the_odds_api")
    validation = source_validation(days=7)
    return {
        **_settings_status(),
        "jobs": _jobs(),
        "recent_runs": _recent_runs(limit=12),
        "quota": {
            "requests_used": (latest_odds or {}).get("requests_used"),
            "requests_remaining": (latest_odds or {}).get("requests_remaining"),
            "requests_last": (latest_odds or {}).get("requests_last"),
            "latest_sync_run_id": (latest_odds or {}).get("id"),
        },
        "source_validation": {
            "summary": validation.get("summary") or {},
            "latest_slots": _latest_source_slots(),
            "next_suggested_capture": _next_capture_slot(validation),
        },
        "freshness": freshness_indicators(),
        "storage": storage_usage(),
        "warnings": [] if get_settings().scheduler_enabled else ["Scheduler background loop is disabled by default."],
    }


def freshness_indicators() -> dict[str, Any]:
    runs = _recent_runs(limit=250)

    def latest(*names: str) -> dict[str, Any] | None:
        return next((row for row in runs if row.get("job_name") in names), None)

    return {
        "trusted_board": latest("trusted_major_board_refresh"),
        "watchlist": latest("trusted_watchlist_refresh", "watchlist_summary_refresh"),
        "model_quality_activation": latest("model_quality_activation"),
        "closing_lines": latest("closing_line_compute"),
        "grading": latest("grade_final_games"),
        "source_capture": latest("bovada_source_capture"),
    }


def _latest_source_slots() -> dict[str, Any]:
    history = capture_history(days=7, limit=100)
    latest: dict[str, Any] = {}
    for row in history.get("snapshots") or []:
        slot = str(row.get("cadence_slot") or "manual")
        latest.setdefault(slot, row)
    return latest


def _next_capture_slot(validation: dict[str, Any]) -> str:
    latest = _latest_source_slots()
    for slot in ("morning", "midday", "pre_tip", "final_pre_tip"):
        if slot not in latest:
            return slot
    return "manual"


def _next_run_at(job: dict[str, Any]) -> str | None:
    schedule_type = str(job.get("schedule_type") or "manual")
    if schedule_type == "manual":
        return None
    tz = ZoneInfo(str(job.get("timezone") or get_settings().scheduler_timezone))
    now_local = datetime.now(tz)
    if schedule_type == "interval":
        minutes = int(job.get("interval_minutes") or 0)
        if minutes <= 0:
            return None
        last = _parse_time(job.get("last_run_at"))
        base = last or _now()
        return (base + timedelta(minutes=minutes)).isoformat()
    times = [part.strip() for part in str(job.get("run_window_start") or "").split(",") if part.strip()]
    for item in times:
        hour, minute = _parse_hhmm(item)
        candidate = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate > now_local:
            return candidate.astimezone(timezone.utc).isoformat()
    if times:
        hour, minute = _parse_hhmm(times[0])
        return (now_local + timedelta(days=1)).replace(hour=hour, minute=minute, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    return None


def _parse_hhmm(value: str) -> tuple[int, int]:
    try:
        hour, minute = value.split(":", 1)
        return max(0, min(int(hour), 23)), max(0, min(int(minute), 59))
    except Exception:
        return 0, 0


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _due(job: dict[str, Any]) -> bool:
    if not job.get("enabled"):
        return False
    next_run = _parse_time(job.get("next_run_at"))
    if next_run:
        return next_run <= _now()
    schedule_type = str(job.get("schedule_type") or "manual")
    if schedule_type == "interval":
        minutes = int(job.get("interval_minutes") or 0)
        last = _parse_time(job.get("last_run_at"))
        return minutes > 0 and (last is None or _now() - last >= timedelta(minutes=minutes))
    return False


def _acquire_lock(job_name: str, ttl_seconds: int = 900) -> tuple[bool, str]:
    owner = f"{os.getpid()}-{time.time_ns()}"
    expires = _now() + timedelta(seconds=ttl_seconds)
    try:
        with connect() as conn:
            conn.execute("DELETE FROM scheduler_locks WHERE datetime(expires_at) <= datetime('now')")
            conn.execute(
                "INSERT INTO scheduler_locks(lock_name, expires_at, owner) VALUES (?, ?, ?)",
                (job_name, expires.isoformat(), owner),
            )
        return True, owner
    except Exception:
        return False, owner


def _release_lock(job_name: str, owner: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM scheduler_locks WHERE lock_name = ? AND owner = ?", (job_name, owner))


def _insert_run(job_name: str, trigger_type: str, dry_run: bool) -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO scheduler_job_runs(job_name, trigger_type, status, dry_run) VALUES (?, ?, 'running', ?)",
                (job_name, trigger_type, 1 if dry_run else 0),
            ).lastrowid
        )


def _finish_run(run_id: int, job_name: str, status: str, started: float, summary: dict[str, Any], warnings: list[str], error: str | None = None) -> dict[str, Any]:
    latest_odds = latest_sync("the_odds_api")
    duration_ms = int((time.perf_counter() - started) * 1000)
    next_run_at = _next_run_at({**(_job(job_name) or {}), "last_run_at": _iso()})
    with connect() as conn:
        conn.execute(
            """
            UPDATE scheduler_job_runs
            SET status = ?, finished_at = CURRENT_TIMESTAMP, duration_ms = ?,
                summary_json = ?, warnings_json = ?, error_message = ?,
                quota_used = ?, quota_remaining = ?
            WHERE id = ?
            """,
            (
                status,
                duration_ms,
                json_dumps(summary),
                json_dumps(warnings),
                error,
                (latest_odds or {}).get("requests_used"),
                (latest_odds or {}).get("requests_remaining"),
                run_id,
            ),
        )
        conn.execute(
            """
            UPDATE scheduler_jobs
            SET last_run_at = CURRENT_TIMESTAMP,
                last_status = ?,
                last_error = ?,
                last_warnings_json = ?,
                next_run_at = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE job_name = ?
            """,
            (status, error, json_dumps(warnings), next_run_at, job_name),
        )
        row = row_to_dict(conn.execute("SELECT * FROM scheduler_job_runs WHERE id = ?", (run_id,)).fetchone()) or {}
    return _run_row(row)


def _quota_skip(job_name: str, config: dict[str, Any], force: bool) -> tuple[bool, dict[str, Any], list[str]]:
    if job_name not in ODDS_JOBS:
        return False, {}, []
    if config.get("market_mode") == "all":
        return True, {"reason": "Scheduler jobs are not allowed to use all mode."}, ["Scheduler jobs cannot run all mode."]
    estimate = estimate_refresh(config)
    warnings = list(estimate.get("warnings") or [])
    if (
        not force
        and get_settings().scheduler_mode == "conservative"
        and estimate.get("latest_requests_remaining") is None
    ):
        return True, {"planned": estimate, "reason": "unknown_quota"}, warnings or ["Latest Odds API quota is unknown."]
    if estimate.get("no_op"):
        return True, {"planned": estimate, "reason": estimate.get("no_op_reason")}, warnings
    if not force and not estimate.get("quota_safe", False):
        return True, {"planned": estimate, "reason": "quota_guard"}, warnings or ["Scheduled Odds refresh skipped by quota guard."]
    return False, {"planned": estimate}, warnings


async def run_scheduler_job(
    job_name: str,
    *,
    trigger_type: str = "manual",
    force: bool = False,
    dry_run: bool = False,
    config_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if job_name not in JOB_DEFINITIONS:
        raise ValueError(f"Unknown scheduler job: {job_name}")
    job = _job(job_name) or update_scheduler_job(job_name, {})
    config = {**(job.get("config") or {}), **(config_override or {})}
    if job_name in NO_FORCE_JOBS and config.get("market_mode") == "all":
        config["market_mode"] = JOB_DEFINITIONS[job_name]["config"].get("market_mode")
    locked, owner = _acquire_lock(job_name)
    run_id = _insert_run(job_name, trigger_type, dry_run)
    started = time.perf_counter()
    if not locked:
        return _finish_run(run_id, job_name, "skipped", started, {"reason": "already_running"}, ["Job already has an active lock."])
    try:
        manual_force = force and trigger_type in {"manual", "daily_cycle"}
        if dry_run and job_name in ODDS_JOBS:
            quota_skipped = False
            quota_summary = {"planned": estimate_refresh(config)}
            quota_warnings = list((quota_summary["planned"] or {}).get("warnings") or [])
        else:
            quota_skipped, quota_summary, quota_warnings = _quota_skip(job_name, config, force=manual_force)
        if quota_skipped:
            return _finish_run(run_id, job_name, "skipped", started, quota_summary, quota_warnings)
        summary = await _execute_job(job_name, config, force=manual_force, dry_run=dry_run)
        warnings = list(dict.fromkeys([*quota_warnings, *(summary.get("warnings") or [])]))
        status = str(summary.get("status") or ("warning" if warnings else "success"))
        if summary.get("ok") is False and status == "success":
            status = "warning"
        return _finish_run(run_id, job_name, status, started, summary, warnings)
    except Exception as exc:
        return _finish_run(run_id, job_name, "failed", started, {"error": str(exc)}, [], str(exc))
    finally:
        _release_lock(job_name, owner)


async def _execute_job(job_name: str, config: dict[str, Any], *, force: bool, dry_run: bool) -> dict[str, Any]:
    if job_name == "trusted_major_board_refresh":
        payload = {"market_mode": "major", "include_h2h": False, "force": force, "dry_run": dry_run}
        return await refresh_current_board({**payload, **{k: v for k, v in config.items() if k in {"include_h2h"}}})
    if job_name == "trusted_game_context_refresh":
        payload = {"market_mode": "game_context_only", "include_h2h": bool(config.get("include_h2h", False)), "force": force, "dry_run": dry_run}
        result = await refresh_today(payload)
        return {"status": result.get("status", "success"), "odds": result, "warnings": result.get("warnings") or []}
    if job_name == "trusted_watchlist_refresh":
        payload = {"market_mode": "watchlist_only", "include_h2h": False, "force": force, "dry_run": dry_run}
        odds = await refresh_today(payload)
        watchlist = {"status": "dry_run"} if dry_run else refresh_watchlist_items()
        return {"status": odds.get("status", "success"), "odds": odds, "watchlist": watchlist, "warnings": odds.get("warnings") or []}
    if job_name == "secondary_markets_refresh":
        payload = {"market_mode": "secondary_only", "include_h2h": False, "force": force, "dry_run": dry_run}
        result = await refresh_today(payload)
        return {"status": result.get("status", "success"), "odds": result, "warnings": result.get("warnings") or []}
    if job_name == "bovada_source_capture":
        settings = get_settings()
        if not dry_run and not settings.scheduler_enable_bovada_captures and not force:
            return {"status": "skipped", "reason": "SCHEDULER_ENABLE_BOVADA_CAPTURES is false.", "warnings": ["Bovada scheduled captures are disabled."]}
        payload = {
            "cadence_slot": config.get("cadence_slot") or "manual",
            "run_bovada": bool(config.get("run_bovada", True)),
            "dry_run": dry_run,
            "max_events": config.get("max_events"),
            "store_raw": bool(config.get("store_raw", True)) and not dry_run,
            "notes": config.get("notes"),
        }
        if not dry_run and not force and _capture_exists_today(str(payload["cadence_slot"])):
            return {"status": "skipped", "reason": "capture_exists_today", "warnings": ["A live capture already exists for this slot today."]}
        return await capture_sources(payload)
    if job_name == "injury_refresh":
        if dry_run:
            return {"status": "dry_run", "injuries": injuries_status(), "warnings": []}
        result = await refresh_injuries()
        if config.get("infer_availability"):
            result["inference"] = infer_current_board_availability()
        return result
    if job_name == "stats_refresh":
        if dry_run:
            return {"status": "dry_run", "days": int(config.get("days") or 45), "warnings": []}
        return await refresh_recent(days=int(config.get("days") or 45))
    if job_name == "watchlist_summary_refresh":
        if dry_run:
            return {"status": "dry_run", "summary": list_watchlist_items().get("summary") or {}, "warnings": []}
        return refresh_watchlist_items()
    if job_name == "closing_line_compute":
        return compute_closing_lines({"dry_run": dry_run})
    if job_name == "grade_final_games":
        if dry_run:
            return {"status": "dry_run", "coverage": grading_coverage().get("summary") or {}, "warnings": []}
        return grade_final_games()
    if job_name == "model_quality_activation":
        if dry_run:
            return {"status": "dry_run", "model_quality": model_quality_status(), "warnings": []}
        return await activate_model_quality(
            auto_reconcile=bool(config.get("auto_reconcile", True)),
            compute_closing=bool(config.get("compute_closing", True)),
            grade_finals=bool(config.get("grade_finals", True)),
            refresh_board=False,
        )
    raise ValueError(f"Unknown scheduler job: {job_name}")


def _capture_exists_today(cadence_slot: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM source_coverage_snapshots
            WHERE source = 'bovada_experimental'
              AND cadence_slot = ?
              AND dry_run = 0
              AND date(created_at) = date('now')
            LIMIT 1
            """,
            (cadence_slot,),
        ).fetchone()
    return bool(row)


async def run_daily_cycle(
    *,
    dry_run: bool = True,
    include_trusted_odds: bool = False,
    include_bovada_capture: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    warnings: list[str] = []
    repair_steps: dict[str, Any] = {}
    order = ["stats_refresh"]
    if include_trusted_odds:
        order.append("trusted_major_board_refresh")
    order.extend(["injury_refresh", "trusted_watchlist_refresh"])
    if include_bovada_capture:
        order.append("bovada_source_capture")
    order.extend(["closing_line_compute", "grade_final_games", "model_quality_activation"])
    for job_name in order:
        run = await run_scheduler_job(job_name, trigger_type="daily_cycle", dry_run=dry_run, force=force)
        steps.append({"job_name": job_name, "run": run})
        warnings.extend(run.get("warnings") or [])
        if job_name == "trusted_major_board_refresh" and run.get("status") == "failed":
            break
        if job_name == "trusted_major_board_refresh" and not dry_run:
            try:
                repair_steps["reconciliation"] = reconcile_games()
            except Exception as exc:
                repair_steps["reconciliation"] = {"status": "warning", "error": str(exc)}
                warnings.append(f"Reconciliation failed: {exc}")
            try:
                repair_steps["team_repair"] = repair_current_board_teams()
            except Exception as exc:
                repair_steps["team_repair"] = {"status": "warning", "error": str(exc)}
    return {
        "ok": not any((step.get("run") or {}).get("status") == "failed" for step in steps),
        "dry_run": dry_run,
        "include_trusted_odds": include_trusted_odds,
        "include_bovada_capture": include_bovada_capture,
        "steps": steps,
        "repair_steps": repair_steps,
        "warnings": list(dict.fromkeys(warnings)),
        "scheduler": scheduler_status(),
    }


async def _scheduler_loop() -> None:
    settings = get_settings()
    if settings.scheduler_run_on_startup:
        for job in _jobs():
            if job.get("enabled") and _due(job):
                await run_scheduler_job(str(job["job_name"]), trigger_type="startup", dry_run=False)
    while STOP_EVENT is not None and not STOP_EVENT.is_set():
        for job in _jobs():
            if _due(job):
                await run_scheduler_job(str(job["job_name"]), trigger_type="scheduled", dry_run=False)
        try:
            await asyncio.wait_for(STOP_EVENT.wait(), timeout=60 if STOP_EVENT else 60)
        except asyncio.TimeoutError:
            continue


def start_scheduler_loop() -> None:
    global RUNNING_TASK, STOP_EVENT
    seed_scheduler_jobs()
    settings = get_settings()
    if not settings.scheduler_enabled or RUNNING_TASK is not None:
        return
    STOP_EVENT = asyncio.Event()
    RUNNING_TASK = asyncio.create_task(_scheduler_loop())


async def stop_scheduler_loop() -> None:
    global RUNNING_TASK, STOP_EVENT
    if STOP_EVENT is not None:
        STOP_EVENT.set()
    if RUNNING_TASK is not None:
        try:
            await RUNNING_TASK
        except asyncio.CancelledError:
            pass
    RUNNING_TASK = None
    STOP_EVENT = None
