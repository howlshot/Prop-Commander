from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player, ensure_team
from app.services.matchup_context import classify_player_role, matchup_context_for_prop
from app.services.queries import dashboard_grouped, prop_evidence


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v085.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _game(home: str, away: str, source_id: str, date: str = "2026-07-01") -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                VALUES ('espn', ?, 'WNBA', ?, ?, ?, ?, 'final')
                """,
                (source_id, f"{date}T00:00:00Z", date, home, away),
            ).lastrowid
        )


def _log(
    *,
    player_id: int,
    game_id: int,
    team_id: int,
    opponent_team_id: int,
    source_game_id: str,
    date: str,
    minutes: float = 30,
    points: int = 12,
    rebounds: int = 4,
    assists: int = 6,
    threes: int = 1,
    turnovers: int = 2,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date,
              team_id, opponent_team_id, minutes, points, rebounds, assists,
              three_pointers_made, three_pointers_attempted, turnovers,
              field_goals_attempted, free_throws_attempted
            )
            VALUES (?, ?, 'espn', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                player_id,
                game_id,
                source_game_id,
                f"p-{player_id}",
                date,
                team_id,
                opponent_team_id,
                minutes,
                points,
                rebounds,
                assists,
                threes,
                max(1, threes + 2),
                turnovers,
                max(1, points // 2 + 5),
                3,
            ),
        )


def _current_prop_fixture() -> int:
    team_id = ensure_team("espn", "sea", "Seattle Storm")
    opponent_id = ensure_team("espn", "phx", "Phoenix Mercury")
    other_id = ensure_team("espn", "oth", "Other Team")
    player_id = ensure_player("espn", "guard", "Primary Guard", team_id)
    allowed_player_id = ensure_player("espn", "allowed-guard", "Allowed Guard", team_id)
    low_sample_player_id = ensure_player("espn", "low", "Low Sample", team_id)
    game_id = _game("Phoenix Mercury", "Seattle Storm", "current", "2026-07-01")
    for idx, points in enumerate([20, 18, 22, 16], start=1):
        gid = _game("Seattle Storm", "Other Team", f"player-{idx}", f"2026-06-{idx:02d}")
        _log(player_id=player_id, game_id=gid, team_id=team_id, opponent_team_id=other_id, source_game_id=f"player-{idx}", date=f"2026-06-{idx:02d}", points=points, assists=7)
    for idx, points in enumerate([24, 26, 28, 22], start=1):
        gid = _game("Seattle Storm", "Phoenix Mercury", f"allowed-{idx}", f"2026-06-{idx + 10:02d}")
        _log(player_id=allowed_player_id, game_id=gid, team_id=team_id, opponent_team_id=opponent_id, source_game_id=f"allowed-{idx}", date=f"2026-06-{idx + 10:02d}", points=points, assists=6)
    gid = _game("Seattle Storm", "Phoenix Mercury", "low-sample", "2026-06-25")
    _log(player_id=low_sample_player_id, game_id=gid, team_id=team_id, opponent_team_id=opponent_id, source_game_id="low-sample", date="2026-06-25", points=4, assists=1)
    with connect() as conn:
        sync_id = int(
            conn.execute(
                "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES ('the_odds_api', 'test', 'success', '{}')"
            ).lastrowid
        )
        prop_id = int(
            conn.execute(
                """
                INSERT INTO player_prop_snapshots(
                  source, bookmaker, game_id, player_id, prop_type, line_value,
                  over_price, under_price, market_key, sync_run_id
                )
                VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 18.5, -110, -110, 'player_points', ?)
                """,
                (game_id, player_id, sync_id),
            ).lastrowid
        )
        projection_id = int(
            conn.execute(
                """
                INSERT INTO prop_projections(
                  prop_snapshot_id, model_version, projected_mean, prob_over, prob_under,
                  probability_more, probability_less, fair_line, confidence, inputs_hash
                )
                VALUES (?, 'player_history_v1', 21, 0.62, 0.38, 0.62, 0.38, 21, 76, ?)
                """,
                (prop_id, f"hash-{prop_id}"),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        )
    return prop_id


def test_role_classification_uses_behavior_rates(temp_db: Path) -> None:
    prop_id = _current_prop_fixture()
    evidence = prop_evidence(prop_id)
    role = evidence["role_matchup_context"]["player_role"]
    assert role["role"] == "primary_ball_handler"
    assert role["sample_size"] >= 4


def test_matchup_context_computes_allowed_windows(temp_db: Path) -> None:
    prop_id = _current_prop_fixture()
    evidence = prop_evidence(prop_id)
    context = evidence["role_matchup_context"]
    assert context["rating"] in {"favorable", "neutral", "tough"}
    assert context["allowance"]["season_sample_size"] >= 3
    assert context["allowance"]["season_avg"] == pytest.approx(25.333)
    assert "allows" in context["fact"]


def test_low_sample_returns_unknown_with_warning(temp_db: Path) -> None:
    team_id = ensure_team("espn", "a", "A Team")
    opponent_id = ensure_team("espn", "b", "B Team")
    player_id = ensure_player("espn", "low-current", "Low Current", team_id)
    game_id = _game("B Team", "A Team", "low-current-game")
    _log(player_id=player_id, game_id=game_id, team_id=team_id, opponent_team_id=opponent_id, source_game_id="low-current-log", date="2026-06-01", points=8, assists=1)
    detail = {"player_id": player_id, "game_id": game_id, "home_team": "B Team", "away_team": "A Team", "prop_type": "player_points"}
    context = matchup_context_for_prop(detail, player_id)
    assert context["rating"] == "unknown"
    assert context["warnings"]


def test_dashboard_grouped_exposes_role_matchup_context(temp_db: Path) -> None:
    prop_id = _current_prop_fixture()
    board = dashboard_grouped(include_secondary=False)
    market = next(market for market in board["markets"] if market["best_offer"]["prop_snapshot_id"] == prop_id)
    assert market["role_matchup_context"]["player_role"]["role"] == "primary_ball_handler"
    assert market["best_offer"]["role_matchup_context"]["fact"]
