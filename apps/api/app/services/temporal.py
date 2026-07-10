from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..db import connect, row_to_dict


FEATURE_SET_VERSION = "as_of_features_v1"


def parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso_timestamp(value: datetime | None) -> str | None:
    return value.isoformat().replace("+00:00", "Z") if value else None


def projection_cutoff(detail: dict[str, Any]) -> dict[str, Any]:
    ingested = parse_timestamp(detail.get("ingested_at") or detail.get("source_updated_at"))
    game = None
    if detail.get("game_id"):
        with connect() as conn:
            game = row_to_dict(
                conn.execute(
                    "SELECT commence_time, game_date FROM games WHERE id = ?",
                    (int(detail["game_id"]),),
                ).fetchone()
            )
    start = parse_timestamp((game or {}).get("commence_time"))
    as_of = ingested or start or datetime.now(timezone.utc)
    if start and as_of > start:
        as_of = start
    return {
        "as_of": iso_timestamp(as_of),
        "feature_cutoff": iso_timestamp(as_of),
        "as_of_date": as_of.date().isoformat(),
        "game_start": iso_timestamp(start),
        "feature_set_version": FEATURE_SET_VERSION,
        "source_sync_run_id": detail.get("sync_run_id"),
    }
