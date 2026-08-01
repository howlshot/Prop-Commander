"""v1.2.4 - free game context and credit budgeting.

The Odds API charges per market per event, so spread and total are a third of
every T-60 capture. ESPN publishes both free in the pickcenter block of an
endpoint already used for box scores. Taking them there turns a 500-credit month
from roughly 83 game captures into 125, which is the difference between reaching
twenty independent T-60 dates and running out first.

Two things must not go wrong. The spread sign is home-relative and a flip would
silently invert every implied team total, so it is pinned here against ESPN's own
favourite flags. And the free relay must never be averaged together with the paid
feed, because it carries one book's number that would then be medianed against
that same book's real line.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.db import connect, init_db
from app.services import espn_game_odds
from app.services.credit_budget import (
    T60_GAME_CONTEXT_CREDITS,
    T60_PLAYER_MARKET_CREDITS,
    assess_spend,
    capture_cost_per_game,
    credit_budget_status,
)
from app.services.espn_game_odds import (
    _pickcenter_line,
    _resolve_target_game,
    refresh_espn_game_context,
)
from app.services.team_context import game_context


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "free-context-v124.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    init_db()
    return path


def _board_game(home: str = "Toronto Tempo", away: str = "Minnesota Lynx", date: str = "2026-07-31") -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
                VALUES ('the_odds_api',?, 'WNBA', ?, ?, ?, ?, 'scheduled')
                """,
                (f"board-{home}-{date}", f"{date}T23:00:00Z", date, home, away),
            ).lastrowid
        )


def _summary(spread: float | None, total: float | None) -> dict[str, Any]:
    return {"pickcenter": [{"provider": {"name": "DraftKings"}, "spread": spread, "overUnder": total}]}


def _scoreboard(home: str, away: str, date: str) -> dict[str, Any]:
    return {
        "events": [
            {
                "id": "1",
                "date": f"{date}T23:00:00Z",
                "competitions": [
                    {
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": home}},
                            {"homeAway": "away", "team": {"displayName": away}},
                        ]
                    }
                ],
            }
        ]
    }


class _FakeResponse:
    def __init__(self, payload: Any) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> Any:
        return self._payload


class _FakeClient:
    scoreboard: Any = None
    summary: Any = None
    boom: Exception | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def get(self, url: str, params: dict[str, Any] | None = None) -> _FakeResponse:
        if _FakeClient.boom:
            raise _FakeClient.boom
        if "scoreboard" in url:
            return _FakeResponse(_FakeClient.scoreboard)
        return _FakeResponse(_FakeClient.summary)


@pytest.fixture()
def fake_espn(monkeypatch: pytest.MonkeyPatch):
    def configure(scoreboard: Any, summary: Any = None, boom: Exception | None = None) -> None:
        _FakeClient.scoreboard = scoreboard
        _FakeClient.summary = summary
        _FakeClient.boom = boom
        monkeypatch.setattr(espn_game_odds.httpx, "AsyncClient", _FakeClient)

    yield configure
    _FakeClient.boom = None


# --------------------------------------------------------------------------- #
# Parsing and the spread sign
# --------------------------------------------------------------------------- #


def test_pickcenter_line_is_extracted() -> None:
    line = _pickcenter_line(_summary(-3.5, 174.5))
    assert line == {"provider": "DraftKings", "spread": -3.5, "total": 174.5}


def test_entries_without_any_numbers_are_skipped() -> None:
    payload = {"pickcenter": [{"provider": {"name": "X"}, "spread": None, "overUnder": None}, {"spread": -1.5}]}
    assert (_pickcenter_line(payload) or {}).get("spread") == -1.5


def test_no_line_published_returns_none() -> None:
    assert _pickcenter_line({"pickcenter": []}) is None


@pytest.mark.parametrize(
    "spread,expected_favourite",
    [
        # Verified against ESPN's own favourite flags and details strings:
        # spread=-3.5 with details 'CHI -3.5' where Chicago is home, and
        # spread=12.5 with details 'MIN -12.5' where Minnesota is away.
        (-3.5, "Toronto Tempo"),
        (12.5, "Minnesota Lynx"),
    ],
)
def test_spread_sign_is_home_relative(temp_db: Path, fake_espn, spread: float, expected_favourite: str) -> None:
    """A flipped sign would invert every implied team total silently."""
    game_id = _board_game()
    fake_espn(_scoreboard("Toronto Tempo", "Minnesota Lynx", "2026-07-31"), _summary(spread, 187.5))
    result = asyncio.run(refresh_espn_game_context(days_ahead=0))
    assert result["status"] == "success"
    context = game_context(game_id)
    assert context["spread_team"] == expected_favourite


def test_context_produces_implied_totals(temp_db: Path, fake_espn) -> None:
    game_id = _board_game()
    fake_espn(_scoreboard("Toronto Tempo", "Minnesota Lynx", "2026-07-31"), _summary(12.5, 187.5))
    asyncio.run(refresh_espn_game_context(days_ahead=0))
    context = game_context(game_id, player_team_name="Toronto Tempo")
    assert context["total"] == 187.5
    assert context["team_implied_total"] == pytest.approx(87.5)
    assert context["opponent_implied_total"] == pytest.approx(100.0)
    assert context["context_is_fallback"] is True


# --------------------------------------------------------------------------- #
# The free relay must never be mixed with the paid feed
# --------------------------------------------------------------------------- #


def test_trusted_rows_replace_the_free_fallback(temp_db: Path, fake_espn) -> None:
    """ESPN relays one book's number; averaging it with that book's real line
    would count the same source twice."""
    game_id = _board_game()
    fake_espn(_scoreboard("Toronto Tempo", "Minnesota Lynx", "2026-07-31"), _summary(12.5, 187.5))
    asyncio.run(refresh_espn_game_context(days_ahead=0))
    assert game_context(game_id)["context_source"] == "espn_pickcenter"

    with connect() as conn:
        # A genuinely different bookmaker: the ESPN fallback owns its own row, and
        # in a fresh database it would otherwise be id 1.
        trusted_book = int(
            conn.execute(
                "INSERT INTO bookmakers(source,bookmaker_key,title) VALUES ('the_odds_api','fanduel','FanDuel')"
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO game_odds_snapshots(game_id,bookmaker_id,market_key,outcome_name,point,ingested_at)
            VALUES (?,?,'totals','Over',171.5,CURRENT_TIMESTAMP)
            """,
            (game_id, trusted_book),
        )
    context = game_context(game_id)
    assert context["context_source"] == "the_odds_api"
    assert context["context_is_fallback"] is False
    assert context["total"] == 171.5


def test_board_games_are_preferred_over_espn_game_rows(temp_db: Path) -> None:
    """Projections key off the odds-feed game, so context must attach there."""
    board_id = _board_game()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(source,source_event_id,sport,commence_time,game_date,home_team,away_team,status)
            VALUES ('espn','espn-dup','WNBA','2026-07-31T23:00:00Z','2026-07-31','Toronto Tempo','Minnesota Lynx','scheduled')
            """
        )
    resolved = _resolve_target_game("Toronto Tempo", "Minnesota Lynx", "2026-07-31")
    assert resolved is not None
    assert int(resolved["id"]) == board_id


# --------------------------------------------------------------------------- #
# Loud failure
# --------------------------------------------------------------------------- #


def test_no_scheduled_games_reports_failure(temp_db: Path, fake_espn) -> None:
    fake_espn({"events": []})
    result = asyncio.run(refresh_espn_game_context(days_ahead=0))
    assert result["status"] == "failed"
    assert any("no scheduled games" in warning for warning in result["warnings"])


def test_unmatched_games_report_failure_and_name_them(temp_db: Path, fake_espn) -> None:
    fake_espn(_scoreboard("Nobody FC", "Nowhere United", "2026-07-31"), _summary(-1.5, 160.0))
    result = asyncio.run(refresh_espn_game_context(days_ahead=0))
    assert result["status"] == "failed"
    assert result["games_updated"] == 0
    assert any("none matched a stored board game" in warning for warning in result["warnings"])
    assert any("Nowhere United" in warning for warning in result["warnings"])


def test_network_failure_reports_failure(temp_db: Path, fake_espn) -> None:
    fake_espn({"events": []}, boom=RuntimeError("dns failure"))
    result = asyncio.run(refresh_espn_game_context(days_ahead=0))
    assert result["status"] == "failed"
    assert any("dns failure" in warning for warning in result["warnings"])


def test_saving_is_reported_in_credits(temp_db: Path, fake_espn) -> None:
    _board_game()
    fake_espn(_scoreboard("Toronto Tempo", "Minnesota Lynx", "2026-07-31"), _summary(12.5, 187.5))
    result = asyncio.run(refresh_espn_game_context(days_ahead=0))
    assert result["estimated_credits_saved"] == T60_GAME_CONTEXT_CREDITS
    assert result["rows_written"] == 4


# --------------------------------------------------------------------------- #
# Credit budget
# --------------------------------------------------------------------------- #


def test_free_game_context_lowers_the_cost_per_game() -> None:
    assert capture_cost_per_game(include_game_context=False) == T60_PLAYER_MARKET_CREDITS
    assert capture_cost_per_game(include_game_context=True) == T60_PLAYER_MARKET_CREDITS + T60_GAME_CONTEXT_CREDITS
    assert capture_cost_per_game(include_game_context=False) < capture_cost_per_game(include_game_context=True)


def _quota(monkeypatch: pytest.MonkeyPatch, remaining: int | None) -> None:
    import app.services.credit_budget as module

    monkeypatch.setattr(
        module,
        "odds_quota_state",
        lambda: {"remaining": remaining, "warnings": [], "exhausted": bool(remaining is not None and remaining <= 0)},
        raising=False,
    )
    from app.services import queries

    monkeypatch.setattr(
        queries,
        "odds_quota_state",
        lambda: {"remaining": remaining, "warnings": [], "exhausted": bool(remaining is not None and remaining <= 0)},
    )


def test_budget_posture_tracks_remaining_slates(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _quota(monkeypatch, 400)
    assert credit_budget_status()["posture"] == "healthy"
    _quota(monkeypatch, 60)
    assert credit_budget_status()["posture"] == "tight"
    _quota(monkeypatch, 16)
    assert credit_budget_status()["posture"] == "critical"
    _quota(monkeypatch, 0)
    exhausted = credit_budget_status()
    assert exhausted["posture"] == "exhausted"
    assert any("resets at the start of the next billing month" in warning for warning in exhausted["warnings"])


def test_discretionary_spend_is_declined_while_evidence_spend_is_allowed(
    temp_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Credits that could buy T-60 evidence should not go on a board browse."""
    _quota(monkeypatch, 40)
    discretionary = assess_spend(estimated_credits=16, sync_type="core", is_capture=False)
    evidence = assess_spend(estimated_credits=16, sync_type="game", is_capture=True)
    assert discretionary["allowed"] is False
    assert discretionary["is_evidence_spend"] is False
    assert evidence["allowed"] is True
    assert evidence["is_evidence_spend"] is True


def test_spend_larger_than_the_balance_is_declined(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _quota(monkeypatch, 10)
    assessment = assess_spend(estimated_credits=24, sync_type="game", is_capture=True)
    assert assessment["allowed"] is False
    assert any("only 10 remain" in warning for warning in assessment["warnings"])


def test_paid_game_context_points_at_the_free_alternative(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _quota(monkeypatch, 400)
    assessment = assess_spend(
        estimated_credits=24, sync_type="game", is_capture=True, include_game_context=True
    )
    assert assessment["allowed"] is True
    assert any("ESPN publishes spread and total for free" in warning for warning in assessment["warnings"])


# --------------------------------------------------------------------------- #
# Automated capture caps
# --------------------------------------------------------------------------- #


def _auto_env(monkeypatch: pytest.MonkeyPatch, *, remaining: int, used: int, today: int, dates: int) -> None:
    import app.services.credit_budget as budget_module
    from app.services import queries

    state = {"remaining": remaining, "used": used, "warnings": [], "exhausted": remaining <= 0}
    monkeypatch.setattr(queries, "odds_quota_state", lambda: state)
    monkeypatch.setattr(budget_module, "_credits_spent_today", lambda: today)
    monkeypatch.setattr(
        "app.services.evaluation_integrity.capture_readiness_status",
        lambda: {"learning_eligible_game_dates": dates},
    )


def test_automated_capture_is_allowed_when_every_limit_has_room(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.credit_budget import auto_capture_allowance

    _auto_env(monkeypatch, remaining=400, used=20, today=0, dates=0)
    assert auto_capture_allowance(estimated_credits=4)["allowed"] is True


def test_automated_capture_protects_the_manual_reserve(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unattended spending must never consume the credits kept back for manual use."""
    from app.services.credit_budget import AUTO_RESERVE, auto_capture_allowance

    _auto_env(monkeypatch, remaining=AUTO_RESERVE + 2, used=20, today=0, dates=0)
    result = auto_capture_allowance(estimated_credits=4)
    assert result["allowed"] is False
    assert any("reserve" in reason for reason in result["blocked_by"])


def test_automated_capture_respects_the_monthly_ceiling(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.credit_budget import AUTO_MONTHLY_CEILING, auto_capture_allowance

    _auto_env(monkeypatch, remaining=400, used=AUTO_MONTHLY_CEILING - 2, today=0, dates=0)
    result = auto_capture_allowance(estimated_credits=4)
    assert result["allowed"] is False
    assert any("Monthly" in reason for reason in result["blocked_by"])


def test_automated_capture_respects_the_daily_ceiling(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.credit_budget import AUTO_DAILY_CEILING, auto_capture_allowance

    _auto_env(monkeypatch, remaining=400, used=20, today=AUTO_DAILY_CEILING, dates=0)
    result = auto_capture_allowance(estimated_credits=4)
    assert result["allowed"] is False
    assert any("Daily" in reason for reason in result["blocked_by"])


def test_automated_capture_stops_once_the_sample_is_complete(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """There is nothing left to buy once the activation sample exists."""
    from app.services.credit_budget import AUTO_STOP_AT_GAME_DATES, auto_capture_allowance

    _auto_env(monkeypatch, remaining=400, used=20, today=0, dates=AUTO_STOP_AT_GAME_DATES)
    result = auto_capture_allowance(estimated_credits=4)
    assert result["allowed"] is False
    assert any("already collected" in reason for reason in result["blocked_by"])


def test_automated_capture_refuses_when_the_balance_is_unknown(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Spending blind is how the last allowance disappeared."""
    from app.services import queries
    import app.services.credit_budget as budget_module
    from app.services.credit_budget import auto_capture_allowance

    monkeypatch.setattr(queries, "odds_quota_state", lambda: {"remaining": None, "used": None, "warnings": []})
    monkeypatch.setattr(budget_module, "_credits_spent_today", lambda: 0)
    monkeypatch.setattr(
        "app.services.evaluation_integrity.capture_readiness_status",
        lambda: {"learning_eligible_game_dates": 0},
    )
    result = auto_capture_allowance(estimated_credits=4)
    assert result["allowed"] is False
    assert any("unknown" in reason for reason in result["blocked_by"])


def test_a_free_quota_check_never_becomes_the_board(temp_db: Path) -> None:
    """Regression: the quota probe writes a successful trusted-source sync run
    carrying no props. Selecting it as the latest board emptied the dashboard
    entirely - zero games, zero markets - while the real capture sat one row
    earlier."""
    from app.services.queries import latest_sync

    with connect() as conn:
        real = int(
            conn.execute(
                """
                INSERT INTO source_sync_runs(source,sync_type,status,requests_remaining)
                VALUES ('the_odds_api','today','success',400)
                """
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,requests_remaining)
            VALUES ('the_odds_api','quota_check','success',400)
            """
        )
    selected = latest_sync("the_odds_api", "success")
    assert selected is not None
    assert int(selected["id"]) == real
    assert selected["sync_type"] == "today"


def test_the_quota_check_is_still_the_source_of_the_balance(temp_db: Path) -> None:
    """Excluding it from board selection must not hide the reading it exists for."""
    from app.services.queries import odds_quota_state

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,requests_used,requests_remaining)
            VALUES ('the_odds_api','today','success',100,400)
            """
        )
        conn.execute(
            """
            INSERT INTO source_sync_runs(source,sync_type,status,requests_used,requests_remaining)
            VALUES ('the_odds_api','quota_check','success',104,396)
            """
        )
    assert odds_quota_state()["remaining"] == 396
