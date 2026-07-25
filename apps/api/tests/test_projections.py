from app.services.projections import american_to_implied_probability, project_prop


def test_american_odds_probability() -> None:
    assert round(american_to_implied_probability(-110) or 0, 4) == 0.5238
    assert round(american_to_implied_probability(150) or 0, 4) == 0.4


def test_market_only_fallback_cannot_create_an_independent_edge() -> None:
    projection = project_prop(
        {
            "prop_type": "player_points",
            "line_value": 18.5,
            "over_price": -140,
            "under_price": 120,
            "bookmaker": "Test Book",
        }
    )
    assert projection.side == "NONE"
    assert projection.label == "PASS"


def test_noisy_market_is_conservative() -> None:
    projection = project_prop(
        {
            "prop_type": "player_blocks",
            "line_value": 1.5,
            "over_price": -120,
            "under_price": 100,
            "bookmaker": "Test Book",
        }
    )
    assert projection.label in {"PASS", "LEAN"}
    assert projection.confidence < 65
