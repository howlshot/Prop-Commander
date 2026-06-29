from __future__ import annotations

import json
from typing import Any

from ..db import connect, rows_to_dicts, row_to_dict
from ..markets import MAJOR_MARKETS, MARKET_LABELS
from .entity_matching import match_provenance
from .player_splits import player_logs
from .stat_math import prop_type_to_stat_key


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def latest_sync(source: str | None = None, status: str | None = None) -> dict[str, Any] | None:
    with connect() as conn:
        if source and status:
            row = conn.execute(
                "SELECT * FROM source_sync_runs WHERE source = ? AND status = ? ORDER BY id DESC LIMIT 1",
                (source, status),
            ).fetchone()
            return row_to_dict(row)
        if source:
            row = conn.execute(
                "SELECT * FROM source_sync_runs WHERE source = ? ORDER BY id DESC LIMIT 1",
                (source,),
            ).fetchone()
            return row_to_dict(row)
        if status:
            row = conn.execute(
                "SELECT * FROM source_sync_runs WHERE status = ? ORDER BY id DESC LIMIT 1",
                (status,),
            ).fetchone()
            return row_to_dict(row)
        row = conn.execute(
            "SELECT * FROM source_sync_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return row_to_dict(row)


def _metadata(sync: dict[str, Any] | None) -> dict[str, Any]:
    if not sync:
        return {}
    return _loads(sync.get("metadata_json"), {})


def settings_status(has_odds_key: bool, bridge_status: dict[str, Any]) -> dict[str, Any]:
    odds_sync = latest_sync("the_odds_api")
    stats_sync = latest_sync("espn")
    stats_metadata = _metadata(stats_sync)
    return {
        "oddsApi": {
            "configured": has_odds_key,
            "sportKey": "basketball_wnba",
            "lastSync": odds_sync,
            "lastStatus": odds_sync.get("status") if odds_sync else None,
            "requestsUsed": odds_sync.get("requests_used") if odds_sync else None,
            "requestsRemaining": odds_sync.get("requests_remaining") if odds_sync else None,
        },
        "stats": {
            "source": "espn",
            "lastSync": stats_sync,
            "lastStatus": stats_sync.get("status") if stats_sync else None,
            "gamesUpdated": stats_metadata.get("games_upserted"),
            "playerLogsUpdated": stats_metadata.get("logs_upserted"),
        },
        "database": {"connected": True},
        "bridge": bridge_status,
    }


def dashboard(include_secondary: bool = False) -> dict[str, Any]:
    sync = latest_sync("the_odds_api", "success") or latest_sync("the_odds_api")
    markets = None if include_secondary else MAJOR_MARKETS
    clauses: list[str] = []
    params: list[Any] = []
    latest_props_join_filter = ""
    games_params: list[Any] = []
    if sync:
        with connect() as conn:
            has_sync_rows = (
                conn.execute(
                    "SELECT 1 FROM player_prop_snapshots WHERE sync_run_id = ? LIMIT 1",
                    (sync["id"],),
                ).fetchone()
                is not None
            )
        if has_sync_rows:
            clauses.append("pps.sync_run_id = ?")
            params.append(sync["id"])
            latest_props_join_filter = "AND pps.sync_run_id = ?"
            games_params.append(sync["id"])
        else:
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
        skipped = row_to_dict(conn.execute("SELECT COUNT(*) AS skipped_count FROM grading_skips").fetchone())
    return {
        "byLabel": by_label,
        "byMarket": by_market,
        "grading": grading or {"graded_count": 0, "hit_rate": None, "avg_projection_error": None},
        "hitRateByLabel": hit_rate_by_label,
        "hitRateByType": hit_rate_by_type,
        "skipped": skipped or {"skipped_count": 0},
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
    provenance = match_provenance(int(detail["player_id"]))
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
        "match_provenance": provenance,
        "drivers": detail.get("drivers") or [],
        "risks": detail.get("risks") or [],
        "missing_data": detail.get("missing_data") or [],
        "formula": evidence.get("fantasy_scoring")
        or "Projected minutes x weighted per-minute rate; fallback uses market-price proxy when logs are unavailable.",
    }


def projection_audit() -> dict[str, Any]:
    board = dashboard(include_secondary=False)
    props = board["props"]
    model_counts: dict[str, int] = {}
    missing_logs = 0
    low_sample_size = 0
    low_confidence_matches = 0
    sample_sizes: dict[str, int] = {"0": 0, "1-4": 0, "5-9": 0, "10+": 0}
    warnings: list[str] = []
    for prop in props:
        model = prop.get("model_version") or "unknown"
        model_counts[model] = model_counts.get(model, 0) + 1
        provenance = match_provenance(int(prop["player_id"]))
        sample_size = int(provenance.get("logs_sample_size") or 0)
        if sample_size == 0:
            missing_logs += 1
            sample_sizes["0"] += 1
        elif sample_size < 5:
            low_sample_size += 1
            sample_sizes["1-4"] += 1
        elif sample_size < 10:
            sample_sizes["5-9"] += 1
        else:
            sample_sizes["10+"] += 1
        if float(provenance.get("match_confidence") or 0) < 0.85:
            low_confidence_matches += 1
    if missing_logs:
        warnings.append(f"{missing_logs} latest props have no matched player logs.")
    if low_sample_size:
        warnings.append(f"{low_sample_size} latest props have fewer than 5 matched player logs.")
    if low_confidence_matches:
        warnings.append(f"{low_confidence_matches} latest props depend on low-confidence player matching.")
    return {
        "total_latest_props": len(props),
        "model_counts": model_counts,
        "player_history_v1": model_counts.get("player_history_v1", 0),
        "fallback_market_proxy_v0": model_counts.get("fallback_market_proxy_v0", 0),
        "missing_logs": missing_logs,
        "low_sample_size": low_sample_size,
        "low_confidence_matches": low_confidence_matches,
        "sample_size_buckets": sample_sizes,
        "warnings": warnings,
    }
