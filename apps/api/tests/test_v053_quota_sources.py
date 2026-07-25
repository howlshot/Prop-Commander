from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.db import connect, init_db
from app.markets import ALL_MARKETS, MAJOR_MARKETS, SECONDARY_MARKETS
from app.services.odds_api import CORE_MARKETS
from app.services.odds_api import estimate_refresh, refresh_today, resolve_market_plan
from app.services.odds_providers import BovadaExperimentalProvider, ExperimentalProviderStub
from app.services.odds_providers.bovada import _market_identity
from app.services.ops import refresh_current_board
from app.services.source_coverage import source_coverage
from app.services.source_validation import capture_history, capture_sources, source_validation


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
    core = resolve_market_plan({"market_mode": "core"})
    assert list(core.player_markets) == list(CORE_MARKETS)
    assert list(core.game_markets) == ["spreads", "totals"]

    core_props = resolve_market_plan({"market_mode": "core_props_only"})
    assert list(core_props.player_markets) == list(CORE_MARKETS)
    assert list(core_props.game_markets) == []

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


def test_bovada_team_abbreviations_distinguish_sparks_aces_and_portland(temp_db: Path) -> None:
    assert _market_identity("Total Points - Sparks Player (LAS)")[2] == "Los Angeles Sparks"
    assert _market_identity("Total Points - Aces Player (LVA)")[2] == "Las Vegas Aces"
    assert _market_identity("Total Points - Portland Player (POR)")[2] == "Portland Fire"


def _bovada_fixture() -> tuple[dict[str, object], dict[str, object]]:
    league = {
        "path": [{"description": "WNBA"}],
        "events": [
            {
                "id": "bovada-game-1",
                "description": "Las Vegas Aces @ New York Liberty",
                "link": "/basketball/wnba/las-vegas-aces-new-york-liberty-202606302000",
                "startTime": 1782864000000,
                "lastModified": 1782790349993,
                "competitors": [
                    {"name": "New York Liberty", "home": True},
                    {"name": "Las Vegas Aces", "home": False},
                ],
                "displayGroups": [{"description": "Game Lines", "markets": []}],
            }
        ],
    }
    markets = [
        ("Total Points - A'ja Wilson (LVA)", "player_points", "24.5"),
        ("Total Rebounds - A'ja Wilson (LVA)", "player_rebounds", "10.5"),
        ("Total Assists - Chelsea Gray (LVA)", "player_assists", "5.5"),
        ("Total Made 3 Points Shots - Sabrina Ionescu (NYL)", "player_threes", "3.5"),
        ("Total Points and Assists - A'ja Wilson (LVA)", "player_points_assists", "29.5"),
        ("Total Points and Rebounds - A'ja Wilson (LVA)", "player_points_rebounds", "34.5"),
        ("Total Rebounds and Assists - Breanna Stewart (NYL)", "player_rebounds_assists", "12.5"),
        ("Total Points, Rebounds and Assists - Breanna Stewart (NYL)", "player_points_rebounds_assists", "32.5"),
        ("Points Milestones - A'ja Wilson (LVA)", "ignored", "20.0"),
    ]
    detail_markets = []
    for index, (description, _prop_type, line) in enumerate(markets, start=1):
        detail_markets.append(
            {
                "id": f"market-{index}",
                "description": description,
                "descriptionKey": description.replace(" - ", " O/U - "),
                "status": "O",
                "marketTypeId": "fixture",
                "outcomes": [
                    {"id": f"over-{index}", "description": "Over", "type": "O", "status": "O", "price": {"handicap": line, "american": "-110"}},
                    {"id": f"under-{index}", "description": "Under", "type": "U", "status": "O", "price": {"handicap": line, "american": "-120"}},
                ],
            }
        )
    detail = {
        "events": [
            {
                **league["events"][0],
                "displayGroups": [
                    {"description": "Game Lines", "markets": [{"description": "Point Spread"}, {"description": "Total"}]},
                    {"description": "Player Props", "markets": detail_markets},
                ],
            }
        ]
    }
    return league, detail


def _fixture_fetcher(league: dict[str, object], detail: dict[str, object]):
    def fetcher(url: str, _timeout: int) -> tuple[int, str, dict[str, str]]:
        if "las-vegas-aces-new-york-liberty" in url:
            return 200, json.dumps([detail]), {"content-type": "application/json"}
        return 200, json.dumps([league]), {"content-type": "application/json"}

    return fetcher


def test_bovada_dry_run_parses_fixture_without_writes(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPERIMENTAL_BOVADA_ENABLED", "true")
    monkeypatch.setenv("BOVADA_MIN_SECONDS_BETWEEN_REQUESTS", "0")
    league, detail = _bovada_fixture()
    provider = BovadaExperimentalProvider(fetcher=_fixture_fetcher(league, detail), sleeper=lambda _seconds: None)

    result = asyncio.run(provider.probe(dry_run=True, max_events=1, store_raw=False))

    assert result.status == "dry_run"
    assert result.offers_found == 8
    assert result.metadata["events_with_player_props"] == 1
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM supplemental_source_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM supplemental_prop_offers").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM raw_api_responses WHERE source = 'bovada_experimental'").fetchone()[0] == 0


def test_bovada_live_probe_writes_raw_and_supplemental_offers(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPERIMENTAL_BOVADA_ENABLED", "true")
    monkeypatch.setenv("BOVADA_MIN_SECONDS_BETWEEN_REQUESTS", "0")
    league, detail = _bovada_fixture()
    with connect() as conn:
        odds_game_id = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, commence_time, home_team, away_team, status)
            VALUES ('the_odds_api', 'odds-game-1', 'WNBA', '2026-07-01T00:00:00+00:00', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
            """
        ).lastrowid
        conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, commence_time, home_team, away_team, status)
            VALUES ('espn', 'espn-game-1', 'WNBA', '2026-07-01T00:00:00+00:00', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
            """
        )
        conn.execute("INSERT INTO teams(name, abbreviation, sport, normalized_name) VALUES ('Las Vegas Aces', 'LVA', 'WNBA', 'las vegas aces')")
        team_id = conn.execute("SELECT id FROM teams WHERE name = 'Las Vegas Aces'").fetchone()["id"]
        conn.execute("INSERT INTO players(name, team_id, sport, normalized_name) VALUES (\"A'ja Wilson\", ?, 'WNBA', 'aja wilson')", (team_id,))

    provider = BovadaExperimentalProvider(fetcher=_fixture_fetcher(league, detail), sleeper=lambda _seconds: None)
    result = asyncio.run(provider.probe(dry_run=False, max_events=1, store_raw=True))

    assert result.status == "success"
    assert result.offers_found == 8
    assert result.raw_responses_stored == 2
    with connect() as conn:
        run = conn.execute("SELECT * FROM supplemental_source_runs WHERE source = 'bovada_experimental'").fetchone()
        assert run["status"] == "success"
        assert run["fetched_events"] == 1
        assert run["parsed_offers"] == 8
        assert conn.execute("SELECT COUNT(*) FROM raw_api_responses WHERE source = 'bovada_experimental'").fetchone()[0] == 2
        rows = conn.execute("SELECT prop_type, game_id, player_id, line_value FROM supplemental_prop_offers ORDER BY prop_type").fetchall()
        prop_types = {row["prop_type"] for row in rows}
        assert {
            "player_points",
            "player_rebounds",
            "player_assists",
            "player_threes",
            "player_points_assists",
            "player_points_rebounds",
            "player_rebounds_assists",
            "player_points_rebounds_assists",
        } == prop_types
        points = conn.execute("SELECT * FROM supplemental_prop_offers WHERE prop_type = 'player_points'").fetchone()
        assert points["bookmaker"] == "Bovada"
        assert points["line_value"] == 24.5
        assert points["over_price"] == -110
        assert points["under_price"] == -120
        assert points["game_id"] == odds_game_id
        assert points["player_id"] is not None
        assert points["supplemental_run_id"] == run["id"]

    coverage = source_coverage()
    bovada = next(source for source in coverage["sources"] if source["source"] == "bovada_experimental")
    assert bovada["offers"] == 8
    assert bovada["events_with_player_props"] == 1
    assert coverage["overlap"]["unmatched_examples"]


def test_source_capture_disabled_returns_warning_without_writes(temp_db: Path) -> None:
    result = asyncio.run(capture_sources({"cadence_slot": "morning"}))
    assert result["bovada"]["status"] == "disabled"
    assert result["snapshot"] is None
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_coverage_snapshots").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM supplemental_source_runs").fetchone()[0] == 0


def test_source_capture_dry_run_returns_metrics_without_writes(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPERIMENTAL_BOVADA_ENABLED", "true")
    monkeypatch.setenv("BOVADA_MIN_SECONDS_BETWEEN_REQUESTS", "0")
    league, detail = _bovada_fixture()
    provider = BovadaExperimentalProvider(fetcher=_fixture_fetcher(league, detail), sleeper=lambda _seconds: None)

    result = asyncio.run(capture_sources({"cadence_slot": "midday", "dry_run": True, "max_events": 1}, bovada_provider=provider))

    assert result["dry_run"] is True
    assert result["bovada"]["status"] == "dry_run"
    assert result["metrics"]["offers_found"] == 8
    assert result["snapshot"] is None
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_coverage_snapshots").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM supplemental_prop_offers").fetchone()[0] == 0


def test_source_capture_live_writes_snapshot_and_history(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EXPERIMENTAL_BOVADA_ENABLED", "true")
    monkeypatch.setenv("BOVADA_MIN_SECONDS_BETWEEN_REQUESTS", "0")
    league, detail = _bovada_fixture()
    provider = BovadaExperimentalProvider(fetcher=_fixture_fetcher(league, detail), sleeper=lambda _seconds: None)

    result = asyncio.run(capture_sources({"cadence_slot": "pre_tip", "max_events": 1, "notes": "fixture"}, bovada_provider=provider))

    assert result["bovada"]["status"] == "success"
    assert result["snapshot"]["cadence_slot"] == "pre_tip"
    assert result["snapshot"]["offers_found"] == 8
    assert result["snapshot"]["dry_run"] is False
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM supplemental_source_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM source_coverage_snapshots").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM raw_api_responses WHERE source = 'bovada_experimental'").fetchone()[0] == 2

    history = capture_history()
    assert history["count"] == 1
    assert history["snapshots"][0]["cadence_slot"] == "pre_tip"


def test_source_validation_summary_and_recommendation(temp_db: Path) -> None:
    recent_days = [(date.today() - timedelta(days=offset)).isoformat() for offset in (3, 2, 1)]
    with connect() as conn:
        for day in recent_days:
            conn.execute(
                """
                INSERT INTO source_coverage_snapshots(
                  source, provider, cadence_slot, events_found, prop_events_found,
                  offers_found, matched_games, matched_players, offer_overlap,
                  markets_covered_json, created_at
                )
                VALUES ('bovada_experimental', 'bovada', 'morning', 2, 1, 20, 1, 10, 6, ?, ?)
                """,
                (
                    json.dumps({
                        "player_points": 4,
                        "player_rebounds": 4,
                        "player_assists": 3,
                        "player_threes": 3,
                        "player_points_assists": 2,
                        "player_points_rebounds": 2,
                    }),
                    f"{day} 12:00:00",
                ),
            )

    validation = source_validation(days=7)
    summary = validation["summary"]
    assert summary["captures"] == 3
    assert summary["capture_days"] == 3
    assert summary["events_with_player_props_rate"] == 0.5
    assert summary["major_market_coverage_rate"] == 0.75
    assert summary["trusted_overlap_rate"] == 0.3
    assert summary["recommendation"] == "use_for_watchlist_context"


def test_source_validation_blocks_promotion_with_small_sample(temp_db: Path) -> None:
    recent_day = (date.today() - timedelta(days=1)).isoformat()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_coverage_snapshots(
              source, provider, cadence_slot, events_found, prop_events_found,
              offers_found, matched_games, matched_players, offer_overlap,
              markets_covered_json, created_at
            )
                VALUES ('bovada_experimental', 'bovada', 'morning', 2, 2, 40, 2, 30, 25, ?, ?)
                """,
                (
                    json.dumps({
                    "player_points": 5,
                    "player_rebounds": 5,
                    "player_assists": 5,
                    "player_threes": 5,
                    "player_points_assists": 5,
                    "player_points_rebounds": 5,
                        "player_rebounds_assists": 5,
                        "player_points_rebounds_assists": 5,
                    }),
                    f"{recent_day} 12:00:00",
                ),
            )
    assert source_validation(days=7)["summary"]["recommendation"] == "keep_testing"
