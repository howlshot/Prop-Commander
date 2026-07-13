from __future__ import annotations

from pathlib import Path

import pytest
from httpx import Headers

from app.db import connect, init_db, json_dumps
from app.services.entity_matching import ensure_player, matching_status
from app.services.espn import _log_values
from app.services.game_reconciliation import reconcile_games
from app.services.grading import grade_final_games
from app.services.odds_api import _update_sync_quota
from app.services.queries import dashboard, dashboard_grouped, projection_audit, settings_status


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v021.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _sync(source: str, status: str = "success", metadata: dict | None = None) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES (?, 'test', ?, ?)",
            (source, status, json_dumps(metadata or {})),
        )
        return int(cur.lastrowid)


def _game(source: str, source_event_id: str, home: str, away: str, date: str, status: str = "scheduled") -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
            VALUES (?, ?, 'WNBA', ?, ?, ?, ?, ?)
            """,
            (source, source_event_id, f"{date}T00:00:00Z", date, home, away, status),
        )
        return int(cur.lastrowid)


def _prop(
    game_id: int,
    player_id: int,
    prop_type: str = "player_points",
    line: float = 10.5,
    sync_run_id: int | None = None,
    bookmaker: str = "Test Book",
    label: str = "PLAY",
    side: str = "MORE",
    confidence: int = 70,
    prob_over: float = 0.6,
    prob_under: float = 0.4,
    source_updated_at: str = "2026-06-01T12:00:00Z",
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value,
              over_price, under_price, market_key, sync_run_id, source_updated_at
            )
            VALUES ('the_odds_api', ?, ?, ?, ?, ?, -110, -110, ?, ?, ?)
            """,
            (bookmaker, game_id, player_id, prop_type, line, prop_type, sync_run_id, source_updated_at),
        )
        prop_id = int(cur.lastrowid)
        projection = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median,
              prob_over, prob_under, fair_line, confidence, inputs_hash
            )
            VALUES (?, 'player_history_v1', ?, ?, 0.6, 0.4, ?, 70, ?)
            """,
            (prop_id, line + 2, line + 2, line + 2, f"hash-{prop_id}"),
        )
        conn.execute(
            """
            UPDATE prop_projections
            SET prob_over = ?, prob_under = ?, probability_more = ?, probability_less = ?, confidence = ?
            WHERE id = ?
            """,
            (prob_over, prob_under, prob_over, prob_under, confidence, int(projection.lastrowid)),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, ?, ?, 'test')",
            (int(projection.lastrowid), label, side),
        )
        return prop_id


def _player_log(player_id: int, game_id: int) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date,
              minutes, points, rebounds, assists, steals, blocks, turnovers,
              three_pointers_made, field_goals_made, field_goals_attempted,
              free_throws_made, free_throws_attempted
            )
            VALUES (?, ?, 'espn', ?, ?, '2026-06-01', 31, 22, 11, 10, 2, 1, 3, 4, 8, 16, 2, 3)
            """,
            (player_id, game_id, f"espn-game-{game_id}", f"espn-player-{player_id}"),
        )


def test_settings_status_separates_odds_and_espn_syncs(temp_db: Path) -> None:
    odds_id = _sync("the_odds_api", metadata={"events_inserted": 1})
    _sync("espn", metadata={"games_upserted": 2, "logs_upserted": 44})
    status = settings_status(True, {"available": False})
    assert status["oddsApi"]["lastSync"]["id"] == odds_id
    assert status["oddsApi"]["lastSync"]["source"] == "the_odds_api"
    assert status["stats"]["source"] == "espn"
    assert status["stats"]["gamesUpdated"] == 2
    assert status["stats"]["playerLogsUpdated"] == 44


def test_odds_quota_headers_populate_sync_run(temp_db: Path) -> None:
    sync_id = _sync("the_odds_api")
    _update_sync_quota(sync_id, Headers({"x-requests-used": "12", "x-requests-remaining": "88"}))
    with connect() as conn:
        row = conn.execute("SELECT requests_used, requests_remaining FROM source_sync_runs WHERE id = ?", (sync_id,)).fetchone()
    assert row["requests_used"] == 12
    assert row["requests_remaining"] == 88


def test_dashboard_prefers_latest_sync_run_id(temp_db: Path) -> None:
    old_sync = _sync("the_odds_api")
    latest_sync = _sync("the_odds_api")
    player_id = ensure_player("test", "p1", "Latest Player")
    old_game = _game("the_odds_api", "old", "Home", "Away", "2026-06-01")
    latest_game = _game("the_odds_api", "latest", "Home", "Away", "2026-06-02")
    _prop(old_game, player_id, line=8.5, sync_run_id=old_sync)
    latest_prop = _prop(latest_game, player_id, line=9.5, sync_run_id=latest_sync)
    board = dashboard()
    assert [prop["id"] for prop in board["props"]] == [latest_prop]


def test_grouped_dashboard_preserves_offers_and_legacy_dashboard(temp_db: Path) -> None:
    sync_id = _sync("the_odds_api")
    player_id = ensure_player("test", "p1", "Grouped Player")
    game_id = _game("the_odds_api", "latest", "New York Liberty", "Las Vegas Aces", "2026-06-01")
    first = _prop(game_id, player_id, line=10.5, sync_run_id=sync_id, bookmaker="DraftKings")
    second = _prop(game_id, player_id, line=11.5, sync_run_id=sync_id, bookmaker="FanDuel")

    raw = dashboard()
    grouped = dashboard_grouped()

    assert {prop["id"] for prop in raw["props"]} == {first, second}
    assert grouped["latest_odds_sync_run_id"] == sync_id
    assert grouped["board_freshness"]["sync_run_id"] == sync_id
    assert grouped["board_freshness"]["offer_count"] == 2
    assert grouped["board_freshness"]["player_markets"] == ["player_points"]
    assert grouped["board_window"]["start_date"] == "2026-06-01"
    assert grouped["summary"]["offers"] == 2
    assert grouped["summary"]["markets"] == 1
    assert grouped["summary"]["player_history_v1"] == 1
    assert grouped["summary"]["policy_default_availability_players"] == 1
    assert grouped["summary"]["policy_default_availability_markets"] == 1
    assert any(alert["level"] == "info" and "1 player" in alert["message"] for alert in grouped["alerts"])
    assert len(grouped["markets"]) == 1
    market = grouped["markets"][0]
    assert market["group_id"] == f"{game_id}_{player_id}_player_points"
    assert {offer["prop_snapshot_id"] for offer in market["offers"]} == {first, second}
    assert grouped["matchups"][0]["prop_offer_count"] == 2
    assert grouped["matchups"][0]["grouped_market_count"] == 1


def test_grouped_dashboard_best_offer_prefers_label_confidence_probability_and_side_line(temp_db: Path) -> None:
    sync_id = _sync("the_odds_api")
    player_id = ensure_player("test", "p1", "Best Offer Player")
    game_id = _game("the_odds_api", "latest", "New York Liberty", "Las Vegas Aces", "2026-06-01")
    avoid = _prop(game_id, player_id, line=8.5, sync_run_id=sync_id, bookmaker="Avoid", label="AVOID", confidence=99)
    lean = _prop(
        game_id,
        player_id,
        line=12.5,
        sync_run_id=sync_id,
        bookmaker="Lean",
        label="LEAN",
        confidence=80,
        prob_over=0.7,
    )
    play_worse_line = _prop(
        game_id,
        player_id,
        line=11.5,
        sync_run_id=sync_id,
        bookmaker="Play Worse",
        label="PLAY",
        confidence=80,
        prob_over=0.62,
    )
    play_best_line = _prop(
        game_id,
        player_id,
        line=10.5,
        sync_run_id=sync_id,
        bookmaker="Play Best",
        label="PLAY",
        confidence=80,
        prob_over=0.62,
    )

    market = dashboard_grouped()["markets"][0]

    assert {offer["prop_snapshot_id"] for offer in market["offers"]} == {avoid, lean, play_worse_line, play_best_line}
    assert market["best_offer"]["prop_snapshot_id"] == play_best_line
    assert market["best_offer"]["original_recommendation"] == "PLAY"
    assert market["best_offer"]["recommendation"] == "LEAN"
    assert market["projection_summary"]["recommendation"] == "LEAN"


def test_grouped_dashboard_matchup_counts_and_low_confidence_match(temp_db: Path) -> None:
    sync_id = _sync("the_odds_api")
    odds_player = ensure_player("the_odds_api", "odds-player", "Low Confidence Player")
    game_id = _game("the_odds_api", "latest", "New York Liberty", "Las Vegas Aces", "2026-06-01")
    _prop(game_id, odds_player, line=10.5, sync_run_id=sync_id, label="PASS")
    with connect() as conn:
        stats_player = conn.execute(
            """
            INSERT INTO players(name, sport, normalized_name, source, source_id)
            VALUES ('Low  Confidence Player', 'WNBA', 'low confidence player', 'espn', 'espn-player')
            """
        )
        stats_player_id = int(stats_player.lastrowid)
    _player_log(stats_player_id, game_id)

    grouped = dashboard_grouped()
    market = grouped["markets"][0]
    matchup = grouped["matchups"][0]

    assert market["match"]["is_low_confidence"] is True
    assert market["match"]["match_method"] == "normalized_name"
    assert grouped["summary"]["low_confidence_matches"] == 1
    assert matchup["pass_count"] == 1
    assert matchup["model_ready_count"] == 1
    assert matchup["low_confidence_match_count"] == 1


def test_game_reconciliation_exact_reversed_no_match_and_ambiguous(temp_db: Path) -> None:
    player_id = ensure_player("test", "p1", "Test Player")
    exact_odds = _game("the_odds_api", "odds-exact", "New York Liberty", "Las Vegas Aces", "2026-06-01")
    reversed_odds = _game("the_odds_api", "odds-reversed", "Seattle Storm", "Chicago Sky", "2026-06-02")
    no_match_odds = _game("the_odds_api", "odds-none", "Phoenix Mercury", "Dallas Wings", "2026-06-03")
    ambiguous_odds = _game("the_odds_api", "odds-ambiguous", "Home Team", "Away Team", "2026-06-04")
    for game_id in (exact_odds, reversed_odds, no_match_odds, ambiguous_odds):
        _prop(game_id, player_id)
    _game("espn", "espn-exact", "New York Liberty", "Las Vegas Aces", "2026-06-01")
    _game("espn", "espn-reversed", "Chicago Sky", "Seattle Storm", "2026-06-02")
    _game("espn", "espn-ambiguous-1", "Home Team", "Away Team", "2026-06-04")
    _game("espn", "espn-ambiguous-2", "Home Team", "Away Team", "2026-06-04")
    result = reconcile_games()
    assert result["matches_created"] == 2
    assert len(result["unmatched_odds_games"]) == 1
    assert len(result["ambiguous_matches"]) == 1
    second = reconcile_games()
    assert second["matches_created"] == 0
    assert second["matches_updated"] == 2
    with connect() as conn:
        methods = {row["match_method"] for row in conn.execute("SELECT match_method FROM game_source_links").fetchall()}
    assert methods == {"home_away", "reversed_home_away"}


def test_grading_uses_reconciled_games_for_supported_values(temp_db: Path) -> None:
    odds_game = _game("the_odds_api", "odds", "Home", "Away", "2026-06-01")
    espn_game = _game("espn", "espn", "Home", "Away", "2026-06-01", status="final")
    player_id = ensure_player("espn", "espn-player", "Graded Player")
    _player_log(player_id, espn_game)
    prop_types = {
        "player_points": 22,
        "player_rebounds": 11,
        "player_assists": 10,
        "player_points_rebounds_assists": 43,
        "player_blocks_steals": 3,
        "player_turnovers": 3,
        "player_fantasy_points": 56.2,
        "player_double_double": 1,
        "player_triple_double": 1,
    }
    for prop_type, actual in prop_types.items():
        line = 0.5 if prop_type in {"player_double_double", "player_triple_double"} else max(0.0, actual - 1)
        _prop(odds_game, player_id, prop_type=prop_type, line=line)
    reconcile_games()
    result = grade_final_games()
    assert result["graded"] == len(prop_types)
    with connect() as conn:
        actuals = {
            row["prop_type"]: row["actual_value"]
            for row in conn.execute(
                """
                SELECT pps.prop_type, o.actual_value
                FROM outcomes o
                JOIN player_prop_snapshots pps ON pps.id = o.prop_snapshot_id
                """
            ).fetchall()
        }
    for prop_type, actual in prop_types.items():
        assert actuals[prop_type] == pytest.approx(actual)


def test_espn_label_aware_parser_handles_shuffled_labels_and_rejects_unsafe_rows() -> None:
    labels = ["PTS", "MIN", "AST", "REB", "FG", "3PT", "FT", "TO", "STL", "BLK", "OREB", "DREB", "PF", "+/-"]
    stats = ["20", "31", "5", "7", "8-15", "2-5", "2-2", "2", "1", "1", "1", "6", "2", "+8"]
    values, warnings = _log_values(stats, labels)
    assert warnings == []
    assert values is not None
    assert values["points"] == 20
    assert values["minutes"] == 31
    assert values["field_goals_made"] == 8
    assert values["three_pointers_attempted"] == 5
    unsafe, unsafe_warnings = _log_values(["31", "20"], None)
    assert unsafe is None
    assert unsafe_warnings


def test_matching_status_and_projection_audit_report_visibility(temp_db: Path) -> None:
    sync_id = _sync("the_odds_api")
    matched = ensure_player("test", "matched", "Matched Player")
    unmatched = ensure_player("test", "unmatched", "Unmatched Player")
    game_id = _game("the_odds_api", "odds", "Home", "Away", "2026-06-01")
    _prop(game_id, matched, sync_run_id=sync_id)
    _prop(game_id, unmatched, sync_run_id=sync_id)
    _player_log(matched, game_id)
    status = matching_status()
    assert status["total_prop_players"] == 2
    assert status["matched_players"] == 1
    assert status["unmatched_players"] == 1
    audit = projection_audit()
    assert audit["total_latest_props"] == 2
    assert audit["missing_logs"] == 1
    assert audit["player_history_v1"] == 2
