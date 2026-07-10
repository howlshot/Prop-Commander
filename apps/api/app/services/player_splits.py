from __future__ import annotations

from statistics import pstdev
from typing import Any

from ..db import connect, rows_to_dicts
from .stat_math import CORE_STATS, FANTASY_SCORING_NOTE, safe_float, stat_value


DERIVED_STATS = ["pra", "pr", "pa", "ra", "stocks", "fantasy_points", "double_double", "triple_double"]
SPLIT_STATS = CORE_STATS + DERIVED_STATS


def _player_id_with_logs(player_id: int) -> int:
    with connect() as conn:
        direct = conn.execute("SELECT 1 FROM player_game_logs WHERE player_id = ? LIMIT 1", (player_id,)).fetchone()
        if direct:
            return player_id
        row = conn.execute(
            """
            SELECT p2.id
            FROM players p1
            JOIN players p2 ON p2.normalized_name = p1.normalized_name AND p2.sport = p1.sport
            JOIN player_game_logs pgl ON pgl.player_id = p2.id
            WHERE p1.id = ?
            GROUP BY p2.id
            ORDER BY COUNT(pgl.id) DESC, p2.id
            LIMIT 1
            """,
            (player_id,),
        ).fetchone()
        return int(row["id"]) if row else player_id


def player_logs(player_id: int, limit: int = 20, as_of: str | None = None) -> list[dict[str, Any]]:
    resolved_player_id = _player_id_with_logs(player_id)
    cutoff_clause = "AND game_date < ?" if as_of else ""
    params: list[Any] = [resolved_player_id]
    if as_of:
        params.append(str(as_of)[:10])
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT *
            FROM player_game_logs
            WHERE player_id = ?
              {cutoff_clause}
            ORDER BY game_date DESC, id DESC
            LIMIT ?
            """,
            params,
        ).fetchall()
    logs = rows_to_dicts(rows)
    for log in logs:
        log["pra"] = stat_value(log, "pra")
        log["pr"] = stat_value(log, "pr")
        log["pa"] = stat_value(log, "pa")
        log["ra"] = stat_value(log, "ra")
        log["stocks"] = stat_value(log, "stocks")
        log["fantasy_points"] = round(stat_value(log, "fantasy_points"), 3)
    return logs


def _average(logs: list[dict[str, Any]], key: str) -> float | None:
    if not logs:
        return None
    return round(sum(stat_value(log, key) for log in logs) / len(logs), 4)


def _minutes_average(logs: list[dict[str, Any]]) -> float | None:
    if not logs:
        return None
    return round(sum(safe_float(log.get("minutes")) for log in logs) / len(logs), 4)


def _per_minute_rate(logs: list[dict[str, Any]], key: str) -> float | None:
    minutes = sum(safe_float(log.get("minutes")) for log in logs)
    if minutes <= 0:
        return None
    return round(sum(stat_value(log, key) for log in logs) / minutes, 6)


def _split(logs: list[dict[str, Any]], key: str) -> dict[str, Any]:
    sample = len(logs)
    return {
        "games": sample,
        "average": _average(logs, key),
        "per_minute": _per_minute_rate(logs, key),
        "minutes_average": _minutes_average(logs),
    }


def player_splits(player_id: int, as_of: str | None = None) -> dict[str, Any]:
    logs = player_logs(player_id, limit=80, as_of=as_of)
    season = logs
    last3 = logs[:3]
    last5 = logs[:5]
    last10 = logs[:10]
    minutes_values = [safe_float(log.get("minutes")) for log in last10]
    volatility = round(pstdev(minutes_values), 4) if len(minutes_values) > 1 else 0.0

    stats: dict[str, Any] = {}
    for key in SPLIT_STATS:
        stats[key] = {
            "season": _split(season, key),
            "last3": _split(last3, key),
            "last5": _split(last5, key),
            "last10": _split(last10, key),
        }

    return {
        "player_id": player_id,
        "as_of": as_of,
        "resolved_player_id": logs[0].get("player_id") if logs else player_id,
        "games": len(logs),
        "minutes": {
            "season_avg": _minutes_average(season),
            "last_game": safe_float(logs[0].get("minutes")) if logs else None,
            "last_3_avg": _minutes_average(last3),
            "last_5_avg": _minutes_average(last5),
            "last_10_avg": _minutes_average(last10),
            "volatility": volatility,
        },
        "stats": stats,
        "fantasy_scoring": FANTASY_SCORING_NOTE,
    }
