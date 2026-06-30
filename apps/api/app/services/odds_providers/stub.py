from __future__ import annotations

from typing import Any

from .base import ProviderProbeResult


class ExperimentalProviderStub:
    source_name = "experimental_stub"
    trusted_level = "experimental"
    supports_game_odds = False
    supports_player_props = False
    supports_watchlist_only = False

    def coverage(self) -> dict[str, Any]:
        return {
            "source": self.source_name,
            "trusted_level": self.trusted_level,
            "enabled": False,
            "events": 0,
            "markets": 0,
            "offers": 0,
            "parse_failures": 0,
            "warnings": ["Experimental provider stub has no fetch implementation."],
        }

    async def probe(self, *, sport: str = "wnba", dry_run: bool = False) -> ProviderProbeResult:
        return ProviderProbeResult(
            enabled=False,
            status="disabled",
            warnings=["Experimental provider stub is disabled."],
            metadata={"sport": sport, "dry_run": dry_run},
        )
