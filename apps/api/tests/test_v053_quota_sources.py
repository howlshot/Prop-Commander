from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.markets import ALL_MARKETS, MAJOR_MARKETS, SECONDARY_MARKETS
from app.services.odds_api import estimate_refresh, refresh_today, resolve_market_plan
from app.services.odds_providers import BovadaExperimentalProvider, ExperimentalProviderStub
from app.services.ops import refresh_current_board
from app.services.source_coverage import source_coverage


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "app.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("ODDS_REFRESH_DEFAULT_MODE", "major")
    monkeypatch.setenv("ODDS_INCLUDE_H2H_DEFAULT", "false")
    monkeypatch.setenv("ODDS_ALLOW_ALL_MODE", "false")
    monkeypatch.setenv("EXPERIMENTAL_BOVADA_ENABLED", "false")
    init_db()
    return db_path


def test_market_mode_selection_defaults_and_modes(temp_db: Path) -> None:
    major = resolve_market_plan({"market_mode": "major"})
    assert list(major.player_markets) == MAJOR_MARKETS
    assert list(major.game_markets) == ["spreads", "totals"]

    all_mode = resolve_market_plan({"market_mode": "all"})
    assert list(all_mode.player_markets) == ALL_MARKETS
    assert "force=true" in " ".join(all_mode.warnings)

    all_with_h2h = resolve_market_plan({"market_mode": "all", "include_h2h": True, "force": True})
    assert list(all_with_h2h.game_markets) == ["h2h", "spreads", "totals"]

    secondary = resolve_market_plan({"market_mode": "secondary_only"})
    assert list(secondary.player_markets) == SECONDARY_MARKETS
    assert list(secondary.game_markets) == []

    game_context = resolve_market_plan({"market_mode": "game_context_only"})
    assert list(game_context.player_markets) == []
    assert list(game_context.game_markets) == ["spreads", "totals"]

    custom = resolve_market_plan({"market_mode": "custom", "custom_markets": ["player_points", "totals", "bad_market"]})
    assert list(custom.player_markets) == ["player_points"]
    assert list(custom.game_markets) == ["totals"]
    assert "bad_market" in " ".join(custom.warnings)


def test_estimate_refresh_uses_market_count_and_quota_headers(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source, sync_type, status, requests_used, requests_remaining)
            VALUES ('the_odds_api', 'today', 'success', 111, 389)
            """
        )

    major = estimate_refresh({"market_mode": "major", "event_count": 4})
    assert major["estimated_credits_per_event"] == len(MAJOR_MARKETS) + 2
    assert major["estimated_total_credits"] == 44
    assert major["latest_requests_remaining"] == 389
    assert major["quota_safe"] is True

    all_mode = estimate_refresh({"market_mode": "all", "event_count": 4})
    assert all_mode["estimated_credits_per_event"] == len(ALL_MARKETS) + 2
    assert all_mode["estimated_total_credits"] == 80
    assert any("force=true" in warning for warning in all_mode["warnings"])
    assert all_mode["quota_safe"] is False


def test_watchlist_only_noops_without_active_items(temp_db: Path) -> None:
    plan = resolve_market_plan({"market_mode": "watchlist_only"})
    assert plan.no_op_reason
    result = asyncio.run(refresh_today({"market_mode": "watchlist_only"}))
    assert result["status"] == "skipped"
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_sync_runs").fetchone()[0] == 0


def test_dry_run_refresh_does_not_mutate_db(temp_db: Path) -> None:
    before = {}
    with connect() as conn:
        for table in ("source_sync_runs", "raw_api_responses", "player_prop_snapshots", "game_odds_snapshots"):
            before[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    result = asyncio.run(refresh_today({"market_mode": "major", "dry_run": True}))
    assert result["status"] == "dry_run"
    assert result["planned"]["market_mode"] == "major"
    with connect() as conn:
        for table, count in before.items():
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == count


def test_current_board_dry_run_does_not_run_mutating_workflow(temp_db: Path) -> None:
    before = {}
    with connect() as conn:
        for table in ("source_sync_runs", "raw_api_responses", "player_prop_snapshots", "injury_reports"):
            before[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    result = asyncio.run(refresh_current_board({"market_mode": "major", "dry_run": True}))
    assert result["dry_run"] is True
    assert result["steps"]["odds"]["status"] == "dry_run"
    with connect() as conn:
        for table, count in before.items():
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == count


def test_supplemental_schema_and_source_coverage(temp_db: Path) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO supplemental_source_runs(source, provider, status, fetched_events, fetched_markets, parsed_offers)
            VALUES ('bovada_experimental', 'bovada', 'success', 1, 1, 1)
            """
        )
        conn.execute(
            """
            INSERT INTO supplemental_prop_offers(source, provider, source_event_id, player_name, prop_type, market_label, line_value, bookmaker)
            VALUES ('bovada_experimental', 'bovada', 'evt-1', 'Sample Player', 'player_points', 'Points', 12.5, 'Bovada')
            """
        )
    coverage = source_coverage()
    bovada = next(source for source in coverage["sources"] if source["source"] == "bovada_experimental")
    assert bovada["offers"] == 1
    assert bovada["trusted_level"] == "experimental"
    assert coverage["policy"]["supplemental_affects_board"] is False


def test_bovada_provider_disabled_and_stub_probe(temp_db: Path) -> None:
    bovada = asyncio.run(BovadaExperimentalProvider().probe())
    assert bovada.status == "disabled"
    assert bovada.enabled is False

    stub = asyncio.run(ExperimentalProviderStub().probe())
    assert stub.status == "disabled"
