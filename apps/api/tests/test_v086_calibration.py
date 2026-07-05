from __future__ import annotations

from app.services.calibration import calibrate_recommendation


def _projection(**overrides):
    base = {
        "recommendation": "PLAY",
        "recommended_side": "MORE",
        "confidence": 88,
        "probability_more": 0.63,
        "probability_less": 0.37,
        "model_version": "player_history_v1",
        "missing_data": [],
    }
    base.update(overrides)
    return base


def test_policy_default_availability_caps_confidence_without_blocking() -> None:
    result = calibrate_recommendation(
        projection=_projection(),
        prop_type="player_assists",
        availability={"player_status": "available", "freshness_status": "policy_default", "source": "availability_default_policy"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert result["calibrated_label"] == "PLAY"
    assert result["calibrated_confidence"] == 78
    assert result["changed"] is True
    assert any("assumed by policy" in cap["reason"] for cap in result["caps"])


def test_hermes_role_context_downgrades_points_family_less() -> None:
    result = calibrate_recommendation(
        projection=_projection(recommended_side="LESS", probability_more=0.25, probability_less=0.75),
        prop_type="player_points",
        availability={"player_status": "available", "freshness_status": "policy_default", "source": "availability_default_policy"},
        context_review={"warning_count": 1, "hermes_role_note_count": 1},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert result["calibrated_label"] in {"LEAN", "PASS"}
    assert result["calibrated_confidence"] <= 72
    assert result["downgraded"] is True
    assert any("Context warnings prevent fragile markets" in reason for reason in result["reasons"])


def test_points_market_requires_stronger_play_probability() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.575, probability_less=0.425),
        prop_type="player_points",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert result["calibrated_label"] == "LEAN"
    assert result["play_threshold"]["probability"] == 0.64
    assert result["downgraded"] is True


def test_clean_points_can_remain_play_with_strong_edge_and_policy_default() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.67, probability_less=0.33, confidence=88),
        prop_type="player_points",
        availability={"player_status": "available", "freshness_status": "policy_default", "source": "availability_default_policy"},
        match={"matched": True, "logs_sample_size": 12},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "favorable"},
    )
    assert result["calibrated_label"] == "PLAY"
    assert result["calibrated_confidence"] == 78
    assert any("assumed by policy" in cap["reason"] for cap in result["caps"])


def test_clean_rebounds_can_remain_play_with_strong_edge() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.65, probability_less=0.35, confidence=83),
        prop_type="player_rebounds",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 12},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert result["calibrated_label"] == "PLAY"
    assert result["play_threshold"]["probability"] == 0.62


def test_assists_can_remain_play_with_clean_context() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.59, probability_less=0.41, confidence=84),
        prop_type="player_assists",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "favorable"},
    )
    assert result["version"] == "calibration_guardrails_v2"
    assert result["market_family"] == "assists"
    assert result["calibrated_label"] == "PLAY"


def test_fragile_combo_requires_extra_stability_buffer() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.66, probability_less=0.34, confidence=88),
        prop_type="player_points_rebounds_assists",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert result["market_family"] == "points_combo"
    assert result["fragile_market"] is True
    assert result["calibrated_label"] == "LEAN"
    assert any("stability buffer" in reason for reason in result["reasons"])


def test_threes_require_high_probability_threshold() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.67, probability_less=0.33, confidence=88),
        prop_type="player_threes",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 12},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "favorable"},
    )
    assert result["calibrated_label"] == "LEAN"
    assert result["play_threshold"]["probability"] == 0.70


def test_missing_matchup_context_caps_confidence_without_eliminating_strong_play() -> None:
    result = calibrate_recommendation(
        projection=_projection(probability_more=0.66, probability_less=0.34, confidence=88),
        prop_type="player_assists",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 12},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "unknown", "warnings": ["role sample too small"]},
    )
    assert result["calibrated_label"] == "PLAY"
    assert result["calibrated_confidence"] == 80
    assert any("Role matchup context is incomplete" in cap["reason"] for cap in result["caps"])


def test_calibration_is_idempotent_from_stored_raw_values() -> None:
    first = calibrate_recommendation(
        projection=_projection(probability_more=0.575, probability_less=0.425),
        prop_type="player_points",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    second = calibrate_recommendation(
        projection={
            "recommendation": first["calibrated_label"],
            "recommended_side": first["calibrated_side"],
            "confidence": first["calibrated_confidence"],
            "probability_more": 0.575,
            "probability_less": 0.425,
            "calibration": first,
        },
        prop_type="player_points",
        availability={"player_status": "available", "freshness_status": "fresh", "source": "manual"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert second["original_label"] == first["original_label"]
    assert second["original_confidence"] == first["original_confidence"]
    assert second["calibrated_label"] == first["calibrated_label"]
    assert second["calibrated_confidence"] == first["calibrated_confidence"]


def test_85_confidence_requires_clean_context() -> None:
    result = calibrate_recommendation(
        projection=_projection(confidence=88, probability_more=0.70, probability_less=0.30),
        prop_type="player_rebounds",
        availability={"player_status": "available", "freshness_status": "policy_default", "source": "availability_default_policy"},
        match={"matched": True, "logs_sample_size": 10},
        game_context={"spread": -2.5, "total": 160.5},
        role_matchup_context={"rating": "neutral"},
    )
    assert result["calibrated_confidence"] < 85
