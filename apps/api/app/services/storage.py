from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from ..db import connect


def _cutoff(days: int) -> str:
    safe_days = max(1, min(int(days or 1), 3650))
    return (datetime.now(timezone.utc) - timedelta(days=safe_days)).isoformat()


def _count_older(table: str, column: str, cutoff: str) -> int:
    with connect() as conn:
        row = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {column} IS NOT NULL AND datetime({column}) < datetime(?)",
            (cutoff,),
        ).fetchone()
    return int(row[0] or 0)


def retention_plan(
    *,
    keep_raw_days: int = 14,
    keep_supplemental_days: int = 30,
    keep_scheduler_runs_days: int = 30,
) -> dict[str, Any]:
    settings = get_settings()
    db_size = settings.db_path.stat().st_size if settings.db_path.exists() else 0
    raw_cutoff = _cutoff(keep_raw_days)
    supplemental_cutoff = _cutoff(keep_supplemental_days)
    scheduler_cutoff = _cutoff(keep_scheduler_runs_days)
    candidates = [
        {
            "table": "raw_api_responses",
            "timestamp_column": "ingested_at",
            "cutoff": raw_cutoff,
            "rows_older_than_cutoff": _count_older("raw_api_responses", "ingested_at", raw_cutoff),
        },
        {
            "table": "supplemental_prop_offers",
            "timestamp_column": "created_at",
            "cutoff": supplemental_cutoff,
            "rows_older_than_cutoff": _count_older("supplemental_prop_offers", "created_at", supplemental_cutoff),
        },
        {
            "table": "source_coverage_snapshots",
            "timestamp_column": "created_at",
            "cutoff": supplemental_cutoff,
            "rows_older_than_cutoff": _count_older("source_coverage_snapshots", "created_at", supplemental_cutoff),
        },
        {
            "table": "scheduler_job_runs",
            "timestamp_column": "started_at",
            "cutoff": scheduler_cutoff,
            "rows_older_than_cutoff": _count_older("scheduler_job_runs", "started_at", scheduler_cutoff),
        },
    ]
    total_rows = sum(int(row["rows_older_than_cutoff"]) for row in candidates)
    for row in candidates:
        row["estimated_bytes"] = int((db_size * (int(row["rows_older_than_cutoff"]) / total_rows)) if total_rows else 0)
    return {
        "dry_run": True,
        "db_path": str(settings.db_path),
        "db_size_bytes": db_size,
        "params": {
            "keep_raw_days": keep_raw_days,
            "keep_supplemental_days": keep_supplemental_days,
            "keep_scheduler_runs_days": keep_scheduler_runs_days,
        },
        "candidates": candidates,
        "warnings": ["Report only. v0.6.1 does not delete rows."],
    }
