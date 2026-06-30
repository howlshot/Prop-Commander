from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db
from app.services.conviction import conviction_for_evidence, data_quality_for_evidence
from app.services.market_vs_model import calculate_market_vs_model, market_probabilities
from app.services.model_quality import conviction_analytics


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v07.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _base_evidence() -> dict:
    return {
        "market": {
            "bookmaker": "Book",
            "prop_type": "player_points",
            "line_value": 18.5,
            "over_price": -110,
            "under_price": -110,
        },
        "projection": {
            "model_version": "player_history_v1",
            "projected_mean": 21.0,
            "fair_line": 21.0,
            "probability_more": 0.62,
            "probability_less": 0.38,
            "side": "MORE",
        },
        "minutes": {"projected": 32, "season_avg": 29, "last_5_avg": 33, "last_10_avg": 31},
        "rates": {"projected_per_min": 0.65, "season_per_min": 0.58, "last_5_per_min": 0.66, "last_10_per_min": 0.62},
        "recent_logs": [{"minutes": 34}, {"minutes": 33}, {"minutes": 31}, {"minutes": 30}, {"minutes": 29}],
        "match_provenance": {"matched": True, "match_confidence": 1.0, "verified": True, "logs_sample_size": 10},
        "availability": {"player_status": "available", "freshness_status": "fresh"},
        "teammate_context": {"notes": [], "out_teammates": [], "questionable_teammates": []},
        "opponent_context": {"notes": ["Opponent allows elevated points to this stat family."]},
        "game_context": {"spread": -3.5, "total": 162.5, "team_implied_total": 83},
        "readiness": {"status": "ready", "score": 100, "reasons": [], "actionable": True},
        "missing_data": [],
    }


def test_market_probabilities_no_vig_and_partial() -> None:
    complete = market_probabilities(-110, -110)
    assert complete["market_quality"] == "complete"
    assert complete["no_vig_over_probability"] == pytest.approx(0.5)
    partial = market_probabilities(-120, None)
    assert partial["market_quality"] == "partial"
    assert partial["no_vig_over_probability"] == pytest.approx(0.5455, abs=0.0001)
    missing = market_probabilities(None, None)
    assert missing["market_quality"] == "unavailable"


def test_market_vs_model_more_and_less_edges() -> None:
    more = calculate_market_vs_model(
        {"prop_type": "player_points", "line_value": 18.5, "over_price": -110, "under_price": -110},
        {"projected_mean": 21.0, "probability_more": 0.62, "probability_less": 0.38, "side": "MORE"},
    )
    assert more["model_side"] == "MORE"
    assert more["raw_probability_edge"] == pytest.approx(0.12)
    assert more["line_edge"] == pytest.approx(2.5)
    less = calculate_market_vs_model(
        {"prop_type": "player_assists", "line_value": 6.5, "over_price": -105, "under_price": -115},
        {"projected_mean": 5.4, "probability_more": 0.41, "probability_less": 0.59, "side": "LESS"},
    )
    assert less["model_side"] == "LESS"
    assert less["line_edge"] == pytest.approx(1.1)


def test_data_quality_caps_unknown_and_unavailable() -> None:
    evidence = _base_evidence()
    evidence["availability"] = {"player_status": "unknown", "freshness_status": "missing"}
    quality = data_quality_for_evidence(evidence)
    assert "unknown_availability" in quality["caps"]
    evidence["availability"] = {"player_status": "out", "freshness_status": "fresh"}
    quality = data_quality_for_evidence(evidence)
    assert quality["label"] == "blocked"
    assert "unavailable" in quality["caps"]


def test_conviction_clean_play_and_caps() -> None:
    clean = conviction_for_evidence(_base_evidence())
    assert clean["conviction"]["label"] in {"play", "strong_play", "lean"}
    assert clean["market_vs_model"]["edge_strength"] in {"strong", "moderate"}

    capped = _base_evidence()
    capped["match_provenance"] = {"matched": True, "match_confidence": 0.7, "logs_sample_size": 10}
    capped_result = conviction_for_evidence(capped)
    assert capped_result["conviction"]["label"] == "needs_review"

    unavailable = _base_evidence()
    unavailable["availability"] = {"player_status": "inactive", "freshness_status": "fresh"}
    unavailable_result = conviction_for_evidence(unavailable)
    assert unavailable_result["conviction"]["label"] == "unavailable"


def test_conviction_snapshot_storage_and_analytics(temp_db: Path) -> None:
    with connect() as conn:
        player_id = conn.execute("INSERT INTO players(name) VALUES ('Snapshot Player')").lastrowid
        game_id = conn.execute(
            "INSERT INTO games(source, source_event_id, home_team, away_team) VALUES ('the_odds_api', 'g1', 'A', 'B')"
        ).lastrowid
        prop_id = conn.execute(
            """
            INSERT INTO player_prop_snapshots(source, bookmaker, game_id, player_id, prop_type, market_key, line_value, over_price, under_price)
            VALUES ('the_odds_api', 'Book', ?, ?, 'player_points', 'player_points', 18.5, -110, -110)
            """,
            (game_id, player_id),
        ).lastrowid
        projection_id = conn.execute(
            """
            INSERT INTO prop_projections(prop_snapshot_id, model_version, projected_mean, prob_over, prob_under, confidence, inputs_hash)
            VALUES (?, 'player_history_v1', 21, 0.62, 0.38, 70, 'h')
            """,
            (prop_id,),
        ).lastrowid
        recommendation_id = conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test edge')",
            (projection_id,),
        ).lastrowid
    conviction_for_evidence(_base_evidence(), prop_snapshot_id=prop_id, projection_id=projection_id, recommendation_id=recommendation_id, store=True)
    analytics = conviction_analytics()
    assert analytics["summary"]["with_conviction"] == 1
    assert analytics["by_conviction_label"]
