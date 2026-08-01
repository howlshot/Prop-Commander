"""v1.2.3 - absence-aware minutes.

Minutes are the binding constraint: an oracle given each player's true rate but
today's minutes forecast still loses to the market. Minutes move most when a
rotation player is out, and until availability ingestion worked that was
invisible to every projection.

These tests pin the adjustment's shape (it redistributes a real quantity and
cannot invent minutes), its time-safety (an injury is invisible before it was
fetched), and the property that matters most for the shadow: v3.6 must not apply
the effect twice by keeping v3's mean-level bump alongside its own minutes bump.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.entity_matching import ensure_player
from app.services.injuries import upsert_status_snapshot
from app.services.minutes_absence import (
    MAX_ABSENCE_MINUTES_GAIN,
    absence_minutes_delta,
    minutes_absence_backtest,
    player_baseline_minutes,
    team_absence_context,
)
from app.services.projections import project_prop, project_prop_v3_6


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "minutes-absence-v123.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    init_db()
    _GAMES.clear()
    return path


_TEAM_ID = 1
_GAMES: dict[str, int] = {}


def _team() -> int:
    with connect() as conn:
        row = conn.execute("SELECT id FROM teams WHERE name='Test Team'").fetchone()
        if row:
            return int(row["id"])
        return int(
            conn.execute(
                "INSERT INTO teams(source, name, normalized_name, sport) VALUES ('espn','Test Team','test team','WNBA')"
            ).lastrowid
        )


def _game(date: str) -> int:
    if date not in _GAMES:
        with connect() as conn:
            _GAMES[date] = int(
                conn.execute(
                    """
                    INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                    VALUES ('espn',?,?,?,?, 'Test Team','Other','final')
                    """,
                    (f"g-{date}", "WNBA", f"{date}T23:00:00Z", date),
                ).lastrowid
            )
    return _GAMES[date]


def _log(player_id: int, date: str, minutes: float, team_id: int) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(player_id,game_id,source_game_id,game_date,minutes,points,team_id)
            VALUES (?,?,?,?,?,?,?)
            """,
            (player_id, _game(date), f"s-{player_id}-{date}", date, minutes, minutes * 0.5, team_id),
        )


def _roster(size: int = 8, games: int = 10, minutes: float = 25.0) -> tuple[int, list[int]]:
    _GAMES.clear()
    team_id = _team()
    players = [ensure_player("espn", f"p{index}", f"Player {index}", team_id=team_id) for index in range(size)]
    for index in range(games):
        for player_id in players:
            _log(player_id, f"2026-06-{index + 1:02d}", minutes, team_id)
    return team_id, players


# --------------------------------------------------------------------------- #
# Adjustment shape
# --------------------------------------------------------------------------- #


def test_no_absences_means_no_adjustment() -> None:
    assert absence_minutes_delta(player_baseline=30, absent_baseline_total=0, available_baseline_total=150) == 0.0


def test_adjustment_scales_with_the_players_own_share() -> None:
    """A heavy-minute player absorbs more of the freed minutes than a fringe one."""
    heavy = absence_minutes_delta(player_baseline=34, absent_baseline_total=30, available_baseline_total=150)
    light = absence_minutes_delta(player_baseline=16, absent_baseline_total=30, available_baseline_total=150)
    assert heavy > light > 0


def test_adjustment_scales_with_who_is_missing_not_just_how_many() -> None:
    starter_out = absence_minutes_delta(player_baseline=30, absent_baseline_total=34, available_baseline_total=150)
    bench_out = absence_minutes_delta(player_baseline=30, absent_baseline_total=16, available_baseline_total=150)
    assert starter_out > bench_out


def test_adjustment_is_capped() -> None:
    """Without a cap a thin rotation with several players out produces impossible minutes."""
    delta = absence_minutes_delta(player_baseline=38, absent_baseline_total=200, available_baseline_total=60)
    assert delta == MAX_ABSENCE_MINUTES_GAIN


# --------------------------------------------------------------------------- #
# Live context
# --------------------------------------------------------------------------- #


def test_absent_rotation_teammate_produces_a_positive_delta(temp_db: Path) -> None:
    team_id, players = _roster()
    upsert_status_snapshot(
        player_name="Player 1", status="out", source="espn", player_id=players[1], allow_create=False
    )
    context = team_absence_context(players[0], _game("2026-06-10"))
    assert context["active"] is True
    assert context["absent_count"] == 1
    assert context["minutes_delta"] > 0
    assert context["absent_baseline_total"] == pytest.approx(25.0, abs=0.5)


def test_policy_default_availability_is_not_treated_as_absence(temp_db: Path) -> None:
    """Assuming a player is available must never look like knowing they are out."""
    team_id, players = _roster()
    context = team_absence_context(players[0], _game("2026-06-10"))
    assert context["absent_count"] == 0
    assert context["minutes_delta"] == 0.0
    assert context["active"] is False


def test_absence_is_invisible_before_it_was_fetched(temp_db: Path) -> None:
    """The feed carries current state only, so an as-of query must not see it."""
    team_id, players = _roster()
    upsert_status_snapshot(
        player_name="Player 1",
        status="out",
        source="espn",
        player_id=players[1],
        allow_create=False,
        fetched_at="2026-06-20T00:00:00Z",
    )
    later = team_absence_context(players[0], _game("2026-06-10"), as_of="2026-06-25T00:00:00Z")
    assert later["absent_count"] == 1

    earlier = team_absence_context(players[0], _game("2026-06-10"), as_of="2026-06-15T00:00:00Z")
    assert earlier["absent_count"] == 0
    assert earlier["minutes_delta"] == 0.0


def test_low_minute_players_are_outside_the_tracked_rotation(temp_db: Path) -> None:
    """A fringe player's absence should not move a starter's minutes."""
    team_id, players = _roster()
    fringe = ensure_player("espn", "fringe", "Fringe Player", team_id=team_id)
    for index in range(10):
        _log(fringe, f"2026-06-{index + 1:02d}", 6.0, team_id)
    upsert_status_snapshot(
        player_name="Fringe Player", status="out", source="espn", player_id=fringe, allow_create=False
    )
    context = team_absence_context(players[0], _game("2026-06-10"))
    assert context["absent_count"] == 0


def test_baseline_needs_enough_games(temp_db: Path) -> None:
    team_id = _team()
    player_id = ensure_player("espn", "sparse", "Sparse Player", team_id=team_id)
    _log(player_id, "2026-06-01", 30.0, team_id)
    assert player_baseline_minutes(player_id) is None


# --------------------------------------------------------------------------- #
# Backtest
# --------------------------------------------------------------------------- #


def test_backtest_is_never_activation_eligible(temp_db: Path) -> None:
    _roster()
    result = minutes_absence_backtest(bootstrap_samples=0)
    assert result["evidence"]["activation_eligible"] is False
    assert result["evidence"]["category"] == "component_backtest"
    assert any("do not demonstrate" in warning for warning in result["warnings"])


def test_backtest_reports_insufficient_dates_rather_than_a_number(temp_db: Path) -> None:
    _roster(games=5)
    result = minutes_absence_backtest(warmup_dates=12, bootstrap_samples=0)
    assert result["delta_percent"] is None
    assert any("Not enough game dates" in warning for warning in result["warnings"])


# --------------------------------------------------------------------------- #
# Shadow model wiring
# --------------------------------------------------------------------------- #


def _snapshot(player_id: int, game_id: int, date: str) -> dict:
    return {
        "id": 1,
        "player_id": player_id,
        "game_id": game_id,
        "prop_type": "player_points",
        "line_value": 12.5,
        "over_price": -110,
        "under_price": -110,
        "bookmaker": "FanDuel",
        "source": "the_odds_api",
        "ingested_at": f"{date}T18:00:00Z",
        "source_updated_at": f"{date}T18:00:00Z",
        "home_team": "Test Team",
        "away_team": "Other",
        "commence_time": f"{date}T23:00:00Z",
        "game_date": date,
    }


def test_v3_6_raises_minutes_when_a_teammate_is_out(temp_db: Path) -> None:
    team_id, players = _roster(games=12)
    upsert_status_snapshot(
        player_name="Player 1",
        status="out",
        source="espn",
        player_id=players[1],
        allow_create=False,
        fetched_at="2026-06-12T12:00:00Z",
    )
    game_id = _game("2026-06-12")
    snapshot = _snapshot(players[0], game_id, "2026-06-12")
    context = {"projection_provenance": {"as_of": "2026-06-12T18:00:00Z", "feature_cutoff": "2026-06-12T18:00:00Z"}}
    base = project_prop(snapshot, context=context)
    shadow = project_prop_v3_6(snapshot, context=context)
    assert base is not None and shadow is not None
    assert shadow.projected_minutes > base.projected_minutes
    absence = (shadow.evidence or {}).get("minutes_absence") or {}
    assert absence["active"] is True
    assert absence["minutes_after"] > absence["minutes_before"]


def test_v3_6_does_not_apply_the_mean_bump_as_well(temp_db: Path) -> None:
    """The effect belongs in one place. Keeping v3's mean bump would double count."""
    team_id, players = _roster(games=12)
    upsert_status_snapshot(
        player_name="Player 1",
        status="out",
        source="espn",
        player_id=players[1],
        allow_create=False,
        fetched_at="2026-06-12T12:00:00Z",
    )
    game_id = _game("2026-06-12")
    snapshot = _snapshot(players[0], game_id, "2026-06-12")
    context = {
        "teammate_context": {"out_teammates": [{"player_id": players[1], "player_name": "Player 1"}]},
        "projection_provenance": {"as_of": "2026-06-12T18:00:00Z", "feature_cutoff": "2026-06-12T18:00:00Z"},
    }
    base = project_prop(snapshot, context=context)
    shadow = project_prop_v3_6(snapshot, context=context)
    base_types = {row.get("type") for row in (base.evidence or {}).get("mean_adjustments") or []}
    shadow_types = {row.get("type") for row in (shadow.evidence or {}).get("mean_adjustments") or []}
    assert "teammate_out" in base_types
    assert "teammate_out" not in shadow_types


def test_production_v3_is_unchanged_without_absences(temp_db: Path) -> None:
    """Regression guard: the shadow must not perturb production behaviour."""
    team_id, players = _roster(games=12)
    game_id = _game("2026-06-12")
    snapshot = _snapshot(players[0], game_id, "2026-06-12")
    context = {"projection_provenance": {"as_of": "2026-06-12T18:00:00Z", "feature_cutoff": "2026-06-12T18:00:00Z"}}
    base = project_prop(snapshot, context=context)
    shadow = project_prop_v3_6(snapshot, context=context)
    assert base.projected_minutes == shadow.projected_minutes
    assert base.projected_mean == shadow.projected_mean


def test_a_long_term_absence_is_already_priced_into_the_baseline(temp_db: Path) -> None:
    """A teammate out for weeks contributes nothing further.

    Everyone's recent minutes already reflect playing without them, so counting
    the absence again would add minutes the projection has already absorbed. This
    is what made the naive version of the adjustment fail validation.
    """
    team_id, players = _roster(games=12)
    long_gone = ensure_player("espn", "gone", "Long Gone", team_id=team_id)
    # Played early, then vanished well before the baseline window.
    for index in range(3):
        _log(long_gone, f"2026-06-{index + 1:02d}", 30.0, team_id)
    upsert_status_snapshot(
        player_name="Long Gone", status="out", source="espn", player_id=long_gone, allow_create=False
    )
    context = team_absence_context(players[0], _game("2026-06-12"))
    counted = sum(row.get("counted_minutes", 0.0) for row in context["absent"])
    assert context["minutes_delta"] == pytest.approx(0.0, abs=0.2)
    assert counted == pytest.approx(0.0, abs=0.5)


def test_a_regular_starter_going_out_does_move_minutes(temp_db: Path) -> None:
    """The contrast case: someone present throughout the baseline counts fully."""
    team_id, players = _roster(games=12)
    upsert_status_snapshot(
        player_name="Player 1", status="out", source="espn", player_id=players[1], allow_create=False
    )
    context = team_absence_context(players[0], _game("2026-06-12"))
    assert context["active"] is True
    assert context["absent"][0]["presence_share"] == pytest.approx(1.0)
    assert context["minutes_delta"] > 0


def test_an_injured_starter_stays_in_the_tracked_rotation(temp_db: Path) -> None:
    """Missing games through injury must not drop a starter out of the rotation:
    that would hide exactly the absences that matter most."""
    from app.services.minutes_absence import _team_roster_baselines

    team_id, players = _roster(games=20)
    injured = ensure_player("espn", "injured-starter", "Injured Starter", team_id=team_id)
    # Heavy minutes, but only 6 games because they got hurt.
    for index in range(6):
        _log(injured, f"2026-06-{index + 1:02d}", 30.0, team_id)
    baselines = _team_roster_baselines(team_id, None)
    assert injured in baselines
