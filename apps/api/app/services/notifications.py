from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts


LEVELS = {"info", "success", "warning", "error"}
CATEGORIES = {"scheduler", "quota", "source_validation", "watchlist", "model_quality", "readiness", "injury", "system"}


def _normalize(value: str | None, allowed: set[str], fallback: str) -> str:
    text = str(value or "").strip().lower()
    return text if text in allowed else fallback


def _row(row: dict[str, Any]) -> dict[str, Any]:
    row["read"] = bool(row.get("read_at"))
    row["dismissed"] = bool(row.get("dismissed_at"))
    return row


def create_notification(
    *,
    level: str,
    category: str,
    title: str,
    message: str,
    source: str | None = None,
    related_job_run_id: int | None = None,
    related_entity_type: str | None = None,
    related_entity_id: int | None = None,
    action_label: str | None = None,
    action_href: str | None = None,
    dedupe_key: str | None = None,
    dedupe_minutes: int = 60,
) -> dict[str, Any]:
    level = _normalize(level, LEVELS, "info")
    category = _normalize(category, CATEGORIES, "system")
    dedupe_key = dedupe_key or f"{category}:{level}:{title}:{message}"
    with connect() as conn:
        existing = conn.execute(
            """
            SELECT *
            FROM notifications
            WHERE dedupe_key = ?
              AND dismissed_at IS NULL
              AND datetime(created_at) >= datetime('now', ?)
            ORDER BY datetime(created_at) DESC, id DESC
            LIMIT 1
            """,
            (dedupe_key, f"-{max(1, int(dedupe_minutes or 60))} minutes"),
        ).fetchone()
        if existing:
            row = row_to_dict(existing) or {}
            return _row(row)
        cur = conn.execute(
            """
            INSERT INTO notifications(
              level, category, title, message, source, related_job_run_id,
              related_entity_type, related_entity_id, action_label, action_href, dedupe_key
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                level,
                category,
                title,
                message,
                source,
                related_job_run_id,
                related_entity_type,
                related_entity_id,
                action_label,
                action_href,
                dedupe_key,
            ),
        )
        row = row_to_dict(conn.execute("SELECT * FROM notifications WHERE id = ?", (cur.lastrowid,)).fetchone()) or {}
    return _row(row)


def list_notifications(
    *,
    unread_only: bool = False,
    category: str | None = None,
    level: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    clauses = ["dismissed_at IS NULL"]
    params: list[Any] = []
    if unread_only:
        clauses.append("read_at IS NULL")
    if category:
        clauses.append("category = ?")
        params.append(_normalize(category, CATEGORIES, category))
    if level:
        clauses.append("level = ?")
        params.append(_normalize(level, LEVELS, level))
    params.append(max(1, min(int(limit or 50), 250)))
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT *
                FROM notifications
                WHERE {' AND '.join(clauses)}
                ORDER BY datetime(created_at) DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        )
        unread = int(conn.execute("SELECT COUNT(*) FROM notifications WHERE dismissed_at IS NULL AND read_at IS NULL").fetchone()[0] or 0)
        total_visible = int(conn.execute("SELECT COUNT(*) FROM notifications WHERE dismissed_at IS NULL").fetchone()[0] or 0)
    return {
        "unread_count": unread,
        "visible_count": total_visible,
        "notifications": [_row(row) for row in rows],
    }


def list_active_notifications(*, since: str | None = None, max_age_hours: int = 24, limit: int = 20) -> dict[str, Any]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max(1, int(max_age_hours)))
    if since:
        try:
            parsed = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            cutoff = max(cutoff, parsed.astimezone(timezone.utc))
        except ValueError:
            pass
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM notifications
                WHERE dismissed_at IS NULL
                  AND level IN ('warning', 'error')
                  AND datetime(created_at) >= datetime(?)
                ORDER BY datetime(created_at) DESC, id DESC
                LIMIT ?
                """,
                (cutoff.isoformat(), max(1, min(int(limit), 100))),
            ).fetchall()
        )
    return {"cutoff": cutoff.isoformat(), "count": len(rows), "notifications": [_row(row) for row in rows]}


def mark_notification_read(notification_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        conn.execute(
            "UPDATE notifications SET read_at = COALESCE(read_at, CURRENT_TIMESTAMP), updated_at = CURRENT_TIMESTAMP WHERE id = ? AND dismissed_at IS NULL",
            (notification_id,),
        )
        row = row_to_dict(conn.execute("SELECT * FROM notifications WHERE id = ?", (notification_id,)).fetchone())
    return _row(row) if row else None


def dismiss_notification(notification_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        conn.execute(
            "UPDATE notifications SET dismissed_at = COALESCE(dismissed_at, CURRENT_TIMESTAMP), updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (notification_id,),
        )
        row = row_to_dict(conn.execute("SELECT * FROM notifications WHERE id = ?", (notification_id,)).fetchone())
    return _row(row) if row else None


def mark_all_read() -> dict[str, int]:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE notifications SET read_at = COALESCE(read_at, CURRENT_TIMESTAMP), updated_at = CURRENT_TIMESTAMP WHERE dismissed_at IS NULL AND read_at IS NULL"
        )
    return {"updated": int(cur.rowcount or 0)}


def dismiss_all() -> dict[str, int]:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE notifications SET dismissed_at = COALESCE(dismissed_at, CURRENT_TIMESTAMP), updated_at = CURRENT_TIMESTAMP WHERE dismissed_at IS NULL"
        )
    return {"updated": int(cur.rowcount or 0)}
