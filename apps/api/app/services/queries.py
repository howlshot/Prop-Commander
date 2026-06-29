from __future__ import annotations

import json
from typing import Any

from ..db import connect, rows_to_dicts, row_to_dict
from ..markets import MAJOR_MARKETS, MARKET_LABELS


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def latest_sync() -> dict[str, Any] | None:
    with connect() as conn:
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
    markets = None if include_secondary else MAJOR_MARKETS
    market_filter = ""
    params: list[Any] = []
    if markets:
        market_filter = f"WHERE pps.prop_type IN ({','.join('?' for _ in markets)})"
        params.extend(markets)

    with connect() as conn:
        games = rows_to_dicts(
            conn.execute(
                """
                SELECT g.*,
                  COUNT(DISTINCT pps.id) AS prop_count,
                  MAX(pps.ingested_at) AS props_updated_at
                FROM games g
                LEFT JOIN player_prop_snapshots pps ON pps.game_id = g.id
                GROUP BY g.id
                ORDER BY g.commence_time ASC
                """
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

    alerts = []
    sync = latest_sync()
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
                  p.name AS player_name, pp.projected_mean, pp.prob_over, pp.prob_under, pp.confidence,
                  r.label, r.side, r.quick_reason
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
    return {"byLabel": by_label, "byMarket": by_market}

