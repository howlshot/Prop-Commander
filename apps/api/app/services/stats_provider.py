from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class StatRefreshResult:
    source: str
    sync_run_id: int
    games_seen: int = 0
    games_upserted: int = 0
    teams_upserted: int = 0
    players_upserted: int = 0
    logs_upserted: int = 0
    raw_responses: int = 0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "sync_run_id": self.sync_run_id,
            "games_seen": self.games_seen,
            "games_upserted": self.games_upserted,
            "teams_upserted": self.teams_upserted,
            "players_upserted": self.players_upserted,
            "logs_upserted": self.logs_upserted,
            "raw_responses": self.raw_responses,
            "warnings": self.warnings,
        }

