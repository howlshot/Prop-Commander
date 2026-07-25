from __future__ import annotations

from typing import Any

from ..db import connect, rows_to_dicts
from .board_sources import board_source_status
from .odds_providers import BovadaExperimentalProvider, TheOddsApiProvider


def _overlap() -> dict[str, Any]:
    with connect() as conn:
        game_overlap = conn.execute(
            """
            SELECT COUNT(DISTINCT spo.game_id)
            FROM supplemental_prop_offers spo
            JOIN games g ON g.id = spo.game_id
            WHERE spo.game_id IS NOT NULL
            """
        ).fetchone()[0]
        player_overlap = conn.execute(
            """
            SELECT COUNT(DISTINCT spo.player_id)
            FROM supplemental_prop_offers spo
            WHERE spo.player_id IS NOT NULL
            """
        ).fetchone()[0]
        market_overlap = conn.execute(
            """
            SELECT COUNT(DISTINCT spo.prop_type)
            FROM supplemental_prop_offers spo
            WHERE spo.prop_type IN (
              SELECT DISTINCT prop_type FROM player_prop_snapshots WHERE source='the_odds_api'
            )
            """
        ).fetchone()[0]
        offer_overlap = conn.execute(
            """
            SELECT COUNT(*)
            FROM supplemental_prop_offers spo
            WHERE spo.game_id IS NOT NULL
              AND spo.player_id IS NOT NULL
              AND EXISTS (
                SELECT 1
                FROM player_prop_snapshots pps
                WHERE pps.game_id = spo.game_id
                  AND pps.player_id = spo.player_id
                  AND pps.prop_type = spo.prop_type
                  AND pps.source = 'the_odds_api'
              )
            """
        ).fetchone()[0]
        unmatched = rows_to_dicts(
            conn.execute(
                """
                SELECT source, player_name, team_name, source_away_team, source_home_team,
                       prop_type, market_label,
                       CASE
                         WHEN game_id IS NULL AND player_id IS NULL THEN 'missing_game_and_player_match'
                         WHEN game_id IS NULL THEN 'missing_game_match'
                         WHEN player_id IS NULL THEN 'missing_player_match'
                         ELSE 'matched'
                       END AS reason
                FROM supplemental_prop_offers
                WHERE source = 'bovada_experimental'
                  AND (game_id IS NULL OR player_id IS NULL)
                ORDER BY fetched_at DESC, id DESC
                LIMIT 25
                """
            ).fetchall()
        )
        disagreements = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  spo.source,
                  spo.bookmaker,
                  p.name AS player_name,
                  spo.prop_type,
                  spo.line_value AS supplemental_line,
                  pps.line_value AS trusted_line,
                  ABS(COALESCE(spo.line_value, 0) - COALESCE(pps.line_value, 0)) AS line_delta
                FROM supplemental_prop_offers spo
                JOIN player_prop_snapshots pps
                  ON pps.game_id = spo.game_id
                 AND pps.player_id = spo.player_id
                 AND pps.prop_type = spo.prop_type
                 AND pps.source = 'the_odds_api'
                LEFT JOIN players p ON p.id = spo.player_id
                WHERE spo.line_value IS NOT NULL
                  AND pps.line_value IS NOT NULL
                  AND ABS(spo.line_value - pps.line_value) >= 0.5
                ORDER BY line_delta DESC
                LIMIT 20
                """
            ).fetchall()
        )
    return {
        "game_overlap": int(game_overlap or 0),
        "player_overlap": int(player_overlap or 0),
        "market_overlap": int(market_overlap or 0),
        "offer_overlap": int(offer_overlap or 0),
        "unmatched_examples": unmatched,
        "line_disagreements": disagreements,
    }


def source_coverage() -> dict[str, Any]:
    trusted = TheOddsApiProvider().coverage()
    bovada = BovadaExperimentalProvider().coverage()
    board_source = board_source_status()
    return {
        "sources": [trusted, bovada],
        "overlap": _overlap(),
        "policy": {
            "trusted_primary": "the_odds_api",
            "supplemental_affects_board": bool(board_source.get("provisional")),
            "active_board_source": board_source,
            "notes": [
                "Experimental offers remain isolated until an owner explicitly activates a manual fallback.",
                "Fallback projections are provisional and excluded from trusted grading and model learning.",
            ],
        },
    }
