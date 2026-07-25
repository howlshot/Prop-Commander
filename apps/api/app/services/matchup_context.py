from __future__ import annotations

import os
from functools import lru_cache
from statistics import mean
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import normalize_name
from .stat_math import prop_type_to_stat_key, stat_value
from .team_repair import team_assignment_provenance


ROLE_LABELS = {
    "primary_ball_handler": "Primary ball handler",
    "secondary_handler": "Secondary handler",
    "wing_scorer": "Wing scorer",
    "frontcourt_rebounder": "Frontcourt rebounder",
    "stretch_big": "Stretch big",
    "low_usage_role_player": "Low-usage role player",
}

STAT_FAMILY_LABELS = {
    "points": "points",
    "rebounds": "rebounds",
    "assists": "assists",
    "three_pointers_made": "threes",
    "turnovers": "turnovers",
    "stocks": "stocks",
    "free_throws_attempted": "free-throw attempts",
    "fantasy_points": "fantasy",
    "pra": "PRA",
    "pr": "PR",
    "pa": "PA",
    "ra": "RA",
}


def _avg(values: list[float]) -> float | None:
    return round(mean(values), 3) if values else None


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _db_cache_key() -> str:
    return os.getenv("PROP_COMMANDER_DB", "data/app.db")


@lru_cache(maxsize=2048)
def _logs_for_player_cached(db_key: str, player_id: int, limit: int = 20, as_of: str | None = None) -> tuple[tuple[tuple[str, Any], ...], ...]:
    cutoff_clause = "AND game_date < ?" if as_of else ""
    params: list[Any] = [player_id]
    if as_of:
        params.append(str(as_of)[:10])
    params.append(limit)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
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
        )
    return tuple(tuple(row.items()) for row in rows)


def _logs_for_player(player_id: int, limit: int = 20, as_of: str | None = None) -> list[dict[str, Any]]:
    return [dict(row) for row in _logs_for_player_cached(_db_cache_key(), player_id, limit, as_of)]


def _rate_summary(logs: list[dict[str, Any]]) -> dict[str, Any]:
    games = len(logs)
    minutes = [_num(row.get("minutes")) for row in logs]
    total_minutes = sum(minutes)
    per36 = 36 / total_minutes if total_minutes > 0 else 0
    starts = sum(1 for row in logs if row.get("started"))
    return {
        "games": games,
        "minutes": _avg(minutes),
        "points": _avg([_num(row.get("points")) for row in logs]),
        "rebounds": _avg([_num(row.get("rebounds")) for row in logs]),
        "assists": _avg([_num(row.get("assists")) for row in logs]),
        "field_goal_attempts": _avg([_num(row.get("field_goals_attempted")) for row in logs]),
        "three_point_attempts": _avg([_num(row.get("three_pointers_attempted")) for row in logs]),
        "free_throw_attempts": _avg([_num(row.get("free_throws_attempted")) for row in logs]),
        "turnovers": _avg([_num(row.get("turnovers")) for row in logs]),
        "starts": starts,
        "start_rate": round(starts / games, 3) if games else None,
        "assists_per36": round(sum(_num(row.get("assists")) for row in logs) * per36, 3) if total_minutes else None,
        "rebounds_per36": round(sum(_num(row.get("rebounds")) for row in logs) * per36, 3) if total_minutes else None,
        "points_per36": round(sum(_num(row.get("points")) for row in logs) * per36, 3) if total_minutes else None,
    }


def _player_position(player_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            "SELECT id, normalized_name, position_name, position_abbreviation FROM players WHERE id = ?",
            (player_id,),
        ).fetchone()
        fallback = None
        if row and not row["position_abbreviation"] and row["normalized_name"]:
            fallback = conn.execute(
                """
                SELECT id, position_name, position_abbreviation
                FROM players
                WHERE normalized_name=?
                  AND position_abbreviation IS NOT NULL
                ORDER BY CASE WHEN source='espn' THEN 0 ELSE 1 END, id DESC
                LIMIT 1
                """,
                (row["normalized_name"],),
            ).fetchone()
    selected = fallback or row
    return {
        "name": selected["position_name"] if selected else None,
        "abbreviation": selected["position_abbreviation"] if selected else None,
        "source": "linked_espn_player" if fallback else "matched_player" if row and row["position_abbreviation"] else "missing",
        "player_id": int(selected["id"]) if selected else player_id,
    }


@lru_cache(maxsize=4096)
def _classify_player_role_cached(db_key: str, player_id: int, as_of: str | None = None) -> tuple[tuple[str, Any], ...]:
    logs = _logs_for_player(player_id, as_of=as_of)
    rates = _rate_summary(logs)
    position = _player_position(player_id)
    warnings: list[str] = []
    if rates["games"] < 3:
        warnings.append("Role classification sample is limited.")
    minutes = _num(rates.get("minutes"))
    points = _num(rates.get("points"))
    rebounds = _num(rates.get("rebounds"))
    assists = _num(rates.get("assists"))
    fga = _num(rates.get("field_goal_attempts"))
    three_pa = _num(rates.get("three_point_attempts"))
    turnovers = _num(rates.get("turnovers"))
    assists_per36 = _num(rates.get("assists_per36"))
    rebounds_per36 = _num(rates.get("rebounds_per36"))

    position_abbreviation = str(position.get("abbreviation") or "").upper()
    frontcourt_evidence = rebounds >= 6.0 or rebounds_per36 >= 8.5
    primary_evidence = assists >= 5.0 or assists_per36 >= 6.5
    overwhelming_primary = assists >= 5.5 or assists_per36 >= 7.0
    secondary_evidence = assists >= 3.0 or (assists_per36 >= 4.5 and turnovers >= 2.0 and minutes >= 22)
    role_scores = {
        "handler": round(max(assists / 5.0, assists_per36 / 6.5), 3),
        "frontcourt": round(max(rebounds / 6.0, rebounds_per36 / 8.5), 3),
        "scorer": round(max(points / 10.0, fga / 8.5), 3),
    }
    scorer_dominant = role_scores["scorer"] >= 1.0 and role_scores["scorer"] - role_scores["handler"] >= 0.35
    role = "low_usage_role_player"
    reasons: list[str] = []
    if position_abbreviation == "C" and not overwhelming_primary:
        role = "stretch_big" if three_pa >= 2.5 else "frontcourt_rebounder"
        reasons.append("ESPN center position and rebounding profile indicate a frontcourt role.")
    elif primary_evidence:
        role = "primary_ball_handler"
        reasons.append("High assist rate indicates primary creation role.")
    elif frontcourt_evidence:
        if three_pa >= 2.5:
            role = "stretch_big"
            reasons.append("High rebound rate with meaningful three-point volume.")
        else:
            role = "frontcourt_rebounder"
            reasons.append("High rebound rate indicates frontcourt/rebounding role.")
    elif scorer_dominant:
        role = "wing_scorer"
        reasons.append("Scoring role materially exceeds the secondary creation profile.")
    elif secondary_evidence and position_abbreviation != "C" and role_scores["handler"] >= role_scores["scorer"] * 0.75:
        role = "secondary_handler"
        reasons.append("Assist creation profile indicates secondary handling.")
    elif points >= 10.0 or fga >= 8.5:
        role = "wing_scorer"
        reasons.append("Scoring and shot volume indicate wing/scoring role.")
    else:
        reasons.append("Usage profile does not clear a higher-role threshold.")

    result = {
        "role": role,
        "label": ROLE_LABELS[role],
        "sample_size": rates["games"],
        "position": position,
        "role_scores": role_scores,
        "rates": rates,
        "reasons": reasons,
        "warnings": warnings,
    }
    return tuple(result.items())


def classify_player_role(player_id: int, as_of: str | None = None) -> dict[str, Any]:
    return dict(_classify_player_role_cached(_db_cache_key(), player_id, as_of))


def clear_matchup_context_cache() -> None:
    _logs_for_player_cached.cache_clear()
    _classify_player_role_cached.cache_clear()
    _logs_allowed_by_team_cached.cache_clear()
    _role_filtered_values_cached.cache_clear()


def _team_by_name(name: str | None) -> dict[str, Any] | None:
    if not name:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM teams WHERE normalized_name = ? OR name = ? ORDER BY id LIMIT 1",
            (normalize_name(name), name),
        ).fetchone()
    return row_to_dict(row)


def _latest_player_team_name(player_id: int, as_of: str | None = None) -> str | None:
    cutoff_clause = "AND pgl.game_date < ?" if as_of else ""
    params: list[Any] = [player_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT t.name AS team_name
            FROM player_game_logs pgl
            LEFT JOIN teams t ON t.id = pgl.team_id
            WHERE pgl.player_id = ?
              {cutoff_clause}
            ORDER BY pgl.game_date DESC, pgl.id DESC
            LIMIT 1
            """,
            params,
        ).fetchone()
    return (row_to_dict(row) or {}).get("team_name")


def _opponent_from_detail(detail: dict[str, Any], player_id: int, as_of: str | None = None) -> dict[str, Any] | None:
    home = str(detail.get("home_team") or "")
    away = str(detail.get("away_team") or "")
    player_team = _latest_player_team_name(player_id, as_of=as_of) or team_assignment_provenance(int(detail.get("player_id") or player_id)).get("team_name")
    opponent_name = None
    if player_team and home and normalize_name(player_team) == normalize_name(home):
        opponent_name = away
    elif player_team and away and normalize_name(player_team) == normalize_name(away):
        opponent_name = home
    if not opponent_name:
        return None
    return _team_by_name(opponent_name)


@lru_cache(maxsize=2048)
def _logs_allowed_by_team_cached(db_key: str, team_id: int, limit_games: int | None = None, as_of: str | None = None) -> tuple[tuple[tuple[str, Any], ...], ...]:
    cutoff_clause = "AND pgl.game_date < ?" if as_of else ""
    params: list[Any] = [team_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT pgl.*, p.name AS player_name
                FROM player_game_logs pgl
                JOIN players p ON p.id = pgl.player_id
                WHERE pgl.opponent_team_id = ?
                  {cutoff_clause}
                ORDER BY pgl.game_date DESC, pgl.id DESC
                """,
                params,
            ).fetchall()
        )
    if not limit_games:
        return tuple(tuple(row.items()) for row in rows)
    seen: list[Any] = []
    allowed_games: set[Any] = set()
    for row in rows:
        gid = row.get("game_id")
        if gid not in allowed_games:
            seen.append(gid)
            allowed_games.add(gid)
        if len(seen) >= limit_games:
            break
    return tuple(tuple(row.items()) for row in rows if row.get("game_id") in allowed_games)


def _role_filtered_values(team_id: int, role: str, stat_key: str, limit_games: int | None = None, as_of: str | None = None) -> list[float]:
    return list(_role_filtered_values_cached(_db_cache_key(), team_id, role, stat_key, limit_games, as_of))


@lru_cache(maxsize=4096)
def _role_filtered_values_cached(db_key: str, team_id: int, role: str, stat_key: str, limit_games: int | None = None, as_of: str | None = None) -> tuple[float, ...]:
    values_by_game: dict[int, float] = {}
    role_cache: dict[tuple[int, str | None], str] = {}
    for raw in _logs_allowed_by_team_cached(db_key, team_id, limit_games=limit_games, as_of=as_of):
        row = dict(raw)
        pid = int(row["player_id"])
        game_date = str(row.get("game_date") or "")[:10] or None
        role_key = (pid, game_date)
        if role_key not in role_cache:
            role_cache[role_key] = classify_player_role(pid, as_of=game_date)["role"]
        if role_cache[role_key] == role and row.get("game_id") is not None:
            game_id = int(row["game_id"])
            values_by_game[game_id] = values_by_game.get(game_id, 0.0) + float(stat_value(row, stat_key))
    return tuple(values_by_game.values())


def _league_distribution(role: str, stat_key: str, as_of: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        teams = rows_to_dicts(conn.execute("SELECT id, name, abbreviation FROM teams WHERE sport = 'WNBA' OR sport IS NULL").fetchall())
    rows: list[dict[str, Any]] = []
    for team in teams:
        values = _role_filtered_values(int(team["id"]), role, stat_key, as_of=as_of)
        if len(values) >= 3:
            rows.append({"team_id": team["id"], "team": team["name"], "average": round(mean(values), 3), "sample_size": len(values)})
    rows.sort(key=lambda row: row["average"], reverse=True)
    return rows


def _rank_block(team_id: int, role: str, stat_key: str, as_of: str | None = None) -> dict[str, Any]:
    distribution = _league_distribution(role, stat_key, as_of=as_of)
    if len(distribution) < 4:
        return {"rank_high_allowed": None, "percentile_high_allowed": None, "teams_ranked": len(distribution)}
    for idx, row in enumerate(distribution, start=1):
        if int(row["team_id"]) == team_id:
            high_allowed_percentile = round(100 * (len(distribution) - idx) / max(1, len(distribution) - 1), 1)
            return {
                "rank_high_allowed": idx,
                "percentile_high_allowed": high_allowed_percentile,
                "teams_ranked": len(distribution),
            }
    return {"rank_high_allowed": None, "percentile_high_allowed": None, "teams_ranked": len(distribution)}


def matchup_context_for_prop(detail: dict[str, Any], stats_player_id: int | None = None, as_of: str | None = None) -> dict[str, Any]:
    player_id = int(stats_player_id or detail.get("player_id") or 0)
    stat_key = prop_type_to_stat_key(str(detail.get("prop_type") or ""))
    stat_label = STAT_FAMILY_LABELS.get(stat_key, stat_key.replace("_", " "))
    role = classify_player_role(player_id, as_of=as_of) if player_id else {
        "role": "low_usage_role_player",
        "label": ROLE_LABELS["low_usage_role_player"],
        "sample_size": 0,
        "rates": {},
        "reasons": [],
        "warnings": ["Player role unavailable because player could not be matched."],
    }
    opponent = _opponent_from_detail(detail, player_id, as_of=as_of) if player_id else None
    warnings = list(role.get("warnings") or [])
    if not opponent:
        return {
            "player_role": role,
            "opponent": None,
            "stat_family": stat_key,
            "stat_label": stat_label,
            "rating": "unknown",
            "direction": "neutral",
            "allowance": {},
            "fact": "Role matchup unavailable; opponent team could not be matched.",
            "notes": [],
            "warnings": warnings + ["Opponent team could not be matched for role matchup context."],
            "confidence_adjustment": 0,
        }

    opponent_id = int(opponent["id"])
    season_values = _role_filtered_values(opponent_id, str(role["role"]), stat_key, as_of=as_of)
    last10_values = _role_filtered_values(opponent_id, str(role["role"]), stat_key, limit_games=10, as_of=as_of)
    last5_values = _role_filtered_values(opponent_id, str(role["role"]), stat_key, limit_games=5, as_of=as_of)
    rank = _rank_block(opponent_id, str(role["role"]), stat_key, as_of=as_of)
    allowance = {
        "season_avg": _avg(season_values),
        "last_10_avg": _avg(last10_values),
        "last_5_avg": _avg(last5_values),
        "season_sample_size": len(season_values),
        "last_10_sample_size": len(last10_values),
        "last_5_sample_size": len(last5_values),
        **rank,
    }
    if len(season_values) < 3:
        warnings.append("Role matchup sample is too small.")
        return {
            "player_role": role,
            "opponent": {"id": opponent.get("id"), "name": opponent.get("name"), "abbreviation": opponent.get("abbreviation")},
            "stat_family": stat_key,
            "stat_label": stat_label,
            "rating": "unknown",
            "direction": "neutral",
            "allowance": allowance,
            "fact": f"{opponent.get('name')} role matchup sample is too small for {role['label']} {stat_label}.",
            "notes": [],
            "warnings": warnings,
            "confidence_adjustment": 0,
        }

    percentile = allowance.get("percentile_high_allowed")
    if percentile is None:
        season_avg = float(allowance.get("season_avg") or 0)
        last_avg = float(allowance.get("last_10_avg") or season_avg)
        if last_avg >= season_avg * 1.08:
            rating = "favorable"
        elif last_avg <= season_avg * 0.92:
            rating = "tough"
        else:
            rating = "neutral"
    elif float(percentile) >= 70:
        rating = "favorable"
    elif float(percentile) <= 30:
        rating = "tough"
    else:
        rating = "neutral"
    direction = "supports_more" if rating == "favorable" else "supports_less" if rating == "tough" else "neutral"
    confidence_adjustment = 2 if rating in {"favorable", "tough"} and len(season_values) >= 8 else 0
    rank_text = ""
    if allowance.get("rank_high_allowed") and allowance.get("teams_ranked"):
        rank_text = f" ({allowance['rank_high_allowed']} of {allowance['teams_ranked']} by most allowed)"
    fact = (
        f"{opponent.get('abbreviation') or opponent.get('name')} allows {allowance['season_avg']} {stat_label} "
        f"per game to {role['label'].lower()}s in stored logs{rank_text}."
    )
    notes = [fact]
    return {
        "player_role": role,
        "opponent": {"id": opponent.get("id"), "name": opponent.get("name"), "abbreviation": opponent.get("abbreviation")},
        "stat_family": stat_key,
        "stat_label": stat_label,
        "rating": rating,
        "direction": direction,
        "allowance": allowance,
        "fact": fact,
        "notes": notes,
        "warnings": warnings,
        "confidence_adjustment": confidence_adjustment,
    }
