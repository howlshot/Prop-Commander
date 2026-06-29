from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player
from app.services.watchlist import (
    archive_watchlist_item,
    create_watchlist_item,
    list_watchlist_items,
    refresh_watchlist_item,
    refresh_watchlist_items,
    update_watchlist_item,
    watchlist_history,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v04.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _sync() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )


def _game() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('the_odds_api', 'game-1', 'WNBA', '2026-06-01T00:00:00Z', '2026-06-01', 'New York Liberty', 'Las Vegas Aces', 'scheduled')
                """
            ).lastrowid
        )


def _prop(
    game_id: int,
    player_id: int,
    sync_run_id: int,
    *,
    line: float,
    bookmaker: str = "Book A",
    label: str = "LEAN",
    side: str = "MORE",
    confidence: int = 66,
    prob_more: float = 0.56,
    over_price: int = -110,
    under_price: int = -110,
) -> int:
    with connect() as conn:
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', ?, ?, ?, 'player_points', ?, ?, ?, 'player_points', ?)
                """,
                (bookmaker, game_id, player_id, line, over_price, under_price, sync_run_id),
            ).lastrowid
        )
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id, model_version, projected_mean, projected_median,
                  prob_over, prob_under, probability_more, probability_less,
                  fair_line, confidence, inputs_hash
                )
                VALUES (?, 'player_history_v1', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (prop_id, line + 1, line + 1, prob_more, 1 - prob_more, prob_more, 1 - prob_more, line + 1, confidence, f"h-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, ?, ?, 'test')",
            (projection_id, label, side),
        )
    return prop_id


def _fixture() -> tuple[int, int, int]:
    player_id = ensure_player("the_odds_api", "p1", "Watch Player")
    game_id = _game()
    sync_id = _sync()
    prop_id = _prop(game_id, player_id, sync_id, line=10.5, bookmaker="Book A", side="MORE")
    return game_id, player_id, prop_id


def test_watchlist_schema_create_list_update_archive_and_duplicate(temp_db: Path) -> None:
    _, _, prop_id = _fixture()
    created = create_watchlist_item(prop_id, watched_side="over", watched_bookmaker="Book A", notes="track this")
    item = created["item"]
    assert created["duplicate"] is False
    assert item["watched_side"] == "MORE"
    assert item["notes"] == "track this"
    duplicate = create_watchlist_item(prop_id, watched_side="MORE", watched_bookmaker="Book A")
    assert duplicate["duplicate"] is True

    listed = list_watchlist_items()
    assert listed["summary"]["active"] == 1
    updated = update_watchlist_item(int(item["id"]), {"notes": "updated"})
    assert updated is not None
    assert updated["notes"] == "updated"
    archived = archive_watchlist_item(int(item["id"]))
    assert archived is not None
    assert archived["status"] == "archived"
    assert list_watchlist_items()["summary"]["active"] == 0


def test_watchlist_side_aware_over_line_movement_and_events(temp_db: Path) -> None:
    game_id, player_id, prop_id = _fixture()
    item = create_watchlist_item(prop_id, watched_side="over", watched_bookmaker="Book A")["item"]
    latest_sync = _sync()
    _prop(game_id, player_id, latest_sync, line=11.5, bookmaker="Book A", label="PASS", side="MORE", confidence=58, prob_more=0.52)

    refreshed = refresh_watchlist_item(int(item["id"]))
    assert refreshed is not None
    movement = refreshed["movement"]
    assert movement["line_moved"] is True
    assert movement["line_delta"] == pytest.approx(1.0)
    assert movement["line_direction"] == "worse"
    assert movement["recommendation_changed"] is True

    history = watchlist_history(int(item["id"]))
    assert history is not None
    event_types = {event["event_type"] for event in history["events"]}
    assert {"line_moved", "recommendation_changed"}.issubset(event_types)
    count = len(history["events"])
    refresh_watchlist_item(int(item["id"]))
    assert len(watchlist_history(int(item["id"]))["events"]) == count


def test_watchlist_side_aware_under_and_best_book_movement(temp_db: Path) -> None:
    player_id = ensure_player("the_odds_api", "p1", "Under Player")
    game_id = _game()
    old_sync = _sync()
    prop_id = _prop(game_id, player_id, old_sync, line=8.5, bookmaker="Book A", side="LESS", prob_more=0.44)
    item = create_watchlist_item(prop_id, watched_side="under", watched_bookmaker="Book A")["item"]

    latest_sync = _sync()
    _prop(game_id, player_id, latest_sync, line=9.5, bookmaker="Book B", label="PLAY", side="LESS", confidence=72, prob_more=0.38)
    _prop(game_id, player_id, latest_sync, line=8.0, bookmaker="Book A", label="PASS", side="LESS", confidence=55, prob_more=0.48)
    refreshed = refresh_watchlist_item(int(item["id"]))
    assert refreshed is not None
    assert refreshed["movement"]["line_direction"] == "better"
    assert refreshed["movement"]["same_book_line_direction"] == "worse"
    assert refreshed["movement"]["best_book_changed"] is True


def test_watchlist_readiness_availability_and_grading_integration(temp_db: Path) -> None:
    game_id, player_id, prop_id = _fixture()
    item = create_watchlist_item(prop_id, watched_side="over", watched_bookmaker="Book A")["item"]
    with connect() as conn:
        conn.execute(
            """
            UPDATE watchlist_items
            SET created_from_readiness_status = 'needs_review',
                created_from_availability_status = 'questionable'
            WHERE id = ?
            """,
            (item["id"],),
        )
        outcome_id = int(
            conn.execute(
                """
                INSERT INTO outcomes(prop_snapshot_id, actual_value, result, closing_line, graded_at)
                VALUES (?, 12, 'hit', 10.5, CURRENT_TIMESTAMP)
                """,
                (prop_id,),
            ).lastrowid
        )
        rec_id = conn.execute(
            """
            SELECT r.id
            FROM recommendations r
            JOIN prop_projections pp ON pp.id = r.projection_id
            WHERE pp.prop_snapshot_id = ?
            LIMIT 1
            """,
            (prop_id,),
        ).fetchone()["id"]
        conn.execute(
            "INSERT INTO graded_results(recommendation_id, outcome_id, hit, closing_line_value, projection_error) VALUES (?, ?, 1, 10.5, 1.0)",
            (rec_id, outcome_id),
        )

    refreshed = refresh_watchlist_item(int(item["id"]))
    assert refreshed is not None
    assert refreshed["result"]["result"] == "hit"
    event_types = {event["event_type"] for event in watchlist_history(int(item["id"]))["events"]}
    assert "graded" in event_types


def test_refresh_all_watchlist_items(temp_db: Path) -> None:
    _, _, prop_id = _fixture()
    create_watchlist_item(prop_id)
    result = refresh_watchlist_items()
    assert result["refreshed"] == 1
    assert result["watchlist"]["summary"]["active"] == 1
