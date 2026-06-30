from __future__ import annotations

from typing import Any

from ...db import connect
from ..queries import latest_sync
from .base import ProviderProbeResult


class TheOddsApiProvider:
    source_name = "the_odds_api"
    trusted_level = "primary"
    supports_game_odds = True
    supports_player_props = True
    supports_watchlist_only = True

    def coverage(self) -> dict[str, Any]:
        with connect() as conn:
            row = conn.execute(
                """
                SELECT
                  COUNT(DISTINCT pps.game_id) AS games,
                  COUNT(DISTINCT pps.prop_type) AS markets,
                  COUNT(*) AS offers,
                  MAX(pps.ingested_at) AS latest_offer_at
                FROM player_prop_snapshots pps
                WHERE pps.source = 'the_odds_api'
                """
            ).fetchone()
            game_odds = conn.execute(
                """
                SELECT COUNT(*) AS offers, COUNT(DISTINCT market_key) AS markets
                FROM game_odds_snapshots
                """
            ).fetchone()
        sync = latest_sync("the_odds_api")
        row_dict = dict(row) if row else {}
        game_odds_dict = dict(game_odds) if game_odds else {}
        return {
            "source": self.source_name,
            "trusted_level": self.trusted_level,
            "enabled": True,
            "last_run": sync,
            "events": int(row_dict.get("games") or 0),
            "games": int(row_dict.get("games") or 0),
            "markets": int(row_dict.get("markets") or 0),
            "offers": int(row_dict.get("offers") or 0),
            "game_odds_markets": int(game_odds_dict.get("markets") or 0),
            "game_odds_offers": int(game_odds_dict.get("offers") or 0),
            "stale": False,
            "warnings": [],
        }

    async def probe(self, *, sport: str = "wnba", dry_run: bool = False) -> ProviderProbeResult:
        return ProviderProbeResult(
            enabled=True,
            status="trusted_primary",
            warnings=["The Odds API is probed through normal refresh/estimate endpoints, not experimental source probing."],
            metadata={"sport": sport, "dry_run": dry_run},
        )
