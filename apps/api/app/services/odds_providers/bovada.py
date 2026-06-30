from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ...config import get_settings
from ...db import connect, json_dumps
from .base import ProviderProbeResult


class BovadaExperimentalProvider:
    source_name = "bovada_experimental"
    trusted_level = "experimental"
    supports_game_odds = False
    supports_player_props = False
    supports_watchlist_only = False

    def coverage(self) -> dict[str, Any]:
        settings = get_settings()
        with connect() as conn:
            run = conn.execute(
                """
                SELECT *
                FROM supplemental_source_runs
                WHERE source = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (self.source_name,),
            ).fetchone()
            offers = conn.execute(
                """
                SELECT
                  COUNT(*) AS offers,
                  COUNT(DISTINCT source_event_id) AS events,
                  COUNT(DISTINCT prop_type) AS markets,
                  SUM(CASE WHEN parse_status != 'parsed' THEN 1 ELSE 0 END) AS parse_failures,
                  MAX(fetched_at) AS latest_offer_at
                FROM supplemental_prop_offers
                WHERE source = ?
                """,
                (self.source_name,),
            ).fetchone()
        offers_dict = dict(offers) if offers else {}
        return {
            "source": self.source_name,
            "trusted_level": self.trusted_level,
            "enabled": settings.experimental_bovada_enabled,
            "last_run": dict(run) if run else None,
            "events": int(offers_dict.get("events") or 0),
            "markets": int(offers_dict.get("markets") or 0),
            "offers": int(offers_dict.get("offers") or 0),
            "parse_failures": int(offers_dict.get("parse_failures") or 0),
            "stale": False,
            "warnings": [] if settings.experimental_bovada_enabled else ["Bovada experimental provider is disabled."],
        }

    async def probe(self, *, sport: str = "wnba", dry_run: bool = False) -> ProviderProbeResult:
        settings = get_settings()
        if not settings.experimental_bovada_enabled:
            return ProviderProbeResult(
                enabled=False,
                status="disabled",
                warnings=["Set EXPERIMENTAL_BOVADA_ENABLED=true to run a conservative public-source probe."],
                metadata={"sport": sport, "dry_run": dry_run},
            )

        warnings = [
            "Real Bovada fetching is intentionally not enabled in v0.5.3; provider is isolated until a public structured endpoint is verified."
        ]
        if not dry_run:
            with connect() as conn:
                conn.execute(
                    """
                    INSERT INTO supplemental_source_runs(
                      source, provider, status, finished_at, warnings_json
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        self.source_name,
                        "bovada",
                        "no_coverage",
                        datetime.now(timezone.utc).isoformat(),
                        json_dumps(warnings),
                    ),
                )
        return ProviderProbeResult(
            enabled=True,
            status="no_coverage",
            warnings=warnings,
            metadata={"sport": sport, "dry_run": dry_run},
        )
