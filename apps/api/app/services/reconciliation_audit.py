from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import normalize_name

TEAM_ALIASES = {
    "aces": "las vegas aces",
    "liberty": "new york liberty",
    "dream": "atlanta dream",
    "wings": "dallas wings",
    "storm": "seattle storm",
    "mercury": "phoenix mercury",
    "sun": "connecticut sun",
    "sky": "chicago sky",
    "lynx": "minnesota lynx",
    "sparks": "los angeles sparks",
    "mystics": "washington mystics",
    "fever": "indiana fever",
    "valkyries": "golden state valkyries",
    "tempo": "toronto tempo",
    "fire": "portland fire",
}


def _date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return str(value)[:10]


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _team(value: str | None) -> str:
    key = normalize_name(value)
    return TEAM_ALIASES.get(key, key)


def score_candidate(odds_game: dict[str, Any], espn_game: dict[str, Any]) -> dict[str, Any] | None:
    odds_home, odds_away = _team(odds_game.get("home_team")), _team(odds_game.get("away_team"))
    espn_home, espn_away = _team(espn_game.get("home_team")), _team(espn_game.get("away_team"))
    if not all([odds_home, odds_away, espn_home, espn_away]):
        return None
    same_date = _date(odds_game.get("game_date") or odds_game.get("commence_time")) == _date(
        espn_game.get("game_date") or espn_game.get("commence_time")
    )
    reverse = odds_home == espn_away and odds_away == espn_home
    exact = odds_home == espn_home and odds_away == espn_away
    if same_date and exact:
        return {"espn_game_id": espn_game["id"], "match_method": "date_team_alias", "confidence": 0.96, "reason": "same_date_same_teams"}
    if same_date and reverse:
        return {"espn_game_id": espn_game["id"], "match_method": "reversed_home_away", "confidence": 0.82, "reason": "same_date_reversed_teams"}
    odds_time = _time(odds_game.get("commence_time"))
    espn_time = _time(espn_game.get("commence_time"))
    if exact and odds_time and espn_time and abs((odds_time - espn_time).total_seconds()) <= 36 * 3600:
        return {"espn_game_id": espn_game["id"], "match_method": "time_window_team_alias", "confidence": 0.88, "reason": "time_window_same_teams"}
    return None


def _games() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    with connect() as conn:
        odds = rows_to_dicts(
            conn.execute(
                """
                SELECT g.*, COUNT(pps.id) AS prop_count
                FROM games g
                LEFT JOIN player_prop_snapshots pps ON pps.game_id = g.id
                WHERE g.source = 'the_odds_api'
                GROUP BY g.id
                ORDER BY g.game_date, g.commence_time, g.id
                """
            ).fetchall()
        )
        espn = rows_to_dicts(
            conn.execute(
                """
                SELECT g.*
                FROM games g
                WHERE g.source = 'espn'
                ORDER BY g.game_date, g.commence_time, g.id
                """
            ).fetchall()
        )
    return odds, espn


def reconciliation_audit() -> dict[str, Any]:
    odds_games, espn_games = _games()
    with connect() as conn:
        linked = rows_to_dicts(
            conn.execute(
                """
                SELECT gsl.*, og.home_team AS odds_home_team, og.away_team AS odds_away_team,
                       eg.home_team AS espn_home_team, eg.away_team AS espn_away_team,
                       og.commence_time AS odds_start_time, eg.game_date AS espn_game_date
                FROM game_source_links gsl
                JOIN games og ON og.id = gsl.odds_game_id
                JOIN games eg ON eg.id = gsl.espn_game_id
                WHERE gsl.deleted_at IS NULL
                ORDER BY gsl.game_date DESC, gsl.id DESC
                """
            ).fetchall()
        )
    linked_odds = {int(row["odds_game_id"]) for row in linked}
    linked_espn = {int(row["espn_game_id"]) for row in linked}
    unlinked_odds: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for odds in odds_games:
        if int(odds["id"]) in linked_odds:
            continue
        candidates = [score_candidate(odds, espn) for espn in espn_games if int(espn["id"]) not in linked_espn]
        candidates = [candidate for candidate in candidates if candidate]
        enriched = []
        for candidate in sorted(candidates, key=lambda row: row["confidence"], reverse=True):
            espn = next(game for game in espn_games if int(game["id"]) == int(candidate["espn_game_id"]))
            enriched.append({**candidate, "home_team": espn.get("home_team"), "away_team": espn.get("away_team"), "game_date": _date(espn.get("game_date") or espn.get("commence_time"))})
        row = {
            "game_id": odds["id"],
            "source_game_id": odds.get("source_event_id"),
            "game_date": _date(odds.get("game_date") or odds.get("commence_time")),
            "home_team": odds.get("home_team"),
            "away_team": odds.get("away_team"),
            "start_time": odds.get("commence_time"),
            "prop_count": odds.get("prop_count") or 0,
            "reason": "no_matching_espn_game" if not enriched else "candidate_review_required",
            "candidate_count": len(enriched),
            "candidates": enriched[:5],
        }
        unlinked_odds.append(row)
        if len(enriched) > 1:
            ambiguous.append(row)
    unlinked_espn = [
        {
            "game_id": game["id"],
            "source_game_id": game.get("source_event_id"),
            "game_date": _date(game.get("game_date") or game.get("commence_time")),
            "home_team": game.get("home_team"),
            "away_team": game.get("away_team"),
            "start_time": game.get("commence_time"),
        }
        for game in espn_games
        if int(game["id"]) not in linked_espn
    ]
    return {
        "summary": {
            "odds_games_total": len(odds_games),
            "espn_games_total": len(espn_games),
            "linked_games": len(linked),
            "unlinked_odds_games": len(unlinked_odds),
            "unlinked_espn_games": len(unlinked_espn),
            "high_confidence_links": sum(1 for row in linked if float(row.get("confidence") or 0) >= 0.9),
            "medium_confidence_links": sum(1 for row in linked if 0.75 <= float(row.get("confidence") or 0) < 0.9),
            "low_confidence_links": sum(1 for row in linked if float(row.get("confidence") or 0) < 0.75),
            "ambiguous_candidates": len(ambiguous),
        },
        "linked": linked,
        "unlinked_odds_games": unlinked_odds,
        "unlinked_espn_games": unlinked_espn[:250],
        "ambiguous": ambiguous,
        "recommendations": _recommendations(unlinked_odds, ambiguous),
    }


def _recommendations(unlinked_odds: list[dict[str, Any]], ambiguous: list[dict[str, Any]]) -> list[str]:
    notes: list[str] = []
    if ambiguous:
        notes.append("Review ambiguous game candidates before grading those props.")
    if any(row["candidate_count"] == 1 for row in unlinked_odds):
        notes.append("Manual-link single-candidate Odds games after confirming teams/date.")
    if any(row["candidate_count"] == 0 and row["prop_count"] for row in unlinked_odds):
        notes.append("Refresh ESPN stats or add manual game links for prop-bearing unmatched Odds games.")
    return notes


def create_manual_link(odds_game_id: int, espn_game_id: int, confidence: float = 1.0, notes: str | None = None, linked_by: str | None = "manual") -> dict[str, Any]:
    with connect() as conn:
        odds = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ? AND source = 'the_odds_api'", (odds_game_id,)).fetchone())
        espn = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ? AND source = 'espn'", (espn_game_id,)).fetchone())
        if not odds or not espn:
            raise ValueError("Both Odds and ESPN games are required.")
        conn.execute(
            """
            INSERT INTO game_source_links(
              odds_game_id, espn_game_id, odds_source_game_id, espn_source_game_id,
              game_date, home_team_name, away_team_name, match_method, confidence,
              notes, linked_by, manual, deleted_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'manual_verified', ?, ?, ?, 1, NULL, CURRENT_TIMESTAMP)
            ON CONFLICT(odds_game_id) DO UPDATE SET
              espn_game_id=excluded.espn_game_id,
              espn_source_game_id=excluded.espn_source_game_id,
              match_method=excluded.match_method,
              confidence=excluded.confidence,
              notes=excluded.notes,
              linked_by=excluded.linked_by,
              manual=1,
              deleted_at=NULL,
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                odds_game_id,
                espn_game_id,
                odds.get("source_event_id"),
                espn.get("source_event_id"),
                _date(odds.get("game_date") or odds.get("commence_time")),
                odds.get("home_team"),
                odds.get("away_team"),
                confidence,
                notes,
                linked_by,
            ),
        )
        row = conn.execute("SELECT * FROM game_source_links WHERE odds_game_id = ?", (odds_game_id,)).fetchone()
    return row_to_dict(row) or {}


def unlink_game(link_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM game_source_links WHERE id = ?", (link_id,)).fetchone())
        if not row:
            return None
        conn.execute("UPDATE game_source_links SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (link_id,))
    return row
