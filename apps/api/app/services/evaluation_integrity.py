from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from ..db import connect, row_to_dict, rows_to_dicts
from .temporal import iso_timestamp, parse_timestamp


EVALUATION_POLICY = "t60"
T60_WINDOW_SECONDS = 120 * 60
T60_CORE_MARKETS = ("player_points", "player_rebounds", "player_assists", "player_threes")
T60_GAME_MARKETS = ("spreads", "totals")
T60_RECOMMENDED_START_MINUTES = 75
T60_RECOMMENDED_END_MINUTES = 45


def classify_evaluation_snapshot(decision: Any, start: Any) -> dict[str, Any]:
    decision_time = parse_timestamp(decision)
    start_time = parse_timestamp(start)
    if not decision_time or not start_time:
        return {
            "eligibility_status": "missing_time",
            "pregame_eligible": False,
            "t60_qualified": False,
            "distance_seconds": None,
            "post_tip_seconds": None,
        }
    target = start_time - timedelta(minutes=60)
    distance = int(abs((decision_time - target).total_seconds()))
    if decision_time > start_time:
        return {
            "eligibility_status": "post_tip_ineligible",
            "pregame_eligible": False,
            "t60_qualified": False,
            "distance_seconds": distance,
            "post_tip_seconds": int((decision_time - start_time).total_seconds()),
        }
    qualified = distance <= T60_WINDOW_SECONDS
    return {
        "eligibility_status": "t60_qualified" if qualified else "early_pregame",
        "pregame_eligible": True,
        "t60_qualified": qualified,
        "distance_seconds": distance,
        "post_tip_seconds": None,
    }


def t60_capture_plan(
    selected_game_ids: list[int] | None = None,
    now: Any | None = None,
    *,
    include_game_context: bool = True,
) -> dict[str, Any]:
    current = parse_timestamp(now) or datetime.now(timezone.utc)
    selected = {int(game_id) for game_id in (selected_game_ids or [])}
    with connect() as conn:
        latest = row_to_dict(
            conn.execute(
                """
                SELECT id FROM source_sync_runs
                WHERE source='the_odds_api' AND status='success'
                  AND EXISTS(SELECT 1 FROM player_prop_snapshots pps WHERE pps.sync_run_id=source_sync_runs.id)
                ORDER BY id DESC LIMIT 1
                """
            ).fetchone()
        ) or {}
        games = rows_to_dicts(
            conn.execute(
                """
                SELECT DISTINCT g.id, g.source_event_id, g.home_team, g.away_team, g.commence_time,
                  MAX(pps.ingested_at) AS latest_snapshot_at,
                  MAX(CASE WHEN pps.prop_type IN ('player_points','player_rebounds','player_assists','player_threes')
                           THEN pps.ingested_at END) AS latest_core_snapshot_at
                FROM player_prop_snapshots pps
                JOIN games g ON g.id=pps.game_id
                WHERE pps.sync_run_id=? AND g.source='the_odds_api'
                GROUP BY g.id
                ORDER BY g.commence_time, g.id
                """,
                (latest.get("id"),),
            ).fetchall()
        ) if latest.get("id") else []
        sample_rows = rows_to_dicts(
            conn.execute(
                """
                SELECT game_id, COUNT(*) AS sample_count, COUNT(DISTINCT prop_type) AS market_count,
                  MIN(distance_seconds) AS closest_distance_seconds,
                  MAX(decision_time) AS latest_decision_time
                FROM model_evaluation_samples
                WHERE sample_mode='prospective' AND t60_qualified=1
                GROUP BY game_id
                """
            ).fetchall()
        )
    samples = {int(row["game_id"]): row for row in sample_rows}
    rows: list[dict[str, Any]] = []
    for game in games:
        start = parse_timestamp(game.get("commence_time"))
        if not start:
            status = "missing_time"
            window_start = window_end = recommended_start = recommended_end = None
        else:
            window_start = start - timedelta(seconds=T60_WINDOW_SECONDS + 60 * 60)
            window_end = start
            recommended_start = start - timedelta(minutes=T60_RECOMMENDED_START_MINUTES)
            recommended_end = start - timedelta(minutes=T60_RECOMMENDED_END_MINUTES)
            if int(game["id"]) in samples:
                status = "captured"
            elif current < window_start:
                status = "upcoming"
            elif current <= window_end:
                status = "window_open"
            else:
                status = "missed"
        latest_core = parse_timestamp(game.get("latest_core_snapshot_at"))
        recent_age = int((current - latest_core).total_seconds() // 60) if latest_core else None
        sample = samples.get(int(game["id"])) or {}
        rows.append(
            {
                "game_id": int(game["id"]),
                "source_event_id": game.get("source_event_id"),
                "matchup": f"{game.get('away_team')} @ {game.get('home_team')}",
                "commence_time": iso_timestamp(start) if start else None,
                "status": status,
                "selected": int(game["id"]) in selected if selected else status == "window_open",
                "window_start": iso_timestamp(window_start) if window_start else None,
                "window_end": iso_timestamp(window_end) if window_end else None,
                "recommended_start": iso_timestamp(recommended_start) if recommended_start else None,
                "recommended_end": iso_timestamp(recommended_end) if recommended_end else None,
                "latest_core_snapshot_at": game.get("latest_core_snapshot_at"),
                "latest_core_snapshot_age_minutes": recent_age,
                "duplicate_cooldown_warning": bool(recent_age is not None and recent_age < 10),
                "qualified_sample_count": int(sample.get("sample_count") or 0),
                "qualified_market_count": int(sample.get("market_count") or 0),
                "closest_distance_seconds": sample.get("closest_distance_seconds"),
                "latest_decision_time": sample.get("latest_decision_time"),
                "estimated_credits": len(T60_CORE_MARKETS) + (len(T60_GAME_MARKETS) if include_game_context else 0),
            }
        )
    eligible = [row for row in rows if row["status"] == "window_open" and (not selected or row["game_id"] in selected)]
    return {
        "generated_at": iso_timestamp(current),
        "latest_board_sync_run_id": latest.get("id"),
        "markets": list(T60_CORE_MARKETS),
        "player_markets": list(T60_CORE_MARKETS),
        "game_markets": list(T60_GAME_MARKETS) if include_game_context else [],
        "include_game_context": include_game_context,
        "games": rows,
        "eligible_game_ids": [row["game_id"] for row in eligible],
        "estimated_credits": sum(int(row["estimated_credits"]) for row in eligible),
        "summary": {
            "upcoming": sum(row["status"] == "upcoming" for row in rows),
            "window_open": sum(row["status"] == "window_open" for row in rows),
            "captured": sum(row["status"] == "captured" for row in rows),
            "missed": sum(row["status"] == "missed" for row in rows),
        },
        "warnings": [
            "Only games inside the T-60 qualification window can be captured by this step."
        ] if selected and any(row["selected"] and row["status"] != "window_open" for row in rows) else [],
    }


def record_evaluation_candidate(
    *,
    prop_snapshot_id: int,
    projection_id: int,
    recommendation_id: int,
    sample_mode: str = "prospective",
) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                """
                SELECT pps.*, pp.model_version, g.commence_time, g.game_date
                FROM player_prop_snapshots pps
                JOIN prop_projections pp ON pp.id = ?
                JOIN games g ON g.id = pps.game_id
                WHERE pps.id = ?
                """,
                (projection_id, prop_snapshot_id),
            ).fetchone()
        )
    if not row or row.get("source") != "the_odds_api":
        return None
    if str(row.get("bookmaker") or "").lower() in {book.lower() for book in get_settings().odds_excluded_bookmakers}:
        return None
    start = parse_timestamp(row.get("commence_time"))
    decision = parse_timestamp(row.get("ingested_at") or row.get("source_updated_at"))
    classification = classify_evaluation_snapshot(decision, start)
    if not start or not decision or not classification["pregame_eligible"]:
        return None
    target = start - timedelta(minutes=60)
    distance = int(classification["distance_seconds"] or 0)
    values = (
        EVALUATION_POLICY,
        sample_mode,
        row["game_id"],
        row["player_id"],
        row["prop_type"],
        row["model_version"],
        prop_snapshot_id,
        projection_id,
        recommendation_id,
        row.get("game_date") or start.date().isoformat(),
        iso_timestamp(target),
        iso_timestamp(decision),
        row.get("as_of_time") or iso_timestamp(decision),
        distance,
        "closest_trusted_snapshot_to_t60",
        classification["eligibility_status"],
        1,
        1 if classification["t60_qualified"] else 0,
        classification["post_tip_seconds"],
    )
    with connect() as conn:
        existing = row_to_dict(
            conn.execute(
                """
                SELECT * FROM model_evaluation_samples
                WHERE policy=? AND sample_mode=? AND game_id=? AND player_id=? AND prop_type=? AND model_version=?
                """,
                values[:6],
            ).fetchone()
        )
        if existing and (
            int(existing.get("t60_qualified") or 0) > int(classification["t60_qualified"])
            or (
                int(existing.get("t60_qualified") or 0) == int(classification["t60_qualified"])
                and int(existing["distance_seconds"]) <= distance
            )
        ):
            return existing
        conn.execute(
            """
            INSERT INTO model_evaluation_samples(
              policy, sample_mode, game_id, player_id, prop_type, model_version,
              prop_snapshot_id, projection_id, recommendation_id, game_date,
              target_time, decision_time, as_of_time, distance_seconds, selection_method,
              eligibility_status, pregame_eligible, t60_qualified, post_tip_seconds
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(policy, sample_mode, game_id, player_id, prop_type, model_version)
            DO UPDATE SET
              prop_snapshot_id=excluded.prop_snapshot_id,
              projection_id=excluded.projection_id,
              recommendation_id=excluded.recommendation_id,
              game_date=excluded.game_date,
              target_time=excluded.target_time,
              decision_time=excluded.decision_time,
              as_of_time=excluded.as_of_time,
              distance_seconds=excluded.distance_seconds,
              selection_method=excluded.selection_method,
              eligibility_status=excluded.eligibility_status,
              pregame_eligible=excluded.pregame_eligible,
              t60_qualified=excluded.t60_qualified,
              post_tip_seconds=excluded.post_tip_seconds,
              updated_at=CURRENT_TIMESTAMP
            """,
            values,
        )
        return row_to_dict(
            conn.execute(
                """
                SELECT * FROM model_evaluation_samples
                WHERE policy=? AND sample_mode=? AND game_id=? AND player_id=? AND prop_type=? AND model_version=?
                """,
                values[:6],
            ).fetchone()
        )


def rebuild_evaluation_samples(*, dry_run: bool = True, sample_mode: str = "retrospective") -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.id AS prop_snapshot_id, pp.id AS projection_id, r.id AS recommendation_id
                FROM player_prop_snapshots pps
                JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
                JOIN recommendations r ON r.projection_id = pp.id
                JOIN games g ON g.id = pps.game_id
                WHERE pps.source='the_odds_api'
                  AND datetime(pps.ingested_at) <= datetime(g.commence_time)
                ORDER BY pps.id
                """
            ).fetchall()
        )
    if dry_run:
        return {"dry_run": True, "candidate_rows": len(rows), "written": 0, "sample_mode": sample_mode}
    written = 0
    for row in rows:
        if record_evaluation_candidate(
            prop_snapshot_id=int(row["prop_snapshot_id"]),
            projection_id=int(row["projection_id"]),
            recommendation_id=int(row["recommendation_id"]),
            sample_mode=sample_mode,
        ):
            written += 1
    return {"dry_run": False, "candidate_rows": len(rows), "written": written, "sample_mode": sample_mode}


def evaluation_integrity_status() -> dict[str, Any]:
    with connect() as conn:
        samples = rows_to_dicts(
            conn.execute(
                """
                SELECT sample_mode, model_version, eligibility_status, COUNT(*) AS count,
                  COUNT(DISTINCT game_date) AS game_date_count,
                  AVG(distance_seconds) AS average_distance_seconds
                FROM model_evaluation_samples
                GROUP BY sample_mode, model_version, eligibility_status
                ORDER BY sample_mode, model_version, eligibility_status
                """
            ).fetchall()
        )
        provenance = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS total,
                  SUM(CASE WHEN as_of_time IS NOT NULL THEN 1 ELSE 0 END) AS with_as_of,
                  SUM(CASE WHEN feature_set_version IS NOT NULL THEN 1 ELSE 0 END) AS with_feature_version
                FROM prop_projections
                """
            ).fetchone()
        ) or {}
        profiles = rows_to_dicts(
            conn.execute(
                "SELECT model_version, COUNT(*) AS count FROM probability_calibration_profiles WHERE active=1 GROUP BY model_version"
            ).fetchall()
        )
        snapshot_rows = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.ingested_at, pps.source_updated_at, g.commence_time
                FROM player_prop_snapshots pps
                JOIN games g ON g.id=pps.game_id
                WHERE pps.source='the_odds_api'
                """
            ).fetchall()
        )
    eligibility_counts = {key: 0 for key in ("t60_qualified", "early_pregame", "post_tip_ineligible", "missing_time")}
    for row in snapshot_rows:
        classified = classify_evaluation_snapshot(row.get("ingested_at") or row.get("source_updated_at"), row.get("commence_time"))
        eligibility_counts[classified["eligibility_status"]] += 1
    prospective_dates = max((
        int(row.get("game_date_count") or 0)
        for row in samples
        if row.get("sample_mode") == "prospective" and row.get("eligibility_status") == "t60_qualified"
    ), default=0)
    return {
        "policy": EVALUATION_POLICY,
        "samples": samples,
        "eligibility": eligibility_counts,
        "excluded_from_t60": eligibility_counts["early_pregame"] + eligibility_counts["post_tip_ineligible"] + eligibility_counts["missing_time"],
        "projection_provenance": provenance,
        "active_calibration_profiles": profiles,
        "prospective_game_date_count": prospective_dates,
        "calibration_eligible": prospective_dates >= 20,
        "warnings": [
            "Retrospective T-60 samples are reconstructed and must not be mixed with prospective samples."
        ] if any(row.get("sample_mode") == "retrospective" for row in samples) else [],
    }
