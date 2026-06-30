from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player, identity_review_queue, matching_status, verify_identity_review
from app.services.injuries import availability_review_queue, manual_status
from app.services.odds_api import _normalize_game_odds
from app.services.queries import dashboard_grouped, model_readiness_coverage, prop_evidence
from app.services.readiness import market_readiness
from app.services.team_context import game_context


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v032.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _sync(source: str = "the_odds_api") -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES (?, 'test', 'success', '{}')",
            (source,),
        )
        return int(cur.lastrowid)


def _game(source: str = "the_odds_api", source_event_id: str = "game-1") -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
            VALUES (?, ?, 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
            """,
            (source, source_event_id),
        )
        return int(cur.lastrowid)


def _prop(game_id: int, player_id: int, sync_run_id: int, label: str = "PLAY") -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value,
              over_price, under_price, market_key, sync_run_id
            )
            VALUES ('the_odds_api', 'Test Book', ?, ?, 'player_points', 10.5, -110, -110, 'player_points', ?)
            """,
            (game_id, player_id, sync_run_id),
        )
        prop_id = int(cur.lastrowid)
        projection = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over,
              prob_under, probability_more, probability_less, fair_line, confidence, inputs_hash
            )
            VALUES (?, 'player_history_v1', 12, 12, 0.6, 0.4, 0.6, 0.4, 12, 70, ?)
            """,
            (prop_id, f"hash-{prop_id}"),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, ?, 'MORE', 'test')",
            (int(projection.lastrowid), label),
        )
        return prop_id


def _player_log(player_id: int, source_player_id: str = "espn-player-1") -> None:
    game_id = _game("espn", f"espn-game-{player_id}")
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date,
              minutes, points, rebounds, assists
            )
            VALUES (?, ?, 'espn', ?, ?, '2026-06-01', 30, 20, 5, 4)
            """,
            (player_id, game_id, f"espn-game-{player_id}", source_player_id),
        )


def test_game_odds_normalization_and_context_implied_totals(temp_db: Path) -> None:
    sync_id = _sync()
    with connect() as conn:
        raw_id = int(
            conn.execute(
                """
                INSERT INTO raw_api_responses(sync_run_id, source, endpoint, request_url_redacted, response_body)
                VALUES (?, 'the_odds_api', 'event_game_odds', 'https://example.test', '{}')
                """,
                (sync_id,),
            ).lastrowid
        )
    inserted = _normalize_game_odds(
        {
            "id": "odds-game",
            "commence_time": "2026-06-01T00:00:00Z",
            "home_team": "New York Liberty",
            "away_team": "Las Vegas Aces",
            "bookmakers": [
                {
                    "key": "book",
                    "title": "Book",
                    "markets": [
                        {
                            "key": "spreads",
                            "last_update": "2026-06-01T00:00:00Z",
                            "outcomes": [
                                {"name": "New York Liberty", "point": -4.5, "price": -110},
                                {"name": "Las Vegas Aces", "point": 4.5, "price": -110},
                            ],
                        },
                        {
                            "key": "totals",
                            "last_update": "2026-06-01T00:00:00Z",
                            "outcomes": [
                                {"name": "Over", "point": 166.5, "price": -110},
                                {"name": "Under", "point": 166.5, "price": -110},
                            ],
                        },
                    ],
                }
            ],
        },
        raw_id,
        sync_id,
    )
    assert inserted == 4
    with connect() as conn:
        odds_game_id = int(conn.execute("SELECT id FROM games WHERE source_event_id = 'odds-game'").fetchone()["id"])
    context = game_context(odds_game_id, "New York Liberty")
    assert context["spread"] == -4.5
    assert context["spread_team"] == "New York Liberty"
    assert context["total"] == 166.5
    assert context["home_implied_total"] == pytest.approx(85.5)
    assert context["team_implied_total"] == pytest.approx(85.5)
    with connect() as conn:
        rows = conn.execute("SELECT DISTINCT sync_run_id FROM game_odds_snapshots").fetchall()
    assert [row["sync_run_id"] for row in rows] == [sync_id]


def test_identity_review_queue_safe_verify_removes_low_confidence(temp_db: Path) -> None:
    sync_id = _sync()
    prop_player = ensure_player("the_odds_api", "odds-player", "Review Player")
    with connect() as conn:
        stats_player = int(
            conn.execute(
                """
                INSERT INTO players(name, sport, normalized_name, source, source_id)
                VALUES ('Review Player', 'WNBA', 'review player', 'espn', 'espn-player')
                """
            ).lastrowid
        )
    _player_log(stats_player, "espn-player")
    _prop(_game(), prop_player, sync_id)

    queue = identity_review_queue()
    row = queue["rows"][0]
    assert row["status"] == "low_confidence"
    assert row["can_verify"] is True

    override = verify_identity_review(prop_player, verified_by="test")
    assert override["prop_player_id"] == prop_player
    assert matching_status()["low_confidence_matches"] == 0


def test_readiness_gates_top_edges_and_evidence(temp_db: Path) -> None:
    sync_id = _sync()
    prop_player = ensure_player("the_odds_api", "odds-player", "Blocked Edge")
    prop_id = _prop(_game(), prop_player, sync_id, label="PLAY")

    grouped = dashboard_grouped()
    assert grouped["top_edges"] == []
    assert len(grouped["edges_needing_review"]) == 1
    assert grouped["edges_needing_review"][0]["readiness"]["status"] == "needs_review"

    evidence = prop_evidence(prop_id)
    assert evidence is not None
    assert evidence["readiness"]["actionable"] is False


def test_availability_review_queue_and_manual_status(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "strict_unknown_blocks")
    sync_id = _sync()
    player_id = ensure_player("the_odds_api", "odds-player", "Availability Player")
    _prop(_game(), player_id, sync_id)

    queue = availability_review_queue()
    assert queue["summary"]["needs_review"] == 1
    manual_status({"player_name": "Availability Player", "status": "available"})
    assert availability_review_queue()["summary"]["needs_review"] == 0


def test_readiness_helper_statuses() -> None:
    unavailable = market_readiness(availability={"player_status": "out"})
    assert unavailable["status"] == "unavailable"
    limited = market_readiness(
        match={"matched": True, "match_confidence": 1, "logs_sample_size": 10},
        availability={"player_status": "available", "freshness_status": "fresh"},
        projection={"model_version": "player_history_v1"},
        game_context={"spread": None, "total": None},
    )
    assert limited["status"] == "limited"
    ready = market_readiness(
        match={"matched": True, "match_confidence": 1, "logs_sample_size": 10},
        availability={"player_status": "available", "freshness_status": "fresh"},
        projection={"model_version": "player_history_v1"},
        game_context={"spread": -2.5, "total": 160.5},
    )
    assert ready["status"] == "ready"
