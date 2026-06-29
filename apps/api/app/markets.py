MAJOR_MARKETS = [
    "player_points",
    "player_rebounds",
    "player_assists",
    "player_threes",
    "player_points_rebounds_assists",
    "player_points_rebounds",
    "player_points_assists",
    "player_rebounds_assists",
    "player_fantasy_points",
]

SECONDARY_MARKETS = [
    "player_steals",
    "player_blocks",
    "player_blocks_steals",
    "player_turnovers",
    "player_field_goals",
    "player_frees_made",
    "player_frees_attempts",
    "player_double_double",
    "player_triple_double",
]

ALL_MARKETS = MAJOR_MARKETS + SECONDARY_MARKETS
NOISY_MARKETS = set(SECONDARY_MARKETS)


MARKET_LABELS = {
    "player_points": "Points",
    "player_rebounds": "Rebounds",
    "player_assists": "Assists",
    "player_threes": "Threes",
    "player_points_rebounds_assists": "PRA",
    "player_points_rebounds": "PR",
    "player_points_assists": "PA",
    "player_rebounds_assists": "RA",
    "player_fantasy_points": "Fantasy",
    "player_steals": "Steals",
    "player_blocks": "Blocks",
    "player_blocks_steals": "Stocks",
    "player_turnovers": "Turnovers",
    "player_field_goals": "Field Goals",
    "player_frees_made": "Free Throws Made",
    "player_frees_attempts": "Free Throws Attempted",
    "player_double_double": "Double-Double",
    "player_triple_double": "Triple-Double",
}
