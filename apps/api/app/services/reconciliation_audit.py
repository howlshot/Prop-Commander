from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import normalize_name

TEAM_ALIASES = {
    "atl": "atlanta dream",
    "aces": "las vegas aces",
    "lv": "las vegas aces",
    "lva": "las vegas aces",
    "las vegas": "las vegas aces",
    "liberty": "new york liberty",
    "ny": "new york liberty",
    "nyl": "new york liberty",
    "new york": "new york liberty",
    "dream": "atlanta dream",
    "atlanta": "atlanta dream",
    "dal": "dallas wings",
    "wings": "dallas wings",
    "dallas": "dallas wings",
    "sea": "seattle storm",
    "storm": "seattle storm",
    "seattle": "seattle storm",
    "phx": "phoenix mercury",
    "pho": "phoenix mercury",
    "mercury": "phoenix mercury",
    "phoenix": "phoenix mercury",
    "con": "connecticut sun",
    "conn": "connecticut sun",
    "sun": "connecticut sun",
    "connecticut": "connecticut sun",
    "chi": "chicago sky",
    "sky": "chicago sky",
    "chicago": "chicago sky",
    "min": "minnesota lynx",
    "lynx": "minnesota lynx",
    "minnesota": "minnesota lynx",
    "la": "los angeles sparks",
    "los angeles": "los angeles sparks",
    "sparks": "los angeles sparks",
    "was": "washington mystics",
    "washington": "washington mystics",
    "mystics": "washington mystics",
    "ind": "indiana fever",
    "indiana": "indiana fever",
    "fever": "indiana fever",
    "gs": "golden state valkyries",
    "gsw": "golden state valkyries",
    "golden state": "golden state valkyries",
    "valkyries": "golden state valkyries",
    "tor": "toronto tempo",
    "toronto": "toronto tempo",
    "tempo": "toronto tempo",
    "por": "portland fire",
    "portland": "portland fire",
    "fire": "portland fire",
}


def _date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return str(value)[:10]


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _team(value: str | None) -> str:
    key = normalize_name(value)
    return TEAM_ALIASES.get(key, key)


def _date_distance_days(left: str | None, right: str | None) -> int | None:
    left_date = _date(left)
    right_date = _date(right)
    if not left_date or not right_date:
        return None
    try:
        return abs((datetime.fromisoformat(left_date).date() - datetime.fromisoformat(right_date).date()).days)
    except ValueError:
        return 0 if left_date == right_date else None


def _time_distance_minutes(left: str | None, right: str | None) -> int | None:
    left_time = _time(left)
    right_time = _time(right)
    if not left_time or not right_time:
        return None
    return int(abs((left_time - right_time).total_seconds()) / 60)


def score_candidate(odds_game: dict[str, Any], espn_game: dict[str, Any]) -> dict[str, Any] | None:
    odds_home, odds_away = _team(odds_game.get("home_team")), _team(odds_game.get("away_team"))
    espn_home, espn_away = _team(espn_game.get("home_team")), _team(espn_game.get("away_team"))
    failure_reasons: list[str] = []
    match_reasons: list[str] = []
    if not all([odds_home, odds_away, espn_home, espn_away]):
        failure_reasons.append("missing_team_name")
        return None
    odds_date_source = odds_game.get("game_date") or odds_game.get("commence_time")
    espn_date_source = espn_game.get("game_date") or espn_game.get("commence_time")
    date_distance = _date_distance_days(odds_date_source, espn_date_source)
    time_distance = _time_distance_minutes(odds_game.get("commence_time"), espn_game.get("commence_time"))
    same_date = date_distance == 0
    near_date = date_distance is not None and date_distance <= 1
    reverse = odds_home == espn_away and odds_away == espn_home
    exact = odds_home == espn_home and odds_away == espn_away
    if exact:
        match_reasons.append("both_teams_match")
    elif reverse:
        match_reasons.append("both_teams_match_reversed_home_away")
    else:
        failure_reasons.append("teams_do_not_match")
        return None
    if same_date:
        match_reasons.append("same_game_date")
    elif near_date:
        match_reasons.append("date_within_one_day")
    else:
        failure_reasons.append("date_outside_tolerance")
        return None
    if time_distance is not None and time_distance <= 8 * 60:
        match_reasons.append("start_time_within_tolerance")
    elif time_distance is not None:
        failure_reasons.append("start_time_outside_tolerance")

    if same_date and exact and (time_distance is None or time_distance <= 8 * 60):
        confidence = 0.98 if time_distance is not None else 0.96
        method = "date_team_alias"
        reason = "same_date_same_teams"
    elif same_date and reverse and (time_distance is None or time_distance <= 8 * 60):
        confidence = 0.82
        method = "reversed_home_away"
        reason = "same_date_reversed_teams"
    elif near_date and exact and time_distance is not None and time_distance <= 36 * 60:
        confidence = 0.88
        method = "time_window_team_alias"
        reason = "time_window_same_teams"
    elif near_date and reverse and time_distance is not None and time_distance <= 36 * 60:
        confidence = 0.76
        method = "time_window_reversed_home_away"
        reason = "time_window_reversed_teams"
    else:
        return None
    if str(odds_game.get("sport") or "").lower() == str(espn_game.get("sport") or "").lower():
        match_reasons.append("sport_matches")
        confidence = min(1.0, confidence + 0.01)
    return {
        "espn_game_id": espn_game["id"],
        "match_method": method,
        "confidence": round(confidence, 4),
        "candidate_score": round(confidence * 100, 1),
        "reason": reason,
        "match_reasons": match_reasons,
        "failure_reasons": failure_reasons,
        "date_distance_days": date_distance,
        "time_distance_minutes": time_distance,
        "suggested_manual_link": confidence >= 0.75,
    }
    return None


def _games() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    with connect() as conn:
        odds = rows_to_dicts(
            conn.execute(
                """
                SELECT g.*, COUNT(pps.id) AS prop_count
                FROM games g
                LEFT JOIN player_prop_snapshots pps ON pps.game_id = g.id
                WHERE g.source = 'the_odds_api'
                GROUP BY g.id
                ORDER BY g.game_date, g.commence_time, g.id
                """
            ).fetchall()
        )
        espn = rows_to_dicts(
            conn.execute(
                """
                SELECT g.*
                FROM games g
                WHERE g.source = 'espn'
                ORDER BY g.game_date, g.commence_time, g.id
                """
            ).fetchall()
        )
    return odds, espn


def reconciliation_audit() -> dict[str, Any]:
    odds_games, espn_games = _games()
    with connect() as conn:
        linked = rows_to_dicts(
            conn.execute(
                """
                SELECT gsl.*, og.home_team AS odds_home_team, og.away_team AS odds_away_team,
                       eg.home_team AS espn_home_team, eg.away_team AS espn_away_team,
                       og.commence_time AS odds_start_time, eg.game_date AS espn_game_date
                FROM game_source_links gsl
                JOIN games og ON og.id = gsl.odds_game_id
                JOIN games eg ON eg.id = gsl.espn_game_id
                WHERE gsl.deleted_at IS NULL
                ORDER BY gsl.game_date DESC, gsl.id DESC
                """
            ).fetchall()
        )
    linked_odds = {int(row["odds_game_id"]) for row in linked}
    linked_espn = {int(row["espn_game_id"]) for row in linked}
    unlinked_odds: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    for odds in odds_games:
        if int(odds["id"]) in linked_odds:
            continue
        candidates = [score_candidate(odds, espn) for espn in espn_games if int(espn["id"]) not in linked_espn]
        candidates = [candidate for candidate in candidates if candidate]
        enriched = []
        for candidate in sorted(candidates, key=lambda row: row["confidence"], reverse=True):
            espn = next(game for game in espn_games if int(game["id"]) == int(candidate["espn_game_id"]))
            enriched.append({
                **candidate,
                "home_team": espn.get("home_team"),
                "away_team": espn.get("away_team"),
                "game_date": _date(espn.get("game_date") or espn.get("commence_time")),
                "start_time": espn.get("commence_time"),
            })
        failure_reasons = ["no_candidate_with_matching_teams_and_date"] if not enriched else []
        is_ambiguous = len(enriched) > 1 and (float(enriched[0]["confidence"]) - float(enriched[1]["confidence"])) < 0.05
        start_time = _time(odds.get("commence_time"))
        status = str(odds.get("status") or "").lower()
        grade_eligible = bool(odds.get("prop_count")) and (
            status in {"final", "completed", "post"}
            or (start_time is not None and start_time <= datetime.now(timezone.utc) - timedelta(hours=4))
        )
        row = {
            "game_id": odds["id"],
            "source_game_id": odds.get("source_event_id"),
            "game_date": _date(odds.get("game_date") or odds.get("commence_time")),
            "home_team": odds.get("home_team"),
            "away_team": odds.get("away_team"),
            "start_time": odds.get("commence_time"),
            "prop_count": odds.get("prop_count") or 0,
            "reason": "no_matching_espn_game" if not enriched else "candidate_review_required",
            "candidate_count": len(enriched),
            "failure_reasons": failure_reasons,
            "suggested_manual_link": len(enriched) == 1 and bool(enriched[0].get("suggested_manual_link")),
            "ambiguous": is_ambiguous,
            "grade_eligible": grade_eligible,
            "candidates": enriched[:5],
        }
        unlinked_odds.append(row)
        if is_ambiguous:
            ambiguous.append(row)
    unlinked_espn = [
        {
            "game_id": game["id"],
            "source_game_id": game.get("source_event_id"),
            "game_date": _date(game.get("game_date") or game.get("commence_time")),
            "home_team": game.get("home_team"),
            "away_team": game.get("away_team"),
            "start_time": game.get("commence_time"),
        }
        for game in espn_games
        if int(game["id"]) not in linked_espn
    ]
    grade_eligible_unlinked = [row for row in unlinked_odds if row.get("grade_eligible")]
    return {
        "summary": {
            "odds_games_total": len(odds_games),
            "espn_games_total": len(espn_games),
            "linked_games": len(linked),
            "unlinked_odds_games": len(unlinked_odds),
            "grade_eligible_unlinked_odds_games": len(grade_eligible_unlinked),
            "scheduled_unlinked_odds_games": len(unlinked_odds) - len(grade_eligible_unlinked),
            "unlinked_espn_games": len(unlinked_espn),
            "high_confidence_links": sum(1 for row in linked if float(row.get("confidence") or 0) >= 0.9),
            "medium_confidence_links": sum(1 for row in linked if 0.75 <= float(row.get("confidence") or 0) < 0.9),
            "low_confidence_links": sum(1 for row in linked if float(row.get("confidence") or 0) < 0.75),
            "ambiguous_candidates": len(ambiguous),
        },
        "linked": linked,
        "unlinked_odds_games": unlinked_odds,
        "unlinked_espn_games": unlinked_espn[:250],
        "ambiguous": ambiguous,
        "recommendations": _recommendations(grade_eligible_unlinked, [row for row in ambiguous if row.get("grade_eligible")]),
    }


def auto_link_high_confidence(min_confidence: float = 0.95) -> dict[str, Any]:
    audit = reconciliation_audit()
    linked: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in audit["unlinked_odds_games"]:
        candidates = row.get("candidates") or []
        if row.get("ambiguous") or len(candidates) != 1:
            skipped.append({"game_id": row["game_id"], "reason": "ambiguous_or_no_single_candidate"})
            continue
        candidate = candidates[0]
        if float(candidate.get("confidence") or 0) < min_confidence:
            skipped.append({"game_id": row["game_id"], "reason": "below_confidence_threshold", "confidence": candidate.get("confidence")})
            continue
        linked.append(
            create_manual_link(
                int(row["game_id"]),
                int(candidate["espn_game_id"]),
                confidence=float(candidate.get("confidence") or min_confidence),
                notes="auto_link_high_confidence",
                linked_by="model_quality_activation",
            )
        )
    return {"linked_count": len(linked), "linked": linked, "skipped_count": len(skipped), "skipped": skipped[:100]}


def _recommendations(unlinked_odds: list[dict[str, Any]], ambiguous: list[dict[str, Any]]) -> list[str]:
    notes: list[str] = []
    if ambiguous:
        notes.append("Review ambiguous game candidates before grading those props.")
    if any(row["candidate_count"] == 1 for row in unlinked_odds):
        notes.append("Manual-link single-candidate Odds games after confirming teams/date.")
    if any(row["candidate_count"] == 0 and row["prop_count"] for row in unlinked_odds):
        notes.append("Refresh ESPN stats or add manual game links for prop-bearing unmatched Odds games.")
    return notes


def create_manual_link(odds_game_id: int, espn_game_id: int, confidence: float = 1.0, notes: str | None = None, linked_by: str | None = "manual") -> dict[str, Any]:
    with connect() as conn:
        odds = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ? AND source = 'the_odds_api'", (odds_game_id,)).fetchone())
        espn = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ? AND source = 'espn'", (espn_game_id,)).fetchone())
        if not odds or not espn:
            raise ValueError("Both Odds and ESPN games are required.")
        conn.execute(
            """
            INSERT INTO game_source_links(
              odds_game_id, espn_game_id, odds_source_game_id, espn_source_game_id,
              game_date, home_team_name, away_team_name, match_method, confidence,
              notes, linked_by, manual, deleted_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'manual_verified', ?, ?, ?, 1, NULL, CURRENT_TIMESTAMP)
            ON CONFLICT(odds_game_id) DO UPDATE SET
              espn_game_id=excluded.espn_game_id,
              espn_source_game_id=excluded.espn_source_game_id,
              match_method=excluded.match_method,
              confidence=excluded.confidence,
              notes=excluded.notes,
              linked_by=excluded.linked_by,
              manual=1,
              deleted_at=NULL,
              updated_at=CURRENT_TIMESTAMP
            """,
            (
                odds_game_id,
                espn_game_id,
                odds.get("source_event_id"),
                espn.get("source_event_id"),
                _date(odds.get("game_date") or odds.get("commence_time")),
                odds.get("home_team"),
                odds.get("away_team"),
                confidence,
                notes,
                linked_by,
            ),
        )
        row = conn.execute("SELECT * FROM game_source_links WHERE odds_game_id = ?", (odds_game_id,)).fetchone()
    return row_to_dict(row) or {}


def unlink_game(link_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM game_source_links WHERE id = ?", (link_id,)).fetchone())
        if not row:
            return None
        conn.execute("UPDATE game_source_links SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (link_id,))
    return row
