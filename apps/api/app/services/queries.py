from __future__ import annotations

import json
from typing import Any

from ..db import connect, rows_to_dicts, row_to_dict
from ..markets import MAJOR_MARKETS, MARKET_LABELS
from .player_splits import player_logs
from .stat_math import prop_type_to_stat_key, stat_value


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def latest_sync(source: str | None = None) -> dict[str, Any] | None:
    with connect() as conn:
        if source:
            row = conn.execute(
                "SELECT * FROM source_sync_runs WHERE source = ? ORDER BY id DESC LIMIT 1",
                (source,),
            ).fetchone()
            return row_to_dict(row)
        row = conn.execute(
            "SELECT * FROM source_sync_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return row_to_dict(row)


def settings_status(has_odds_key: bool, bridge_status: dict[str, Any]) -> dict[str, Any]:
    sync = latest_sync()
    return {
        "oddsApi": {
            "configured": has_odds_key,
            "sportKey": "basketball_wnba",
            "lastSync": sync,
        },
        "database": {"connected": True},
        "bridge": bridge_status,
    }


def dashboard(include_secondary: bool = False) -> dict[str, Any]:
    sync = latest_sync("the_odds_api")
    markets = None if include_secondary else MAJOR_MARKETS
    clauses: list[str] = []
    params: list[Any] = []
    latest_props_join_filter = ""
    games_params: list[Any] = []
    if sync:
        clauses.append("pps.ingested_at >= ?")
        params.append(sync["started_at"])
        latest_props_join_filter = "AND pps.ingested_at >= ?"
        games_params.append(sync["started_at"])
    if markets:
        clauses.append(f"pps.prop_type IN ({','.join('?' for _ in markets)})")
        params.extend(markets)
    market_filter = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with connect() as conn:
        games = rows_to_dicts(
            conn.execute(
                f"""
                SELECT g.*,
                  COUNT(DISTINCT pps.id) AS prop_count,
                  MAX(pps.ingested_at) AS props_updated_at
                FROM games g
                LEFT JOIN player_prop_snapshots pps ON pps.game_id = g.id {latest_props_join_filter}
                GROUP BY g.id
                HAVING prop_count > 0
                ORDER BY g.commence_time ASC
                """,
                games_params,
            ).fetchall()
        )
        props = rows_to_dicts(
            conn.execute(
                f"""
                WITH latest_props AS (
                  SELECT MAX(id) AS id
                  FROM player_prop_snapshots pps
                  {market_filter}
                  GROUP BY game_id, player_id, prop_type, line_value, bookmaker
                ),
                latest_projection AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM prop_projections
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pps.id,
                  pps.bookmaker,
                  pps.prop_type,
                  pps.line_value,
                  pps.over_price,
                  pps.under_price,
                  pps.ingested_at,
                  pps.player_id,
                  p.name AS player_name,
                  g.id AS game_id,
                  g.home_team,
                  g.away_team,
                  g.commence_time,
                  pp.projected_mean,
                  pp.projected_median,
                  pp.prob_over,
                  pp.prob_under,
                  pp.fair_line,
                  pp.confidence,
                  pp.inputs_hash,
                  pp.model_version,
                  pp.projected_minutes,
                  pp.season_rate,
                  pp.last5_rate,
                  pp.last10_rate,
                  pp.probability_more,
                  pp.probability_less,
                  pp.missing_data_json AS projection_missing_data_json,
                  r.label,
                  r.side,
                  r.quick_reason,
                  r.drivers_json,
                  r.risks_json
                FROM latest_props lp
                JOIN player_prop_snapshots pps ON pps.id = lp.id
                JOIN players p ON p.id = pps.player_id
                JOIN games g ON g.id = pps.game_id
                LEFT JOIN latest_projection lpp ON lpp.prop_snapshot_id = pps.id
                LEFT JOIN prop_projections pp ON pp.id = lpp.id
                LEFT JOIN recommendations r ON r.projection_id = pp.id
                ORDER BY
                  CASE r.label WHEN 'PLAY' THEN 1 WHEN 'LEAN' THEN 2 WHEN 'PASS' THEN 3 ELSE 4 END,
                  pp.confidence DESC,
                  g.commence_time ASC
                LIMIT 300
                """,
                params,
            ).fetchall()
        )

    for prop in props:
        prop["market_label"] = MARKET_LABELS.get(prop["prop_type"], prop["prop_type"])
        prop["drivers"] = _loads(prop.pop("drivers_json", None), [])
        prop["risks"] = _loads(prop.pop("risks_json", None), [])
        prop["missing_data"] = _loads(prop.pop("projection_missing_data_json", None), [])

    alerts = []
    if sync is None:
        alerts.append({"level": "warning", "message": "No data sync has run yet."})
    elif sync["status"] != "success":
        alerts.append({"level": "danger", "message": f"Last sync failed: {sync['message']}"})
    if not props:
        alerts.append({"level": "warning", "message": "No major-market prop lines are currently stored."})

    return {
        "sync": sync,
        "games": games,
        "alerts": alerts,
        "props": props,
        "topEdges": [p for p in props if p.get("label") in {"PLAY", "LEAN"}][:8],
        "topPasses": [p for p in props if p.get("label") == "PASS"][:8],
        "marketMode": "all" if include_secondary else "major",
    }


def prop_detail(prop_snapshot_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
              pps.*,
              p.name AS player_name,
              g.home_team,
              g.away_team,
              g.commence_time,
              pp.id AS projection_id,
              pp.model_version,
              pp.projected_mean,
              pp.projected_median,
              pp.prob_over,
              pp.prob_under,
              pp.fair_line,
              pp.confidence,
              pp.inputs_hash,
              pp.projected_minutes,
              pp.season_rate,
              pp.last5_rate,
              pp.last10_rate,
              pp.probability_more,
              pp.probability_less,
              pp.missing_data_json AS projection_missing_data_json,
              pp.evidence_json,
              r.label,
              r.side,
              r.quick_reason,
              r.drivers_json,
              r.risks_json,
              so.distribution_json
            FROM player_prop_snapshots pps
            JOIN players p ON p.id = pps.player_id
            JOIN games g ON g.id = pps.game_id
            LEFT JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
            LEFT JOIN recommendations r ON r.projection_id = pp.id
            LEFT JOIN simulation_outputs so ON so.projection_id = pp.id
            WHERE pps.id = ?
            ORDER BY pp.id DESC
            LIMIT 1
            """,
            (prop_snapshot_id,),
        ).fetchone()
        if row is None:
            return None
        ai = conn.execute(
            """
            SELECT ao.*, aar.status, aar.bridge_status, aar.error
            FROM ai_outputs ao
            JOIN ai_analysis_runs aar ON aar.id = ao.analysis_run_id
            WHERE ao.inputs_hash = ?
            ORDER BY ao.id DESC
            LIMIT 1
            """,
            (row["inputs_hash"],),
        ).fetchone()

    detail = row_to_dict(row) or {}
    detail["market_label"] = MARKET_LABELS.get(detail["prop_type"], detail["prop_type"])
    detail["drivers"] = _loads(detail.pop("drivers_json", None), [])
    detail["risks"] = _loads(detail.pop("risks_json", None), [])
    detail["missing_data"] = _loads(detail.pop("projection_missing_data_json", None), [])
    detail["evidence"] = _loads(detail.pop("evidence_json", None), {})
    detail["distribution"] = _loads(detail.pop("distribution_json", None), {})
    detail["ai"] = row_to_dict(ai)
    if detail["ai"]:
        detail["ai"]["drivers"] = _loads(detail["ai"].pop("drivers_json", None), [])
        detail["ai"]["risks"] = _loads(detail["ai"].pop("risks_json", None), [])
        detail["ai"]["change_triggers"] = _loads(detail["ai"].pop("change_triggers_json", None), [])
    return detail


def game_detail(game_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        game = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone())
        if game is None:
            return None
        props = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.id, pps.bookmaker, pps.prop_type, pps.line_value, pps.over_price, pps.under_price,
                  pps.player_id,
                  p.name AS player_name, pp.projected_mean, pp.prob_over, pp.prob_under, pp.confidence,
                  pp.model_version, pp.projected_minutes, r.label, r.side, r.quick_reason
                FROM player_prop_snapshots pps
                JOIN players p ON p.id = pps.player_id
                LEFT JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
                LEFT JOIN recommendations r ON r.projection_id = pp.id
                WHERE pps.game_id = ?
                ORDER BY p.name, pps.prop_type, pps.bookmaker
                """,
                (game_id,),
            ).fetchall()
        )
    for prop in props:
        prop["market_label"] = MARKET_LABELS.get(prop["prop_type"], prop["prop_type"])
    return {"game": game, "props": props}


def results_summary() -> dict[str, Any]:
    with connect() as conn:
        by_label = rows_to_dicts(
            conn.execute(
                """
                SELECT r.label, COUNT(*) AS total, AVG(pp.confidence) AS avg_confidence
                FROM recommendations r
                JOIN prop_projections pp ON pp.id = r.projection_id
                GROUP BY r.label
                ORDER BY total DESC
                """
            ).fetchall()
        )
        by_market = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.prop_type, COUNT(*) AS total, AVG(pp.confidence) AS avg_confidence
                FROM prop_projections pp
                JOIN player_prop_snapshots pps ON pps.id = pp.prop_snapshot_id
                GROUP BY pps.prop_type
                ORDER BY total DESC
                """
            ).fetchall()
        )
        grading = row_to_dict(
            conn.execute(
                """
                SELECT
                  COUNT(*) AS graded_count,
                  AVG(CASE WHEN gr.hit IS NOT NULL THEN gr.hit END) AS hit_rate,
                  AVG(ABS(gr.projection_error)) AS avg_projection_error
                FROM graded_results gr
                """
            ).fetchone()
        )
        hit_rate_by_label = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  r.label,
                  COUNT(*) AS total,
                  AVG(CASE WHEN gr.hit IS NOT NULL THEN gr.hit END) AS hit_rate,
                  AVG(ABS(gr.projection_error)) AS avg_projection_error
                FROM graded_results gr
                JOIN recommendations r ON r.id = gr.recommendation_id
                GROUP BY r.label
                ORDER BY total DESC
                """
            ).fetchall()
        )
        hit_rate_by_type = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  pps.prop_type,
                  COUNT(*) AS total,
                  AVG(CASE WHEN gr.hit IS NOT NULL THEN gr.hit END) AS hit_rate,
                  AVG(ABS(gr.projection_error)) AS avg_projection_error
                FROM graded_results gr
                JOIN outcomes o ON o.id = gr.outcome_id
                JOIN player_prop_snapshots pps ON pps.id = o.prop_snapshot_id
                GROUP BY pps.prop_type
                ORDER BY total DESC
                """
            ).fetchall()
        )
    return {
        "byLabel": by_label,
        "byMarket": by_market,
        "grading": grading or {"graded_count": 0, "hit_rate": None, "avg_projection_error": None},
        "hitRateByLabel": hit_rate_by_label,
        "hitRateByType": hit_rate_by_type,
    }


def prop_evidence(prop_snapshot_id: int) -> dict[str, Any] | None:
    detail = prop_detail(prop_snapshot_id)
    if detail is None:
        return None

    evidence = detail.get("evidence") or {}
    projection = {
        "model_version": detail.get("model_version"),
        "projected_mean": detail.get("projected_mean"),
        "projected_median": detail.get("projected_median"),
        "fair_line": detail.get("fair_line"),
        "probability_more": detail.get("probability_more") or detail.get("prob_over"),
        "probability_less": detail.get("probability_less") or detail.get("prob_under"),
        "confidence": detail.get("confidence"),
        "recommendation": detail.get("label"),
        "side": detail.get("side"),
        "quick_reason": detail.get("quick_reason"),
    }
    stat_key = (evidence.get("rates") or {}).get("stat_key") or prop_type_to_stat_key(str(detail.get("prop_type")))
    logs = evidence.get("recent_logs") or player_logs(int(detail["player_id"]), limit=10)
    return {
        "player": {
            "id": detail.get("player_id"),
            "name": detail.get("player_name"),
        },
        "game": {
            "id": detail.get("game_id"),
            "home_team": detail.get("home_team"),
            "away_team": detail.get("away_team"),
            "commence_time": detail.get("commence_time"),
        },
        "market": {
            "bookmaker": detail.get("bookmaker"),
            "prop_type": detail.get("prop_type"),
            "market_label": detail.get("market_label"),
            "line_value": detail.get("line_value"),
            "over_price": detail.get("over_price"),
            "under_price": detail.get("under_price"),
            "source_updated_at": detail.get("source_updated_at"),
            "ingested_at": detail.get("ingested_at"),
        },
        "projection": projection,
        "minutes": evidence.get("minutes")
        or {
            "projected": detail.get("projected_minutes"),
            "season_avg": None,
            "last_5_avg": None,
            "last_10_avg": None,
            "volatility": None,
        },
        "rates": evidence.get("rates")
        or {
            "stat_key": stat_key,
            "season_per_min": detail.get("season_rate"),
            "last_5_per_min": detail.get("last5_rate"),
            "last_10_per_min": detail.get("last10_rate"),
        },
        "recent_logs": logs,
        "drivers": detail.get("drivers") or [],
        "risks": detail.get("risks") or [],
        "missing_data": detail.get("missing_data") or [],
        "formula": evidence.get("fantasy_scoring")
        or "Projected minutes x weighted per-minute rate; fallback uses market-price proxy when logs are unavailable.",
    }


def grade_final_games() -> dict[str, Any]:
    graded = 0
    skipped = 0
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_projection AS (
                  SELECT MAX(id) AS projection_id, prop_snapshot_id
                  FROM prop_projections
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pps.id AS prop_snapshot_id,
                  pps.player_id,
                  pps.game_id,
                  pps.prop_type,
                  pps.line_value,
                  pp.projected_mean,
                  r.id AS recommendation_id,
                  r.side
                FROM player_prop_snapshots pps
                JOIN latest_projection lp ON lp.prop_snapshot_id = pps.id
                JOIN prop_projections pp ON pp.id = lp.projection_id
                JOIN recommendations r ON r.projection_id = pp.id
                WHERE EXISTS (
                  SELECT 1
                  FROM player_game_logs pgl
                  WHERE pgl.player_id = pps.player_id
                    AND pgl.game_id = pps.game_id
                )
                AND NOT EXISTS (
                  SELECT 1
                  FROM outcomes o
                  WHERE o.prop_snapshot_id = pps.id
                )
                ORDER BY pps.id ASC
                """
            ).fetchall()
        )
        for row in rows:
            log = row_to_dict(
                conn.execute(
                    """
                    SELECT *
                    FROM player_game_logs
                    WHERE player_id = ? AND game_id = ?
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (row["player_id"], row["game_id"]),
                ).fetchone()
            )
            if log is None:
                skipped += 1
                continue
            stat_key = prop_type_to_stat_key(str(row["prop_type"]))
            actual_value = stat_value(log, stat_key)
            line = float(row["line_value"])
            side = row.get("side")
            if actual_value == line:
                result = "push"
                hit = None
            elif side == "MORE":
                hit = 1 if actual_value > line else 0
                result = "hit" if hit else "miss"
            elif side == "LESS":
                hit = 1 if actual_value < line else 0
                result = "hit" if hit else "miss"
            else:
                hit = None
                result = "tracked"
            outcome = conn.execute(
                """
                INSERT INTO outcomes(prop_snapshot_id, actual_value, result, closing_line, graded_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (row["prop_snapshot_id"], actual_value, result, line),
            )
            outcome_id = int(outcome.lastrowid)
            projection_error = actual_value - float(row["projected_mean"])
            conn.execute(
                """
                INSERT INTO graded_results(
                  recommendation_id, outcome_id, hit, closing_line_value, projection_error
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (row["recommendation_id"], outcome_id, hit, line, projection_error),
            )
            graded += 1
    summary = results_summary()
    return {"graded": graded, "skipped": skipped, "results": summary}
