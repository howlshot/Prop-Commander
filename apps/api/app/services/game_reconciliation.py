from __future__ import annotations

from typing import Any

from ..db import connect, rows_to_dicts
from .reconciliation_audit import _date, score_candidate


def _reconcile_method(method: str) -> str:
    if method in {"date_team_alias", "time_window_team_alias"}:
        return "home_away"
    return method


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
            _date(odds_game.get("game_date") or odds_game.get("commence_time")) or _date(espn_game.get("game_date") or espn_game.get("commence_time")),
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
                    match_method = ?, confidence = ?, manual = 0, deleted_at = NULL, updated_at = CURRENT_TIMESTAMP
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
            match = score_candidate(odds_game, espn_game)
            if match:
                candidates.append((espn_game, match["match_method"], float(match["confidence"])))

        if len(candidates) == 1:
            espn_game, method, confidence = candidates[0]
            action = _upsert_link(odds_game, espn_game, _reconcile_method(method), confidence)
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
                    "game_date": _date(odds_game.get("game_date") or odds_game.get("commence_time")),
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
            for row in conn.execute("SELECT espn_game_id FROM game_source_links WHERE deleted_at IS NULL").fetchall()
            if row["espn_game_id"] is not None
        )
    unmatched_espn = [
        {
            "espn_game_id": game["id"],
            "source_event_id": game.get("source_event_id"),
            "game_date": _date(game.get("game_date") or game.get("commence_time")),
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
