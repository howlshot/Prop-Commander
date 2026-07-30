from __future__ import annotations

from statistics import mean, median
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import normalize_name
from .stat_math import prop_type_to_stat_key


def pace_proxy(row: dict[str, Any]) -> float:
    return float(row.get("field_goals_attempted") or 0) + float(row.get("turnovers") or 0) + 0.44 * float(
        row.get("free_throws_attempted") or 0
    ) - float(row.get("offensive_rebounds") or 0)


def _average(values: list[float]) -> float | None:
    return round(mean(values), 3) if values else None


def _team_game_totals(team_id: int, allowed: bool = False, as_of: str | None = None) -> list[dict[str, Any]]:
    team_column = "opponent_team_id" if allowed else "team_id"
    cutoff_clause = "AND game_date < ?" if as_of else ""
    params: list[Any] = [team_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  game_id,
                  SUM(points) AS points,
                  SUM(rebounds) AS rebounds,
                  SUM(assists) AS assists,
                  SUM(turnovers) AS turnovers,
                  SUM(steals) AS steals,
                  SUM(blocks) AS blocks,
                  SUM(personal_fouls) AS personal_fouls,
                  SUM(field_goals_attempted) AS field_goals_attempted,
                  SUM(three_pointers_attempted) AS three_pointers_attempted,
                  SUM(free_throws_attempted) AS free_throws_attempted,
                  SUM(offensive_rebounds) AS offensive_rebounds
                FROM player_game_logs
                WHERE {team_column} = ?
                  {cutoff_clause}
                GROUP BY game_id
                ORDER BY MAX(game_date) DESC, game_id DESC
                LIMIT 20
                """,
                params,
            ).fetchall()
        )
    for row in rows:
        row["pace_proxy"] = pace_proxy(row)
    return rows


def team_context(team_id: int, as_of: str | None = None) -> dict[str, Any]:
    own = _team_game_totals(team_id, allowed=False, as_of=as_of)
    allowed = _team_game_totals(team_id, allowed=True, as_of=as_of)
    with connect() as conn:
        team = row_to_dict(conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone())
    return {
        "team": team,
        "games": len(own),
        "points_scored": _average([float(row["points"] or 0) for row in own]),
        "points_allowed": _average([float(row["points"] or 0) for row in allowed]),
        "rebounds_allowed": _average([float(row["rebounds"] or 0) for row in allowed]),
        "assists_allowed": _average([float(row["assists"] or 0) for row in allowed]),
        "turnovers_forced": _average([float(row["turnovers"] or 0) for row in allowed]),
        "steals_forced": _average([float(row["steals"] or 0) for row in own]),
        "blocks_forced": _average([float(row["blocks"] or 0) for row in own]),
        "field_goal_attempts_allowed": _average([float(row["field_goals_attempted"] or 0) for row in allowed]),
        "three_point_attempts_allowed": _average([float(row["three_pointers_attempted"] or 0) for row in allowed]),
        "free_throw_attempts_allowed": _average([float(row["free_throws_attempted"] or 0) for row in allowed]),
        "fouls_committed": _average([float(row["personal_fouls"] or 0) for row in own]),
        "pace_proxy": _average([float(row["pace_proxy"] or 0) for row in own]),
        "sample_size": min(len(own), len(allowed)),
    }


def _latest_player_team(player_id: int, as_of: str | None = None) -> dict[str, Any] | None:
    cutoff_clause = "AND pgl.game_date < ?" if as_of else ""
    params: list[Any] = [player_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT pgl.team_id, pgl.opponent_team_id, t.name AS team_name, opp.name AS opponent_name
            FROM player_game_logs pgl
            LEFT JOIN teams t ON t.id = pgl.team_id
            LEFT JOIN teams opp ON opp.id = pgl.opponent_team_id
            WHERE pgl.player_id = ?
              {cutoff_clause}
            ORDER BY pgl.game_date DESC, pgl.id DESC
            LIMIT 1
            """,
            params,
        ).fetchone()
    return row_to_dict(row)


def _team_by_name(name: str | None) -> dict[str, Any] | None:
    if not name:
        return None
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM teams WHERE normalized_name = ? OR name = ? ORDER BY id LIMIT 1",
            (normalize_name(name), name),
        ).fetchone()
    return row_to_dict(row)


def opponent_context_for_prop(detail: dict[str, Any], stats_player_id: int | None = None, as_of: str | None = None) -> dict[str, Any]:
    player_id = int(stats_player_id or detail.get("player_id") or 0)
    latest = _latest_player_team(player_id, as_of=as_of) if player_id else None
    home = detail.get("home_team")
    away = detail.get("away_team")
    if (not home or not away) and detail.get("game_id"):
        with connect() as conn:
            game = row_to_dict(
                conn.execute(
                    "SELECT home_team,away_team FROM games WHERE id=?",
                    (detail["game_id"],),
                ).fetchone()
            ) or {}
        home = home or game.get("home_team")
        away = away or game.get("away_team")
    opponent_name = None
    opponent_team_id = None
    if latest and latest.get("team_name"):
        team_name = latest["team_name"]
        if home and normalize_name(team_name) == normalize_name(str(home)):
            opponent_name = away
        elif away and normalize_name(team_name) == normalize_name(str(away)):
            opponent_name = home
    if opponent_name:
        team = _team_by_name(str(opponent_name))
        opponent_team_id = team.get("id") if team else None
    if opponent_team_id is None:
        return {
            "opponent": opponent_name or "Unknown",
            "pace_proxy": None,
            "stat_allowed_rank_or_value": None,
            "points_allowed": None,
            "rebounds_allowed": None,
            "assists_allowed": None,
            "turnovers_forced": None,
            "fouls_committed": None,
            "free_throw_attempts_allowed": None,
            "notes": ["Opponent context is unavailable because the opponent team could not be matched."],
            "confidence_adjustment": -2,
        }
    context = team_context(int(opponent_team_id), as_of=as_of)
    stat_key = prop_type_to_stat_key(str(detail.get("prop_type")))
    notes: list[str] = []
    if context["sample_size"] < 3:
        notes.append("Opponent context sample is limited.")
    if stat_key in {"points", "pra", "pr", "pa", "fantasy_points"} and context.get("points_allowed") is not None:
        notes.append(f"Opponent allows {context['points_allowed']} points per game in stored logs.")
    if stat_key in {"rebounds", "pra", "pr", "ra", "fantasy_points"} and context.get("rebounds_allowed") is not None:
        notes.append(f"Opponent allows {context['rebounds_allowed']} rebounds per game in stored logs.")
    if stat_key in {"assists", "pra", "pa", "ra", "fantasy_points"} and context.get("assists_allowed") is not None:
        notes.append(f"Opponent allows {context['assists_allowed']} assists per game in stored logs.")
    if stat_key in {"three_pointers_made"} and context.get("three_point_attempts_allowed") is not None:
        notes.append(f"Opponent allows {context['three_point_attempts_allowed']} three-point attempts per game in stored logs.")
    if stat_key in {"turnovers", "steals", "stocks"} and context.get("turnovers_forced") is not None:
        notes.append(f"Opponent games show {context['turnovers_forced']} turnovers by opponents in stored logs.")
    if stat_key in {"free_throws_made", "free_throws_attempted"} and context.get("free_throw_attempts_allowed") is not None:
        notes.append(f"Opponent allows {context['free_throw_attempts_allowed']} free throw attempts per game in stored logs.")
    confidence_adjustment = -2 if context["sample_size"] < 3 else 0
    return {
        "opponent": opponent_name or (context.get("team") or {}).get("name") or "Unknown",
        "pace_proxy": context.get("pace_proxy"),
        "stat_allowed_rank_or_value": notes[0] if notes else None,
        "points_allowed": context.get("points_allowed"),
        "rebounds_allowed": context.get("rebounds_allowed"),
        "assists_allowed": context.get("assists_allowed"),
        "turnovers_forced": context.get("turnovers_forced"),
        "fouls_committed": context.get("fouls_committed"),
        "free_throw_attempts_allowed": context.get("free_throw_attempts_allowed"),
        "field_goal_attempts_allowed": context.get("field_goal_attempts_allowed"),
        "three_point_attempts_allowed": context.get("three_point_attempts_allowed"),
        "sample_size": context.get("sample_size"),
        "notes": notes,
        "confidence_adjustment": confidence_adjustment,
    }


def implied_totals(total: float | None, spread: float | None, home_team: str, away_team: str) -> dict[str, Any]:
    if total is None or spread is None:
        return {
            "home_team_implied_total": None,
            "away_team_implied_total": None,
            "notes": ["Spread/total are unavailable; implied totals were not calculated."],
        }
    favorite = total / 2 + abs(spread) / 2
    underdog = total / 2 - abs(spread) / 2
    if spread < 0:
        return {"home_team_implied_total": round(favorite, 3), "away_team_implied_total": round(underdog, 3), "notes": []}
    return {"home_team_implied_total": round(underdog, 3), "away_team_implied_total": round(favorite, 3), "notes": []}


def game_context(game_id: int, player_team_name: str | None = None, as_of: str | None = None) -> dict[str, Any]:
    cutoff_clause = "AND ingested_at <= ?" if as_of else ""
    params: list[Any] = [game_id]
    if as_of:
        params.append(as_of)
    with connect() as conn:
        game = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone())
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT market_key, outcome_name, point, price, bookmaker_id, source_updated_at, ingested_at
                FROM game_odds_snapshots
                WHERE game_id = ?
                  {cutoff_clause}
                ORDER BY id DESC
                """,
                params,
            ).fetchall()
        )
    # ESPN's free pickcenter relays one book's number. If the paid feed has real
    # lines for this game, mixing the two would median that book against itself, so
    # the free fallback is used only when nothing trusted is available.
    from .espn_game_odds import espn_context_bookmaker_id

    fallback_bookmaker_id = espn_context_bookmaker_id()
    context_source = "the_odds_api"
    if fallback_bookmaker_id is not None:
        trusted_rows = [row for row in rows if row.get("bookmaker_id") != fallback_bookmaker_id]
        if trusted_rows:
            rows = trusted_rows
        elif rows:
            context_source = "espn_pickcenter"
    home_team = str((game or {}).get("home_team") or "")
    away_team = str((game or {}).get("away_team") or "")
    home_spreads: list[float] = []
    totals: list[float] = []
    spread_bookmakers: set[Any] = set()
    total_bookmakers: set[Any] = set()
    for row in rows:
        if row["market_key"] == "spreads" and row["point"] is not None:
            outcome = normalize_name(row.get("outcome_name"))
            point = float(row["point"])
            if home_team and outcome == normalize_name(home_team):
                home_spreads.append(point)
                spread_bookmakers.add(row.get("bookmaker_id"))
            elif away_team and outcome == normalize_name(away_team):
                home_spreads.append(-point)
                spread_bookmakers.add(row.get("bookmaker_id"))
        elif row["market_key"] == "totals" and row["point"] is not None:
            totals.append(float(row["point"]))
            total_bookmakers.add(row.get("bookmaker_id"))
    spread = round(float(median(home_spreads)), 3) if home_spreads else None
    total = round(float(median(totals)), 3) if totals else None
    implied = implied_totals(total, spread, home_team, away_team)
    team_implied = None
    opponent_implied = None
    spread_team = None
    if spread is not None and home_team and away_team:
        if spread < 0:
            spread_team = home_team
        elif spread > 0:
            spread_team = away_team
        else:
            spread_team = "pick'em"
    if player_team_name and home_team and player_team_name.lower() == home_team.lower():
        team_implied = implied["home_team_implied_total"]
        opponent_implied = implied["away_team_implied_total"]
        home_away = "home"
    elif player_team_name and away_team and player_team_name.lower() == away_team.lower():
        team_implied = implied["away_team_implied_total"]
        opponent_implied = implied["home_team_implied_total"]
        home_away = "away"
    else:
        home_away = None
    latest_update = max((row.get("source_updated_at") or row.get("ingested_at") or "" for row in rows), default=None)
    missing: list[str] = []
    if spread is None:
        missing.append("spread")
    if total is None:
        missing.append("total")
    if team_implied is None:
        missing.append("team_implied_total")
    return {
        "spread": spread,
        "spread_team": spread_team,
        "total": total,
        "home_implied_total": implied["home_team_implied_total"],
        "away_implied_total": implied["away_team_implied_total"],
        "team_implied_total": team_implied,
        "opponent_implied_total": opponent_implied,
        "book_count": len({book for book in [*spread_bookmakers, *total_bookmakers] if book is not None}),
        "context_source": context_source,
        "context_is_fallback": context_source != "the_odds_api",
        "source_updated_at": latest_update,
        "missing": missing,
        "home_away": home_away,
        "start_time": (game or {}).get("commence_time"),
        "market_freshness": latest_update,
        "notes": implied["notes"],
    }
