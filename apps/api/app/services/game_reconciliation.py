from __future__ import annotations

from datetime import datetime
from typing import Any

from ..db import connect, rows_to_dicts
from .entity_matching import normalize_name


def _game_date(game: dict[str, Any]) -> str | None:
    if game.get("game_date"):
        return str(game["game_date"])[:10]
    commence_time = game.get("commence_time")
    if not commence_time:
        return None
    text = str(commence_time).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).date().isoformat()
    except ValueError:
        return str(commence_time)[:10]


def _team_pair(game: dict[str, Any]) -> tuple[str, str]:
    return normalize_name(game.get("home_team")), normalize_name(game.get("away_team"))


def _match_candidate(odds_game: dict[str, Any], espn_game: dict[str, Any]) -> tuple[str, float] | None:
    if _game_date(odds_game) != _game_date(espn_game):
        return None
    odds_home, odds_away = _team_pair(odds_game)
    espn_home, espn_away = _team_pair(espn_game)
    if odds_home and odds_away and odds_home == espn_home and odds_away == espn_away:
        return "home_away", 1.0
    if odds_home and odds_away and odds_home == espn_away and odds_away == espn_home:
        return "reversed_home_away", 0.82
    return None


def _upsert_link(odds_game: dict[str, Any], espn_game: dict[str, Any], method: str, confidence: float) -> str:
    with connect() as conn:
        existing = conn.execute(
            "SELECT id, espn_game_id, match_method, confidence FROM game_source_links WHERE odds_game_id = ?",
            (odds_game["id"],),
        ).fetchone()
        payload = (
            espn_game["id"],
            odds_game.get("source_event_id"),
            espn_game.get("source_event_id"),
            _game_date(odds_game) or _game_date(espn_game),
            odds_game.get("home_team"),
            odds_game.get("away_team"),
            method,
            confidence,
            odds_game["id"],
        )
        if existing:
            conn.execute(
                """
                UPDATE game_source_links
                SET espn_game_id = ?, odds_source_game_id = ?, espn_source_game_id = ?,
                    game_date = ?, home_team_name = ?, away_team_name = ?,
                    match_method = ?, confidence = ?, updated_at = CURRENT_TIMESTAMP
                WHERE odds_game_id = ?
                """,
                payload,
            )
            return "updated"
        conn.execute(
            """
            INSERT INTO game_source_links(
              espn_game_id, odds_source_game_id, espn_source_game_id, game_date,
              home_team_name, away_team_name, match_method, confidence, odds_game_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            payload,
        )
        return "created"


def reconcile_games() -> dict[str, Any]:
    with connect() as conn:
        odds_games = rows_to_dicts(
            conn.execute(
                """
                SELECT DISTINCT g.*
                FROM games g
                JOIN player_prop_snapshots pps ON pps.game_id = g.id
                WHERE g.source = 'the_odds_api'
                ORDER BY g.commence_time, g.id
                """
            ).fetchall()
        )
        espn_games = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM games
                WHERE source = 'espn'
                ORDER BY game_date, id
                """
            ).fetchall()
        )

    created = 0
    updated = 0
    unmatched_odds: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    matched_espn_ids: set[int] = set()
    warnings: list[str] = []

    for odds_game in odds_games:
        candidates: list[tuple[dict[str, Any], str, float]] = []
        for espn_game in espn_games:
            match = _match_candidate(odds_game, espn_game)
            if match:
                candidates.append((espn_game, match[0], match[1]))

        if len(candidates) == 1:
            espn_game, method, confidence = candidates[0]
            action = _upsert_link(odds_game, espn_game, method, confidence)
            matched_espn_ids.add(int(espn_game["id"]))
            if action == "created":
                created += 1
            else:
                updated += 1
        elif not candidates:
            unmatched_odds.append(
                {
                    "odds_game_id": odds_game["id"],
                    "source_event_id": odds_game.get("source_event_id"),
                    "game_date": _game_date(odds_game),
                    "home_team": odds_game.get("home_team"),
                    "away_team": odds_game.get("away_team"),
                    "reason": "no_same_date_team_match",
                }
            )
        else:
            ambiguous.append(
                {
                    "odds_game_id": odds_game["id"],
                    "source_event_id": odds_game.get("source_event_id"),
                    "candidate_espn_game_ids": [candidate[0]["id"] for candidate in candidates],
                    "reason": "multiple_same_date_team_matches",
                }
            )
            warnings.append(f"Ambiguous ESPN match for Odds game {odds_game['id']}.")

    linked_espn_ids = matched_espn_ids
    with connect() as conn:
        linked_espn_ids.update(
            int(row["espn_game_id"])
            for row in conn.execute("SELECT espn_game_id FROM game_source_links").fetchall()
            if row["espn_game_id"] is not None
        )
    unmatched_espn = [
        {
            "espn_game_id": game["id"],
            "source_event_id": game.get("source_event_id"),
            "game_date": _game_date(game),
            "home_team": game.get("home_team"),
            "away_team": game.get("away_team"),
        }
        for game in espn_games
        if int(game["id"]) not in linked_espn_ids
    ]

    return {
        "matches_created": created,
        "matches_updated": updated,
        "unmatched_odds_games": unmatched_odds,
        "unmatched_espn_games": unmatched_espn,
        "ambiguous_matches": ambiguous,
        "warnings": warnings,
    }

