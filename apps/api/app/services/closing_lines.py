from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts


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


def _snapshot_time(row: dict[str, Any]) -> datetime | None:
    return _parse_time(row.get("source_updated_at") or row.get("ingested_at"))


def _group_rows(filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    filters = filters or {}
    clauses: list[str] = []
    params: list[Any] = []
    if filters.get("game_id"):
        clauses.append("pps.game_id = ?")
        params.append(filters["game_id"])
    if filters.get("sync_run_id"):
        clauses.append("pps.sync_run_id = ?")
        params.append(filters["sync_run_id"])
    if filters.get("date_from"):
        clauses.append("COALESCE(g.game_date, date(g.commence_time)) >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        clauses.append("COALESCE(g.game_date, date(g.commence_time)) <= ?")
        params.append(filters["date_to"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  pps.game_id,
                  pps.player_id,
                  pps.prop_type,
                  pps.bookmaker,
                  g.commence_time AS game_start_time,
                  g.status AS game_status,
                  COUNT(*) AS snapshot_count
                FROM player_prop_snapshots pps
                JOIN games g ON g.id = pps.game_id
                {where}
                GROUP BY pps.game_id, pps.player_id, pps.prop_type, pps.bookmaker
                ORDER BY pps.game_id, pps.player_id, pps.prop_type, pps.bookmaker
                """,
                params,
            ).fetchall()
        )


def _select_closing_snapshot(group: dict[str, Any]) -> tuple[dict[str, Any] | None, str, str | None]:
    with connect() as conn:
        snapshots = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM player_prop_snapshots
                WHERE game_id = ? AND player_id = ? AND prop_type = ? AND bookmaker = ?
                ORDER BY COALESCE(source_updated_at, ingested_at) DESC, id DESC
                """,
                (group["game_id"], group["player_id"], group["prop_type"], group["bookmaker"]),
            ).fetchall()
        )
    start = _parse_time(group.get("game_start_time"))
    if not group.get("bookmaker"):
        return None, "unavailable", "missing_bookmaker"
    if not group.get("game_id") or not group.get("player_id") or not group.get("prop_type"):
        return None, "unavailable", "missing_group_identity"
    if start:
        pregame = [row for row in snapshots if (_snapshot_time(row) or datetime.min.replace(tzinfo=timezone.utc)) <= start]
        if pregame:
            return pregame[0], "latest_before_start", None
    elif snapshots:
        return None, "unavailable", "missing_game_start"
    if str(group.get("game_status") or "").lower() in {"final", "post"} and snapshots:
        return snapshots[0], "latest_before_final_status", None
    if snapshots:
        return None, "unavailable", "no_pregame_snapshot"
    return None, "unavailable", "no_snapshots"


def compute_closing_lines(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    filters = filters or {}
    groups = _group_rows(filters)
    dry_run = bool(filters.get("dry_run"))
    created_or_updated = 0
    unavailable = 0
    examples: list[dict[str, Any]] = []
    by_reason: dict[str, int] = {}
    with connect() as conn:
        for group in groups:
            snapshot, method, reason = _select_closing_snapshot(group)
            group_key = f"{group['game_id']}_{group['player_id']}_{group['prop_type']}_{group['bookmaker']}"
            if snapshot is None:
                unavailable += 1
                by_reason[reason or "unavailable"] = by_reason.get(reason or "unavailable", 0) + 1
            if not dry_run:
                conn.execute(
                    """
                    INSERT INTO closing_line_snapshots(
                      group_key, game_id, player_id, prop_type, bookmaker,
                      closing_prop_snapshot_id, closing_sync_run_id, closing_line_value,
                      closing_over_price, closing_under_price, closing_source_updated_at,
                      game_start_time, selection_method, unavailable_reason, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(game_id, player_id, prop_type, bookmaker) DO UPDATE SET
                      group_key=excluded.group_key,
                      closing_prop_snapshot_id=excluded.closing_prop_snapshot_id,
                      closing_sync_run_id=excluded.closing_sync_run_id,
                      closing_line_value=excluded.closing_line_value,
                      closing_over_price=excluded.closing_over_price,
                      closing_under_price=excluded.closing_under_price,
                      closing_source_updated_at=excluded.closing_source_updated_at,
                      game_start_time=excluded.game_start_time,
                      selection_method=excluded.selection_method,
                      unavailable_reason=excluded.unavailable_reason,
                      updated_at=CURRENT_TIMESTAMP
                    """,
                    (
                        group_key,
                        group["game_id"],
                        group["player_id"],
                        group["prop_type"],
                        group["bookmaker"],
                        (snapshot or {}).get("id"),
                        (snapshot or {}).get("sync_run_id"),
                        (snapshot or {}).get("line_value"),
                        (snapshot or {}).get("over_price"),
                        (snapshot or {}).get("under_price"),
                        (snapshot or {}).get("source_updated_at") or (snapshot or {}).get("ingested_at"),
                        group.get("game_start_time"),
                        method,
                        reason,
                    ),
                )
            created_or_updated += 1
            if len(examples) < 25:
                examples.append({"group_key": group_key, "selection_method": method, "unavailable_reason": reason, "closing_line_value": (snapshot or {}).get("line_value")})
    return {
        "processed": len(groups),
        "created_or_updated": 0 if dry_run else created_or_updated,
        "dry_run": dry_run,
        "unavailable": unavailable,
        "unavailable_reasons": [{"reason": key, "count": value} for key, value in sorted(by_reason.items(), key=lambda item: item[1], reverse=True)],
        "examples": examples,
        "coverage": closing_lines_summary(filters),
    }


def closing_lines_summary(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    filters = filters or {}
    clauses: list[str] = []
    params: list[Any] = []
    if filters.get("game_id"):
        clauses.append("cls.game_id = ?")
        params.append(filters["game_id"])
    if filters.get("sync_run_id"):
        clauses.append("cls.closing_sync_run_id = ?")
        params.append(filters["sync_run_id"])
    if filters.get("date_from"):
        clauses.append("COALESCE(g.game_date, date(g.commence_time)) >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        clauses.append("COALESCE(g.game_date, date(g.commence_time)) <= ?")
        params.append(filters["date_to"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        summary = row_to_dict(
            conn.execute(
                f"""
                SELECT
                  COUNT(*) AS total,
                  SUM(CASE WHEN closing_prop_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS available,
                  SUM(CASE WHEN closing_prop_snapshot_id IS NULL THEN 1 ELSE 0 END) AS unavailable,
                  MAX(cls.updated_at) AS last_computed_at
                FROM closing_line_snapshots cls
                JOIN games g ON g.id = cls.game_id
                {where}
                """,
                params,
            ).fetchone()
        ) or {"total": 0, "available": 0, "unavailable": 0}
        by_method = rows_to_dicts(
            conn.execute(
                f"""
                SELECT selection_method, unavailable_reason, COUNT(*) AS count
                FROM closing_line_snapshots cls
                JOIN games g ON g.id = cls.game_id
                {where}
                GROUP BY selection_method, unavailable_reason
                ORDER BY count DESC
                """,
                params,
            ).fetchall()
        )
        by_market = rows_to_dicts(
            conn.execute(
                f"""
                SELECT cls.prop_type, COUNT(*) AS total,
                       SUM(CASE WHEN cls.closing_prop_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS available
                FROM closing_line_snapshots cls
                JOIN games g ON g.id = cls.game_id
                {where}
                GROUP BY cls.prop_type
                ORDER BY total DESC
                """,
                params,
            ).fetchall()
        )
        by_bookmaker = rows_to_dicts(
            conn.execute(
                f"""
                SELECT cls.bookmaker, COUNT(*) AS total,
                       SUM(CASE WHEN cls.closing_prop_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS available
                FROM closing_line_snapshots cls
                JOIN games g ON g.id = cls.game_id
                {where}
                GROUP BY cls.bookmaker
                ORDER BY total DESC
                """,
                params,
            ).fetchall()
        )
        by_sync_run = rows_to_dicts(
            conn.execute(
                f"""
                SELECT COALESCE(cls.closing_sync_run_id, 0) AS sync_run_id, COUNT(*) AS total,
                       SUM(CASE WHEN cls.closing_prop_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS available
                FROM closing_line_snapshots cls
                JOIN games g ON g.id = cls.game_id
                {where}
                GROUP BY cls.closing_sync_run_id
                ORDER BY total DESC
                """,
                params,
            ).fetchall()
        )
        examples = rows_to_dicts(
            conn.execute(
                f"""
                SELECT cls.*, p.name AS player_name, g.home_team, g.away_team
                FROM closing_line_snapshots cls
                JOIN players p ON p.id = cls.player_id
                JOIN games g ON g.id = cls.game_id
                {where}
                ORDER BY cls.updated_at DESC, cls.id DESC
                LIMIT 50
                """,
                params,
            ).fetchall()
        )
    total = int(summary.get("total") or 0)
    available = int(summary.get("available") or 0)
    return {
        "summary": {
            **summary,
            "coverage_rate": (available / total) if total else 0.0,
        },
        "by_method": by_method,
        "by_market": by_market,
        "by_bookmaker": by_bookmaker,
        "by_sync_run": by_sync_run,
        "examples": examples,
    }


def closing_for(game_id: int, player_id: int, prop_type: str, bookmaker: str | None = None) -> dict[str, Any] | None:
    with connect() as conn:
        if bookmaker:
            row = conn.execute(
                """
                SELECT *
                FROM closing_line_snapshots
                WHERE game_id = ? AND player_id = ? AND prop_type = ? AND bookmaker = ?
                LIMIT 1
                """,
                (game_id, player_id, prop_type, bookmaker),
            ).fetchone()
            if row:
                return row_to_dict(row)
        row = conn.execute(
            """
            SELECT *
            FROM closing_line_snapshots
            WHERE game_id = ? AND player_id = ? AND prop_type = ? AND closing_prop_snapshot_id IS NOT NULL
            ORDER BY closing_line_value ASC, id DESC
            LIMIT 1
            """,
            (game_id, player_id, prop_type),
        ).fetchone()
    return row_to_dict(row)
