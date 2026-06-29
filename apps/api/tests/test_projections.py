from app.services.projections import american_to_implied_probability, project_prop


def test_american_odds_probability() -> None:
    assert round(american_to_implied_probability(-110) or 0, 4) == 0.5238
    assert round(american_to_implied_probability(150) or 0, 4) == 0.4


def test_major_market_can_lean_or_play() -> None:
    projection = project_prop(
        {
            "prop_type": "player_points",
            "line_value": 18.5,
            "over_price": -140,
            "under_price": 120,
            "bookmaker": "Test Book",
        }
    )
    assert projection.side == "MORE"
    assert projection.label in {"LEAN", "PLAY"}
    assert projection.confidence >= 55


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

