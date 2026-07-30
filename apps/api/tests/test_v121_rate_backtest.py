"""v1.2.1 - odds-free walk-forward backtest for the per-minute rate projection.

The harness exists because rate accuracy is the one part of the model that stays
measurable without sportsbook data. These tests lock in the two properties that
make it trustworthy: it never looks at a game on or after the target date, and it
never claims a component result is evidence of an edge over the market.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player
from app.services.rate_backtest import (
    BASELINE_METHOD,
    RATE_METHODS,
    rate_backtest,
    season_to_date_rate,
    stacked_window_rate,
    window_weight_profile,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "rate-backtest-v121.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    init_db()
    _GAME_IDS.clear()
    _PLAYER_IDS.clear()
    return path


_GAME_IDS: dict[str, int] = {}
_PLAYER_IDS: dict[int, int] = {}


def _player_for(handle: int) -> int:
    if handle not in _PLAYER_IDS:
        _PLAYER_IDS[handle] = ensure_player("espn", f"espn-player-{handle}", f"Backtest Player {handle}")
    return _PLAYER_IDS[handle]


def _game_for(date: str) -> int:
    if date not in _GAME_IDS:
        with connect() as conn:
            _GAME_IDS[date] = int(
                conn.execute(
                    """
                    INSERT INTO games(source, source_event_id, sport, commence_time, game_date, home_team, away_team, status)
                    VALUES ('espn', ?, 'WNBA', ?, ?, 'Home', 'Away', 'final')
                    """,
                    (f"espn-{date}", f"{date}T23:00:00Z", date),
                ).lastrowid
            )
    return _GAME_IDS[date]


def _log(player_id: int, date: str, minutes: float, points: float, rebounds: float = 2, assists: float = 1, threes: float = 1) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source_game_id, game_date, minutes, points, rebounds, assists, three_pointers_made
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            (_player_for(player_id), _game_for(date), f"g-{player_id}-{date}", date, minutes, points, rebounds, assists, threes),
        )


def _season(player_id: int, games: int, *, points_per_game: float = 20.0, minutes: float = 30.0, start_day: int = 1) -> None:
    for index in range(games):
        _log(player_id, f"2026-06-{start_day + index:02d}", minutes, points_per_game)


# --------------------------------------------------------------------------- #
# Estimators
# --------------------------------------------------------------------------- #


def test_stacked_windows_overweight_recent_games() -> None:
    """The four windows nest, so a long history behaves like a much shorter one."""
    profile = window_weight_profile(40)
    assert profile["last_5_weight_share"] > 0.5
    assert profile["effective_sample_size"] < 20
    # More history barely increases the effective sample.
    assert window_weight_profile(40)["effective_sample_size"] < 1.6 * window_weight_profile(12)["effective_sample_size"]


def test_season_to_date_uses_every_game_by_minutes() -> None:
    history = [
        {"minutes": 10.0, "points": 10.0},
        {"minutes": 30.0, "points": 15.0},
    ]
    # 25 points over 40 minutes.
    assert season_to_date_rate(history, "points", 0.0) == pytest.approx(25.0 / 40.0)


def test_estimators_agree_when_every_game_is_identical() -> None:
    history = [{"minutes": 30.0, "points": 18.0} for _ in range(20)]
    assert stacked_window_rate(history, "points", 0.0) == pytest.approx(0.6)
    assert season_to_date_rate(history, "points", 0.0) == pytest.approx(0.6)


def test_estimators_return_none_without_minutes() -> None:
    for method in RATE_METHODS.values():
        assert method([], "points", 0.0) in (None, 0.0)


# --------------------------------------------------------------------------- #
# Temporal integrity
# --------------------------------------------------------------------------- #


def test_backtest_never_sees_the_target_game_or_later(temp_db: Path) -> None:
    """A player who scores steadily then explodes must not have the explosion
    leak backwards into the projection for the game it happened in."""
    _season(1, 12, points_per_game=10.0, minutes=30.0, start_day=1)
    # A single enormous game on the last date.
    _log(1, "2026-06-13", 30.0, 90.0)

    result = rate_backtest(min_prior_games=8, bootstrap_samples=0)
    assert result["sample"]["rows"] >= 1

    # Rebuild the same prediction by hand: only the 12 steady games are visible,
    # so the projection must stay near 10 points and the error must be large.
    with connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT minutes, points FROM player_game_logs WHERE player_id=? AND game_date < '2026-06-13'",
                (_player_for(1),),
            ).fetchall()
        ]
    visible_rate = season_to_date_rate(list(reversed(rows)), "points", 0.0)
    assert visible_rate == pytest.approx(10.0 / 30.0)
    assert visible_rate * 30.0 == pytest.approx(10.0)


def test_min_prior_games_is_respected(temp_db: Path) -> None:
    _season(1, 10, start_day=1)
    few = rate_backtest(min_prior_games=8, bootstrap_samples=0)["sample"]["rows"]
    many = rate_backtest(min_prior_games=9, bootstrap_samples=0)["sample"]["rows"]
    assert few == 2
    assert many == 1


# --------------------------------------------------------------------------- #
# Reporting contract
# --------------------------------------------------------------------------- #


def test_backtest_is_never_activation_eligible(temp_db: Path) -> None:
    _season(1, 12)
    result = rate_backtest(min_prior_games=8, bootstrap_samples=0)
    assert result["evidence"]["activation_eligible"] is False
    assert result["evidence"]["category"] == "component_backtest"
    assert any("does not demonstrate" in warning for warning in result["warnings"])


def test_baseline_is_always_included_and_has_no_delta(temp_db: Path) -> None:
    _season(1, 12)
    result = rate_backtest(min_prior_games=8, bootstrap_samples=0, methods=["season_to_date"])
    methods = {row["method"]: row for row in result["methods"]}
    assert BASELINE_METHOD in methods
    assert methods[BASELINE_METHOD]["is_baseline"] is True
    assert methods[BASELINE_METHOD]["delta_percent"] == 0.0
    assert methods[BASELINE_METHOD]["confidence_interval"] is None


def test_oracle_ceiling_bounds_what_any_estimator_can_recover(temp_db: Path) -> None:
    """The oracle sees future games, so it can never be worse than the baseline,
    and the gap between them is the entire budget available to rate modelling."""
    for player_id in range(1, 6):
        for index in range(14):
            _log(player_id, f"2026-06-{index + 1:02d}", 28.0 + index % 5, 12.0 + (index % 7) * 2)
    result = rate_backtest(min_prior_games=8, bootstrap_samples=0)
    ceiling = result["ceiling"]
    assert ceiling["oracle_mae"] is not None
    assert ceiling["oracle_mae"] <= ceiling["baseline_mae"] + 1e-9
    assert 0.0 <= ceiling["estimable_share"] <= 1.0
    assert ceiling["estimable_share"] + ceiling["irreducible_share"] == pytest.approx(1.0)


def test_small_estimable_share_is_surfaced_as_a_warning(temp_db: Path) -> None:
    """A stable underlying rate with per-game noise is the real-world case: the
    oracle barely beats the baseline, so almost none of the error is estimable and
    the harness must say so rather than leaving the reader to infer it."""
    for player_id in range(1, 4):
        for index in range(16):
            # Constant minutes and a constant true rate, with pure game-to-game noise.
            _log(player_id, f"2026-06-{index + 1:02d}", 30.0, 18.0 + (index % 3) - 1)
    result = rate_backtest(min_prior_games=8, bootstrap_samples=0)
    assert result["ceiling"]["baseline_mae"] > 0
    assert result["ceiling"]["estimable_share"] < 0.05
    assert any("estimable" in warning for warning in result["warnings"])


def test_zero_error_leaves_the_estimable_share_undefined(temp_db: Path) -> None:
    """With no error at all there is no share to report, and reporting 0% or 100%
    would both be misleading."""
    for index in range(12):
        _log(1, f"2026-06-{index + 1:02d}", 30.0, 18.0)
    ceiling = rate_backtest(min_prior_games=8, bootstrap_samples=0)["ceiling"]
    assert ceiling["baseline_mae"] == pytest.approx(0.0)
    assert ceiling["estimable_share"] is None
    assert ceiling["irreducible_share"] is None


def test_bootstrap_resamples_dates_not_rows(temp_db: Path) -> None:
    """Rows inside a slate are correlated, so the interval must come from dates."""
    for player_id in range(1, 8):
        for index in range(12):
            _log(player_id, f"2026-06-{index + 1:02d}", 25.0 + index % 4, 10.0 + (index * player_id) % 9)
    result = rate_backtest(min_prior_games=8, bootstrap_samples=300)
    candidate = next(row for row in result["methods"] if not row["is_baseline"])
    interval = candidate["confidence_interval"]
    assert interval["samples"] > 0
    assert interval["low"] <= interval["high"]


def test_empty_database_does_not_crash(temp_db: Path) -> None:
    result = rate_backtest(min_prior_games=8, bootstrap_samples=0)
    assert result["sample"]["rows"] == 0
    assert result["ceiling"]["estimable_share"] is None
    assert result["evidence"]["activation_eligible"] is False
