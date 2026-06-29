from __future__ import annotations

CORE_STATS = [
    "points",
    "rebounds",
    "offensive_rebounds",
    "defensive_rebounds",
    "assists",
    "steals",
    "blocks",
    "turnovers",
    "personal_fouls",
    "field_goals_made",
    "field_goals_attempted",
    "three_pointers_made",
    "three_pointers_attempted",
    "free_throws_made",
    "free_throws_attempted",
]

FANTASY_SCORING = {
    "points": 1.0,
    "rebounds": 1.2,
    "assists": 1.5,
    "steals": 3.0,
    "blocks": 3.0,
    "turnovers": -1.0,
}

FANTASY_SCORING_NOTE = "PTS + 1.2*REB + 1.5*AST + 3*STL + 3*BLK - TOV; no bonuses in v0.2."


def safe_float(value: object, default: float = 0.0) -> float:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text == "--":
        return default
    try:
        return float(text.replace("+", ""))
    except ValueError:
        return default


def parse_made_attempted(value: object) -> tuple[int, int]:
    text = str(value or "").strip()
    if "-" not in text:
        return 0, 0
    made, attempted = text.split("-", 1)
    return int(safe_float(made)), int(safe_float(attempted))


def stat_value(log: dict, stat_key: str) -> float:
    points = safe_float(log.get("points"))
    rebounds = safe_float(log.get("rebounds"))
    assists = safe_float(log.get("assists"))
    steals = safe_float(log.get("steals"))
    blocks = safe_float(log.get("blocks"))
    turnovers = safe_float(log.get("turnovers"))

    if stat_key == "pra":
        return points + rebounds + assists
    if stat_key == "pr":
        return points + rebounds
    if stat_key == "pa":
        return points + assists
    if stat_key == "ra":
        return rebounds + assists
    if stat_key == "stocks":
        return steals + blocks
    if stat_key == "fantasy_points":
        return (
            points * FANTASY_SCORING["points"]
            + rebounds * FANTASY_SCORING["rebounds"]
            + assists * FANTASY_SCORING["assists"]
            + steals * FANTASY_SCORING["steals"]
            + blocks * FANTASY_SCORING["blocks"]
            + turnovers * FANTASY_SCORING["turnovers"]
        )
    if stat_key == "double_double":
        categories = [points, rebounds, assists, steals, blocks]
        return 1.0 if sum(1 for value in categories if value >= 10) >= 2 else 0.0
    if stat_key == "triple_double":
        categories = [points, rebounds, assists, steals, blocks]
        return 1.0 if sum(1 for value in categories if value >= 10) >= 3 else 0.0
    return safe_float(log.get(stat_key))


def prop_type_to_stat_key(prop_type: str) -> str:
    return {
        "player_points": "points",
        "player_rebounds": "rebounds",
        "player_assists": "assists",
        "player_threes": "three_pointers_made",
        "player_points_rebounds_assists": "pra",
        "player_points_rebounds": "pr",
        "player_points_assists": "pa",
        "player_rebounds_assists": "ra",
        "player_steals": "steals",
        "player_blocks": "blocks",
        "player_blocks_steals": "stocks",
        "player_turnovers": "turnovers",
        "player_field_goals": "field_goals_made",
        "player_field_goals_attempted": "field_goals_attempted",
        "player_frees_made": "free_throws_made",
        "player_frees_attempts": "free_throws_attempted",
        "player_fantasy_points": "fantasy_points",
        "player_double_double": "double_double",
        "player_triple_double": "triple_double",
    }.get(prop_type, prop_type)


def is_noisy_stat(stat_key: str) -> bool:
    return stat_key in {"steals", "blocks", "stocks", "turnovers", "double_double", "triple_double"}

