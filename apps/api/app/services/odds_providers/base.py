from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ProviderProbeResult:
    enabled: bool
    status: str
    events_found: int = 0
    markets_found: int = 0
    offers_found: int = 0
    raw_responses_stored: int = 0
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "status": self.status,
            "events_found": self.events_found,
            "markets_found": self.markets_found,
            "offers_found": self.offers_found,
            "raw_responses_stored": self.raw_responses_stored,
            "warnings": self.warnings,
            "metadata": self.metadata,
        }


class OddsProvider(Protocol):
    source_name: str
    trusted_level: str
    supports_game_odds: bool
    supports_player_props: bool
    supports_watchlist_only: bool

    def coverage(self) -> dict[str, Any]:
        ...

    async def probe(self, *, sport: str = "wnba", dry_run: bool = False) -> ProviderProbeResult:
        ...
