from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from test_v073_conviction_evaluation import _context_warning_fixture, _ready_fixture


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v083.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    monkeypatch.setenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed")
    init_db()
    return db_path


def _operator_runs_count() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) FROM operator_step_runs").fetchone()[0])


def test_operator_slate_aggregates_current_board_without_domain_writes(temp_db: Path) -> None:
    _ready_fixture()
    before_runs = _operator_runs_count()
    with TestClient(app) as client:
        response = client.get("/api/operator/slate")
    assert response.status_code == 200
    payload = response.json()
    assert payload["board"]["ready_edges"] == 1
    assert payload["conviction_evaluation"]["clean_candidate_count"] == 1
    assert payload["watchlist"]["active"] == 0
    assert payload["quota"]["market_mode"] == "core"
    # The fixture slate tipped in the past, so v1.2 correctly refuses to recommend
    # workflow steps that can only apply to a live slate.
    assert payload["board_staleness"]["status"] == "slate_complete"
    assert payload["recommended_next_action"] in {
        "refresh_context",
        "dry_run_conviction_eval",
        "watch_clean_eval_candidates",
        "refresh_board_slate_complete",
        "restore_odds_quota",
    }
    assert _operator_runs_count() == before_runs


def test_operator_conviction_dry_run_does_not_create_watchlist_rows(temp_db: Path) -> None:
    _ready_fixture()
    with TestClient(app) as client:
        response = client.post(
            "/api/operator/run-step",
            json={"step": "dry_run_conviction_eval", "dry_run": True, "max_watch_count": 3},
        )
        watchlist = client.get("/api/watchlist").json()
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "success"
    assert payload["summary"]["coverage_summary"]["selected_candidates"] == 1
    assert payload["after"]["board"]["ready_edges"] == 1
    assert watchlist["summary"]["active"] == 0
    assert _operator_runs_count() == 1


def test_operator_major_refresh_requires_quota_confirmation(temp_db: Path) -> None:
    _ready_fixture()
    with TestClient(app) as client:
        response = client.post(
            "/api/operator/run-step",
            json={"step": "refresh_major_board", "dry_run": False, "confirm_spend_quota": False},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "skipped"
    assert payload["summary"]["reason"].startswith("confirm_spend_quota")
    assert payload["summary"]["estimate"]["market_mode"] == "core"


def test_operator_watch_clean_excludes_context_warning_candidates(temp_db: Path) -> None:
    _ready_fixture()
    _context_warning_fixture()
    with TestClient(app) as client:
        response = client.post(
            "/api/operator/run-step",
            json={"step": "watch_clean_eval_candidates", "dry_run": False, "max_watch_count": 3},
        )
        watchlist = client.get("/api/watchlist").json()
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["coverage_summary"]["context_review_candidates"] == 1
    assert payload["summary"]["created_count"] == 0
    assert watchlist["summary"]["active"] == 0


def test_operator_watch_selected_warning_candidate_requires_explicit_selection(temp_db: Path) -> None:
    _ready_fixture()
    _context_warning_fixture()
    with TestClient(app) as client:
        slate = client.get("/api/operator/slate").json()
        group_id = slate["conviction_evaluation"]["context_review_candidates"][0]["group_id"]
        response = client.post(
            "/api/operator/run-step",
            json={
                "step": "watch_selected_candidates",
                "dry_run": False,
                "max_watch_count": 3,
                "selected_group_ids": [group_id],
            },
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["created_count"] == 1
    assert payload["summary"]["items"][0]["at_watch_context"]["context_review"]["status"] == "warning"
