"""v1.2.2 - ESPN availability ingestion.

The pipeline this replaces failed silently for six weeks: it fetched a page that
renders client-side, stored 183KB of markup containing no player names, and
reported a warning nobody read while every projection ran on "assume available".

These tests pin the two properties that failure violated - a feed that produces
nothing usable must report failure, and an unrecognised name must never become a
new player - plus the temporal rule that makes the data safe to learn from.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.db import connect, init_db
from app.services import espn_injuries
from app.services.entity_matching import ensure_player
from app.services.espn_injuries import parse_espn_injuries, refresh_espn_injuries
from app.services.injuries import injuries_status, latest_availability, normalize_status


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "espn-availability-v122.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    monkeypatch.setenv("INJURY_SOURCE", "espn")
    init_db()
    return path


def _payload(entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    if entries is None:
        entries = [
            {
                "id": "1",
                "status": "Out",
                "date": "2026-07-28T21:27Z",
                "shortComment": "Paopao (leg) will be re-evaluated.",
                "athlete": {"id": "44334", "displayName": "Te-Hina Paopao"},
                "details": {"type": "Leg", "side": "Right", "returnDate": "2026-08-10"},
            },
            {
                "id": "2",
                "status": "Day-To-Day",
                "date": "2026-07-29T10:00Z",
                "shortComment": "Questionable with an ankle issue.",
                "athlete": {"id": "55555", "displayName": "Rotation Regular"},
                "details": {"type": "Ankle", "side": "Left", "returnDate": "2026-07-30"},
            },
        ]
    return {"timestamp": "2026-07-30T00:00Z", "injuries": [{"id": "9", "displayName": "Atlanta Dream", "injuries": entries}]}


class _FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._payload


class _FakeClient:
    payload: Any = None
    status_code: int = 200
    boom: Exception | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def __aenter__(self) -> "_FakeClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def get(self, *args: Any, **kwargs: Any) -> _FakeResponse:
        if _FakeClient.boom:
            raise _FakeClient.boom
        return _FakeResponse(_FakeClient.payload, _FakeClient.status_code)


@pytest.fixture()
def fake_feed(monkeypatch: pytest.MonkeyPatch):
    def configure(payload: Any = None, status_code: int = 200, boom: Exception | None = None) -> None:
        _FakeClient.payload = payload
        _FakeClient.status_code = status_code
        _FakeClient.boom = boom
        monkeypatch.setattr(espn_injuries.httpx, "AsyncClient", _FakeClient)

    yield configure
    _FakeClient.boom = None


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# Parsing and status mapping
# --------------------------------------------------------------------------- #


def test_day_to_day_maps_to_questionable() -> None:
    """ESPN's short-term designation carries the same meaning as questionable."""
    assert normalize_status("Day-To-Day") == "questionable"
    assert normalize_status("Out") == "out"
    assert normalize_status("Doubtful") == "doubtful"


def test_parse_flattens_teams_and_maps_statuses() -> None:
    rows, warnings = parse_espn_injuries(_payload())
    assert len(rows) == 2
    assert warnings == []
    assert {row["status"] for row in rows} == {"out", "questionable"}
    first = rows[0]
    assert first["espn_athlete_id"] == "44334"
    assert first["team_name"] == "Atlanta Dream"
    assert first["return_date"] == "2026-08-10"
    assert first["reported_at"] == "2026-07-28T21:27Z"


def test_unrecognised_status_vocabulary_is_reported() -> None:
    rows, warnings = parse_espn_injuries(
        _payload([{"id": "1", "status": "Suspended", "athlete": {"id": "1", "displayName": "X"}}])
    )
    assert len(rows) == 1
    assert any("does not recognise" in warning for warning in warnings)


def test_missing_injuries_array_is_reported_not_ignored() -> None:
    rows, warnings = parse_espn_injuries({"timestamp": "now"})
    assert rows == []
    assert any("shape may have changed" in warning for warning in warnings)


# --------------------------------------------------------------------------- #
# The pipeline must fail loudly
# --------------------------------------------------------------------------- #


def test_empty_feed_reports_failure_not_success(temp_db: Path, fake_feed) -> None:
    """A quiet 'no injuries today' is indistinguishable from a broken scraper."""
    fake_feed(payload={"injuries": []})
    result = _run(refresh_espn_injuries())
    assert result["status"] == "failed"
    assert result["statuses_inserted"] == 0
    assert any("do not assume the league is healthy" in warning for warning in result["warnings"])


def test_parsed_but_unmatched_feed_reports_failure(temp_db: Path, fake_feed) -> None:
    fake_feed(payload=_payload())
    result = _run(refresh_espn_injuries())
    assert result["entries_parsed"] == 2
    assert result["matched"] == 0
    assert result["status"] == "failed"
    assert any("matched none to known players" in warning for warning in result["warnings"])


def test_network_failure_reports_failure(temp_db: Path, fake_feed) -> None:
    fake_feed(boom=RuntimeError("connection reset"))
    result = _run(refresh_espn_injuries())
    assert result["status"] == "failed"
    assert any("connection reset" in warning for warning in result["warnings"])


def test_partial_match_reports_warning_and_names_the_gap(temp_db: Path, fake_feed) -> None:
    ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(payload=_payload())
    result = _run(refresh_espn_injuries())
    assert result["status"] == "warning"
    assert result["matched"] == 1
    assert [row["player_name"] for row in result["unmatched"]] == ["Rotation Regular"]
    assert any("Rotation Regular" in warning for warning in result["warnings"])


# --------------------------------------------------------------------------- #
# Identity safety
# --------------------------------------------------------------------------- #


def test_unmatched_rows_never_create_players(temp_db: Path, fake_feed) -> None:
    """A third-party feed must not be able to invent an entity in our database."""
    ensure_player("espn", "44334", "Te-Hina Paopao")
    with connect() as conn:
        before = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
    fake_feed(payload=_payload())
    _run(refresh_espn_injuries())
    with connect() as conn:
        after = conn.execute("SELECT COUNT(*) FROM players").fetchone()[0]
        invented = conn.execute("SELECT COUNT(*) FROM players WHERE name='Rotation Regular'").fetchone()[0]
    assert after == before
    assert invented == 0


def test_players_are_matched_by_espn_athlete_id(temp_db: Path, fake_feed) -> None:
    """Id matching survives a display-name change; name matching would not."""
    player_id = ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(
        payload=_payload(
            [
                {
                    "id": "1",
                    "status": "Out",
                    "date": "2026-07-28T21:27Z",
                    "athlete": {"id": "44334", "displayName": "T. Paopao-Different"},
                    "details": {},
                }
            ]
        )
    )
    result = _run(refresh_espn_injuries())
    assert result["matched"] == 1
    with connect() as conn:
        row = conn.execute(
            "SELECT player_id, status FROM player_status_snapshots WHERE source='espn'"
        ).fetchone()
    assert int(row["player_id"]) == player_id
    assert row["status"] == "out"


# --------------------------------------------------------------------------- #
# Temporal integrity
# --------------------------------------------------------------------------- #


def test_availability_is_not_visible_before_it_was_fetched(temp_db: Path, fake_feed) -> None:
    """The feed carries current state only, so a decision made earlier must not be
    able to claim it knew about an injury reported later."""
    player_id = ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(payload=_payload())
    _run(refresh_espn_injuries())

    now = latest_availability(player_id)
    assert now["player_status"] == "out"
    assert now["policy_default"] is False
    assert now["source"] == "espn"

    earlier = latest_availability(player_id, as_of="2026-07-01T00:00:00Z")
    assert earlier["player_status"] == "available"
    assert earlier["policy_default"] is True


def test_expected_return_date_does_not_expire_a_fresh_status(temp_db: Path, fake_feed) -> None:
    """Regression: returnDate is an expected return, not an expiry of what we know.

    Treating it as expires_at marked a status fetched seconds ago as stale whenever
    the expected return was imminent, dropping the player back to "assumed
    available" exactly when the injury mattered most.
    """
    player_id = ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(
        payload=_payload(
            [
                {
                    "id": "1",
                    "status": "Out",
                    "date": "2026-07-29T10:00Z",
                    "athlete": {"id": "44334", "displayName": "Te-Hina Paopao"},
                    # An expected return in the past must not invalidate the observation.
                    "details": {"type": "Leg", "returnDate": "2020-01-01"},
                }
            ]
        )
    )
    _run(refresh_espn_injuries())
    with connect() as conn:
        row = conn.execute("SELECT freshness_status, expires_at, note FROM player_status_snapshots WHERE source='espn'").fetchone()
    assert row["expires_at"] is None
    assert row["freshness_status"] == "fresh"
    assert "expected return 2020-01-01" in (row["note"] or "")
    assert latest_availability(player_id)["player_status"] == "out"


# --------------------------------------------------------------------------- #
# Health reporting
# --------------------------------------------------------------------------- #


def test_status_reports_never_run_before_any_fetch(temp_db: Path) -> None:
    status = injuries_status()
    assert status["health"] == "never_run"
    assert status["healthy"] is False
    assert any("never been fetched" in warning for warning in status["warnings"])


def test_status_reports_failing_after_a_broken_fetch(temp_db: Path, fake_feed) -> None:
    fake_feed(payload={"injuries": []})
    _run(refresh_espn_injuries())
    status = injuries_status()
    assert status["health"] == "failing"
    assert status["healthy"] is False
    assert status["warnings"]


def test_status_reports_healthy_and_surfaces_unmatched(temp_db: Path, fake_feed) -> None:
    ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(payload=_payload())
    _run(refresh_espn_injuries())
    status = injuries_status()
    assert status["health"] == "healthy"
    assert status["healthy"] is True
    assert status["freshStatusCount"] >= 1
    assert status["source"] == "espn"
    assert len(status["unmatched"]) == 1
    assert any("identity review" in warning for warning in status["warnings"])


def test_report_payload_records_what_was_seen(temp_db: Path, fake_feed) -> None:
    ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(payload=_payload())
    result = _run(refresh_espn_injuries())
    with connect() as conn:
        payload = json.loads(
            conn.execute("SELECT raw_payload_json FROM injury_reports WHERE id=?", (result["report_id"],)).fetchone()[0]
        )
    assert payload["entries_parsed"] == 2
    assert payload["matched"] == 1
    assert payload["status_counts"] == {"out": 1}
    assert payload["unmatched"]


# --------------------------------------------------------------------------- #
# Return signal: dropping off the report means the player is back
# --------------------------------------------------------------------------- #


def test_dropping_off_the_report_expires_the_absence(temp_db: Path, fake_feed) -> None:
    """The feed's silence about a player is the only signal that they returned.

    Nothing else ever retires an 'out' flag. Without this the absence is
    permanent: teammates keep getting minutes redistributed around a player who
    came back days ago, which is the error the absence model exists to remove,
    applied in reverse. Measured on live data before the fix - Kelsey Plum was
    flagged out on 08-03 and played on 08-04, and five of thirty-eight flagged
    players had already returned.
    """
    ensure_player("espn", "44334", "Te-Hina Paopao")
    ensure_player("espn", "55555", "Rotation Regular")

    fake_feed(payload=_payload())
    _run(refresh_espn_injuries())
    with connect() as conn:
        live = conn.execute(
            "SELECT COUNT(DISTINCT player_id) FROM player_status_snapshots "
            "WHERE source='espn' AND expired_at IS NULL AND status IN ('out','questionable')"
        ).fetchone()[0]
    assert live == 2

    # Paopao is still hurt; Rotation Regular has dropped off the report.
    fake_feed(
        payload=_payload(
            [
                {
                    "id": "1",
                    "status": "Out",
                    "date": "2026-08-02T21:27Z",
                    "athlete": {"id": "44334", "displayName": "Te-Hina Paopao"},
                    "details": {"type": "Leg", "side": "Right"},
                }
            ]
        )
    )
    result = _run(refresh_espn_injuries())

    assert result["statuses_expired"] >= 1
    with connect() as conn:
        still_out = [
            row["player_id"]
            for row in conn.execute(
                "SELECT DISTINCT player_id FROM player_status_snapshots "
                "WHERE source='espn' AND expired_at IS NULL AND status IN ('out','questionable')"
            ).fetchall()
        ]
    assert len(still_out) == 1


def test_a_dark_feed_never_clears_the_injury_list(temp_db: Path, fake_feed) -> None:
    """An empty or failed fetch must not be read as 'the whole league is healthy'.

    This is the dangerous direction of the same mechanism: silence from a broken
    feed looks identical to silence about a recovered player.
    """
    ensure_player("espn", "44334", "Te-Hina Paopao")
    fake_feed(payload=_payload())
    _run(refresh_espn_injuries())

    fake_feed(payload={"timestamp": "2026-08-05T00:00Z", "injuries": []})
    result = _run(refresh_espn_injuries())
    assert result["status"] == "failed"
    with connect() as conn:
        live = conn.execute(
            "SELECT COUNT(*) FROM player_status_snapshots "
            "WHERE source='espn' AND expired_at IS NULL AND status IN ('out','questionable')"
        ).fetchone()[0]
    assert live >= 1, "a dark feed cleared the injury list"
