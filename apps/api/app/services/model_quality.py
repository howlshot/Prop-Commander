from __future__ import annotations

import json
from statistics import mean
from typing import Any

from ..db import connect, rows_to_dicts
from .clv import clv_block
from .closing_lines import closing_lines_summary
from .grading_audit import grading_coverage
from .reconciliation_audit import reconciliation_audit

PROB_BUCKETS = [("<50", None, 0.50), ("50-52", 0.50, 0.52), ("52-54", 0.52, 0.54), ("54-56", 0.54, 0.56), ("56-58", 0.56, 0.58), ("58-60", 0.58, 0.60), ("60+", 0.60, None)]
CONF_BUCKETS = [("<50", None, 50), ("50-59", 50, 60), ("60-69", 60, 70), ("70-79", 70, 80), ("80+", 80, None)]
CONVICTION_BUCKETS = [("<45", None, 45), ("45-57", 45, 58), ("58-69", 58, 70), ("70-79", 70, 80), ("80+", 80, None)]
CORROBORATION_BUCKETS = [("<40", None, 40), ("40-59", 40, 60), ("60-74", 60, 75), ("75+", 75, None)]


def _graded_rows(filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    filters = filters or {}
    clauses: list[str] = []
    params: list[Any] = []
    mapping = {
        "market_type": "pps.prop_type",
        "recommendation": "r.label",
        "readiness": "wi.created_from_readiness_status",
        "model_version": "pp.model_version",
    }
    for key, column in mapping.items():
        if filters.get(key):
            clauses.append(f"{column} = ?")
            params.append(filters[key])
    if filters.get("date_from"):
        clauses.append("o.graded_at >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        clauses.append("o.graded_at <= ?")
        params.append(filters["date_to"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  gr.id AS graded_result_id,
                  gr.hit,
                  gr.projection_error,
                  ABS(gr.projection_error) AS absolute_error,
                  o.actual_value,
                  o.result,
                  o.graded_at,
                  pps.id AS prop_snapshot_id,
                  pps.game_id,
                  pps.player_id,
                  pps.prop_type,
                  pps.bookmaker,
                  pps.line_value,
                  pps.over_price,
                  pps.under_price,
                  pp.model_version,
                  pp.confidence,
                  pp.projected_mean,
                  pp.probability_more,
                  pp.probability_less,
                  pp.prob_over,
                  pp.prob_under,
                  r.label,
                  r.side,
                  wi.created_from_readiness_status AS readiness_status
                FROM graded_results gr
                JOIN outcomes o ON o.id = gr.outcome_id
                JOIN player_prop_snapshots pps ON pps.id = o.prop_snapshot_id
                LEFT JOIN recommendations r ON r.id = gr.recommendation_id
                LEFT JOIN prop_projections pp ON pp.id = r.projection_id
                LEFT JOIN watchlist_items wi ON wi.prop_snapshot_id = pps.id
                {where}
                ORDER BY o.graded_at DESC, gr.id DESC
                """,
                params,
            ).fetchall()
        )


def _probability(row: dict[str, Any]) -> float | None:
    return _probability_with_reason(row)["probability"]


def _probability_with_reason(row: dict[str, Any]) -> dict[str, Any]:
    side = str(row.get("side") or "").upper()
    probability_more = row.get("probability_more")
    probability_less = row.get("probability_less")
    if probability_more is None:
        probability_more = row.get("prob_over")
    if probability_less is None:
        probability_less = row.get("prob_under")
    if side in {"LESS", "UNDER"}:
        return {"probability": probability_less, "reason": None if probability_less is not None else "missing_probability_less", "side": "LESS"}
    if side in {"MORE", "OVER"}:
        return {"probability": probability_more, "reason": None if probability_more is not None else "missing_probability_more", "side": "MORE"}
    fallback = probability_more if probability_more is not None else probability_less
    return {"probability": fallback, "reason": None if fallback is not None else "missing_side_and_probability", "side": None}


def _avg(values: list[float]) -> float | None:
    return round(mean(values), 4) if values else None


def _metric(rows: list[dict[str, Any]], min_count: int = 10) -> dict[str, Any]:
    probs = [float(v) for row in rows if (v := _probability(row)) is not None]
    hits = [float(row["hit"]) for row in rows if row.get("hit") is not None]
    clvs = [
        clv_block(
            game_id=row.get("game_id"),
            player_id=row.get("player_id"),
            prop_type=row.get("prop_type"),
            side=row.get("side"),
            watched_line=row.get("line_value"),
            watched_bookmaker=row.get("bookmaker"),
            watched_over_price=row.get("over_price"),
            watched_under_price=row.get("under_price"),
        )
        for row in rows
    ]
    available_clv = [clv for clv in clvs if clv.get("available")]
    beat = [clv for clv in available_clv if clv.get("beat_closing_line")]
    return {
        "count": len(rows),
        "graded_count": len(rows),
        "hit_rate": _avg(hits),
        "average_projection_error": _avg([float(row["projection_error"]) for row in rows if row.get("projection_error") is not None]),
        "mae": _avg([abs(float(row["projection_error"])) for row in rows if row.get("projection_error") is not None]),
        "average_confidence": _avg([float(row["confidence"]) for row in rows if row.get("confidence") is not None]),
        "average_probability": _avg(probs),
        "calibration_gap": round((_avg(hits) or 0) - (_avg(probs) or 0), 4) if hits and probs else None,
        "clv_available_count": len(available_clv),
        "beat_closing_line_rate": round(len(beat) / len(available_clv), 4) if available_clv else None,
        "average_side_adjusted_clv": _avg([float(clv["side_adjusted_clv"]) for clv in available_clv if clv.get("side_adjusted_clv") is not None]),
        "small_sample_warning": len(rows) < min_count,
    }


def _bucket(rows: list[dict[str, Any]], buckets: list[tuple[str, float | None, float | None]], value_fn, expected_fn=None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for label, low, high in buckets:
        selected = []
        for row in rows:
            value = value_fn(row)
            if value is None:
                continue
            if low is not None and value < low:
                continue
            if high is not None and value >= high:
                continue
            selected.append(row)
        metric = _metric(selected)
        expected = expected_fn(selected) if expected_fn else None
        out.append({"bucket": label, "expected_hit_rate": expected, "actual_hit_rate": metric["hit_rate"], **metric})
    return out


def _segment(rows: list[dict[str, Any]], key: str, min_count: int = 10) -> list[dict[str, Any]]:
    values = sorted({str(row.get(key) or "unknown") for row in rows})
    return [{"key": value, **_metric([row for row in rows if str(row.get(key) or "unknown") == value], min_count=min_count)} for value in values]


def calibration(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = _graded_rows(filters)
    min_count = int((filters or {}).get("min_count") or 10)
    return {
        "summary": _metric(rows, min_count=min_count),
        "probability_buckets": _bucket(rows, PROB_BUCKETS, _probability, lambda selected: _avg([float(v) for row in selected if (v := _probability(row)) is not None])),
        "confidence_buckets": _bucket(rows, CONF_BUCKETS, lambda row: row.get("confidence")),
        "by_recommendation": _segment(rows, "label", min_count=min_count),
        "by_readiness": _segment(rows, "readiness_status", min_count=min_count),
        "by_market_type": _segment(rows, "prop_type", min_count=min_count),
        "by_model_version": _segment(rows, "model_version", min_count=min_count),
        "warnings": ["Treat calibration as directional until each bucket has a meaningful sample."],
    }


def performance(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = _graded_rows(filters)
    min_count = int((filters or {}).get("min_count") or 10)
    return {
        "summary": _metric(rows, min_count=min_count),
        "by_recommendation": _segment(rows, "label", min_count=min_count),
        "by_readiness": _segment(rows, "readiness_status", min_count=min_count),
        "by_market_type": _segment(rows, "prop_type", min_count=min_count),
        "by_model_version": _segment(rows, "model_version", min_count=min_count),
        "by_side": _segment(rows, "side", min_count=min_count),
    }


def _conviction_rows() -> list[dict[str, Any]]:
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                """
                WITH latest_conviction AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM prop_conviction_snapshots
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pcs.*,
                  pps.game_id,
                  pps.player_id,
                  pps.prop_type,
                  pps.bookmaker,
                  pps.line_value,
                  pps.over_price,
                  pps.under_price,
                  COALESCE((
                    SELECT COUNT(*)
                    FROM watchlist_items wi
                    WHERE wi.prop_snapshot_id = pps.id
                       OR wi.watched_prop_snapshot_id = pps.id
                  ), 0) AS watched_count,
                  gr.hit,
                  gr.projection_error
                FROM latest_conviction lc
                JOIN prop_conviction_snapshots pcs ON pcs.id = lc.id
                JOIN player_prop_snapshots pps ON pps.id = pcs.prop_snapshot_id
                LEFT JOIN outcomes o ON o.prop_snapshot_id = pps.id
                LEFT JOIN graded_results gr ON gr.outcome_id = o.id
                ORDER BY pcs.created_at DESC, pcs.id DESC
                """
            ).fetchall()
        )


def _conviction_metric(rows: list[dict[str, Any]], min_count: int = 10) -> dict[str, Any]:
    graded = [row for row in rows if row.get("hit") is not None]
    hits = [float(row["hit"]) for row in graded]
    clvs = [
        clv_block(
            game_id=row.get("game_id"),
            player_id=row.get("player_id"),
            prop_type=row.get("prop_type"),
            side=row.get("model_side"),
            watched_line=row.get("line_value"),
            watched_bookmaker=row.get("bookmaker"),
            watched_over_price=row.get("over_price"),
            watched_under_price=row.get("under_price"),
        )
        for row in rows
    ]
    available_clv = [clv for clv in clvs if clv.get("available")]
    return {
        "count": len(rows),
        "with_conviction": len(rows),
        "watched_count": sum(1 for row in rows if int(row.get("watched_count") or 0) > 0),
        "graded_count": len(graded),
        "hit_rate": _avg(hits),
        "average_projection_error": _avg([float(row["projection_error"]) for row in graded if row.get("projection_error") is not None]),
        "mae": _avg([abs(float(row["projection_error"])) for row in graded if row.get("projection_error") is not None]),
        "clv_available_count": len(available_clv),
        "average_side_adjusted_clv": _avg([float(clv["side_adjusted_clv"]) for clv in available_clv if clv.get("side_adjusted_clv") is not None]),
        "average_conviction": _avg([float(row["conviction_score"]) for row in rows if row.get("conviction_score") is not None]),
        "average_corroboration": _avg([float(row["corroboration_score"]) for row in rows if row.get("corroboration_score") is not None]),
        "average_data_quality": _avg([float(row["data_quality_score"]) for row in rows if row.get("data_quality_score") is not None]),
        "small_sample_warning": len(graded) < min_count,
    }


def _conviction_bucket(rows: list[dict[str, Any]], buckets: list[tuple[str, float | None, float | None]], key: str) -> list[dict[str, Any]]:
    output = []
    for label, low, high in buckets:
        selected = []
        for row in rows:
            value = row.get(key)
            if value is None:
                continue
            value = float(value)
            if low is not None and value < low:
                continue
            if high is not None and value >= high:
                continue
            selected.append(row)
        output.append({"bucket": label, **_conviction_metric(selected)})
    return output


def _conviction_segment(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    values = sorted({str(row.get(key) or "unknown") for row in rows})
    return [{"key": value, **_conviction_metric([row for row in rows if str(row.get(key) or "unknown") == value])} for value in values]


def _availability_segment_key(row: dict[str, Any]) -> str:
    status = str(row.get("availability_status") or "").lower()
    source = str(row.get("availability_source") or "").lower()
    freshness = str(row.get("availability_freshness") or "").lower()
    policy_default = bool(row.get("availability_policy_default"))
    if not status and not source and not freshness:
        return "missing"
    if status in {"out", "inactive"}:
        return "out_or_inactive"
    if status in {"questionable", "doubtful"}:
        return status
    if freshness == "stale":
        return "stale"
    if status in {"unknown"}:
        return "unknown"
    if policy_default or freshness == "policy_default" or source == "availability_default_policy":
        return "policy_default_available"
    if status == "available" and source in {"manual", "manual_review", "user", "settings"}:
        return "manual_available"
    if status == "available":
        return "official_available"
    return "missing"


def _conviction_availability_segments(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = [
        "policy_default_available",
        "manual_available",
        "official_available",
        "questionable",
        "doubtful",
        "out_or_inactive",
        "unknown",
        "stale",
        "missing",
    ]
    grouped: dict[str, list[dict[str, Any]]] = {key: [] for key in keys}
    for row in rows:
        grouped.setdefault(_availability_segment_key(row), []).append(row)
    return [{"key": key, **_conviction_metric(grouped.get(key, []))} for key in keys]


def _data_quality_label(score: Any) -> str:
    value = float(score or 0)
    if value >= 80:
        return "high"
    if value >= 60:
        return "medium"
    if value >= 40:
        return "low"
    return "blocked"


def conviction_analytics() -> dict[str, Any]:
    rows = _conviction_rows()
    for row in rows:
        row["data_quality_label"] = _data_quality_label(row.get("data_quality_score"))
    signals: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        try:
            parsed = json.loads(row.get("signals_json") or "[]")
        except json.JSONDecodeError:
            parsed = []
        for signal in parsed:
            signals.setdefault(str(signal.get("name") or "unknown"), []).append(row)
    with connect() as conn:
        total_props = int(conn.execute("SELECT COUNT(*) FROM player_prop_snapshots").fetchone()[0] or 0)
        graded_total = int(conn.execute("SELECT COUNT(*) FROM graded_results").fetchone()[0] or 0)
        graded_with_conviction = int(
            conn.execute(
                """
                SELECT COUNT(DISTINCT gr.id)
                FROM graded_results gr
                JOIN outcomes o ON o.id = gr.outcome_id
                JOIN prop_conviction_snapshots pcs ON pcs.prop_snapshot_id = o.prop_snapshot_id
                """
            ).fetchone()[0]
            or 0
        )
    summary = _conviction_metric(rows)
    summary.update(
        {
            "total_prop_snapshots": total_props,
            "with_conviction": len(rows),
            "coverage_rate": (len(rows) / total_props) if total_props else 0.0,
            "graded_total": graded_total,
            "graded_with_conviction": graded_with_conviction,
            "graded_conviction_coverage_rate": (graded_with_conviction / graded_total) if graded_total else 0.0,
        }
    )
    return {
        "summary": summary,
        "by_conviction_label": _conviction_segment(rows, "conviction_label"),
        "by_conviction_bucket": _conviction_bucket(rows, CONVICTION_BUCKETS, "conviction_score"),
        "by_corroboration_bucket": _conviction_bucket(rows, CORROBORATION_BUCKETS, "corroboration_score"),
        "by_data_quality_label": _conviction_segment(rows, "data_quality_label"),
        "by_availability_segment": _conviction_availability_segments(rows),
        "by_signal": [{"key": key, **_conviction_metric(value)} for key, value in sorted(signals.items())],
        "warnings": [
            "Conviction analytics only include props with stored conviction snapshots.",
            "Historical rows may be current-context snapshots unless captured at decision time.",
            "Availability-source segmentation starts with v0.7.3; older conviction snapshots are reported as missing coverage.",
            "Treat buckets as directional until sample sizes are meaningful.",
        ],
    }


def model_quality_status() -> dict[str, Any]:
    coverage = grading_coverage()
    closing = closing_lines_summary()
    reconcile = reconciliation_audit()
    perf = performance()
    probability = probability_coverage()
    clv = clv_readiness()
    next_action = "Need more graded results before trusting calibration."
    if reconcile["summary"]["unlinked_odds_games"]:
        next_action = "Run game reconciliation or manually link prop-bearing games."
    elif closing["summary"]["available"] == 0:
        next_action = "Compute closing-line proxies."
    elif coverage["summary"]["ungraded"]:
        next_action = "Grade final games and inspect skipped reasons."
    elif clv["summary"]["graded_with_closing"] == 0:
        next_action = "Create overlap by computing closing proxies before grading future final games."
    return {
        "grading_coverage": coverage["summary"],
        "closing_lines": closing["summary"],
        "reconciliation": reconcile["summary"],
        "performance": perf["summary"],
        "probability_coverage": probability["summary"],
        "clv_readiness": clv["summary"],
        "next_action": next_action,
    }


def probability_coverage(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = _graded_rows(filters)
    reasons: dict[str, int] = {}
    examples: list[dict[str, Any]] = []
    with_probability = 0
    for row in rows:
        result = _probability_with_reason(row)
        if result["probability"] is not None:
            with_probability += 1
            continue
        reason = str(result["reason"] or "unknown")
        reasons[reason] = reasons.get(reason, 0) + 1
        if len(examples) < 25:
            examples.append(
                {
                    "prop_snapshot_id": row.get("prop_snapshot_id"),
                    "prop_type": row.get("prop_type"),
                    "recommendation": row.get("label"),
                    "side": row.get("side"),
                    "reason": reason,
                }
            )
    total = len(rows)
    return {
        "summary": {
            "graded_rows": total,
            "with_probability": with_probability,
            "missing_probability": total - with_probability,
            "coverage_rate": (with_probability / total) if total else 0.0,
        },
        "missing_reasons": [{"reason": key, "count": value} for key, value in sorted(reasons.items(), key=lambda item: item[1], reverse=True)],
        "examples": examples,
    }


def clv_readiness() -> dict[str, Any]:
    with connect() as conn:
        summary = conn.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM closing_line_snapshots WHERE closing_prop_snapshot_id IS NOT NULL) AS closing_snapshots,
              (SELECT COUNT(*) FROM graded_results) AS graded_results,
              (SELECT COUNT(*)
                 FROM graded_results gr
                 JOIN outcomes o ON o.id = gr.outcome_id
                 JOIN player_prop_snapshots pps ON pps.id = o.prop_snapshot_id
                 JOIN closing_line_snapshots cls
                   ON cls.game_id = pps.game_id
                  AND cls.player_id = pps.player_id
                  AND cls.prop_type = pps.prop_type
                  AND cls.closing_prop_snapshot_id IS NOT NULL
              ) AS graded_with_closing,
              (SELECT COUNT(*) FROM watchlist_items WHERE status = 'active') AS watchlist_items,
              (SELECT COUNT(*)
                 FROM watchlist_items wi
                 JOIN closing_line_snapshots cls
                   ON cls.game_id = wi.game_id
                  AND cls.player_id = wi.player_id
                  AND cls.prop_type = wi.prop_type
                  AND cls.closing_prop_snapshot_id IS NOT NULL
                WHERE wi.status = 'active'
              ) AS watchlist_with_closing
            """
        ).fetchone()
    closing_snapshots = int(summary["closing_snapshots"] or 0)
    graded_results = int(summary["graded_results"] or 0)
    graded_with_closing = int(summary["graded_with_closing"] or 0)
    watchlist_items = int(summary["watchlist_items"] or 0)
    watchlist_with_closing = int(summary["watchlist_with_closing"] or 0)
    missing_reasons: list[dict[str, Any]] = []
    if closing_snapshots == 0:
        missing_reasons.append({"reason": "closing_proxies_not_computed", "count": graded_results})
    elif graded_results and graded_with_closing == 0:
        missing_reasons.append({"reason": "graded_rows_do_not_overlap_closing_proxies", "count": graded_results})
    if watchlist_items and watchlist_with_closing == 0:
        missing_reasons.append({"reason": "watchlist_items_do_not_overlap_closing_proxies", "count": watchlist_items})
    next_actions: list[str] = []
    if closing_snapshots == 0:
        next_actions.append("Compute closing-line proxies after refreshing current board.")
    if graded_with_closing == 0:
        next_actions.append("Grade finished games after current-board games are final and closing proxies exist.")
    if watchlist_items == 0:
        next_actions.append("Watch selected props before games lock to create CLV tracking samples.")
    return {
        "summary": {
            "closing_snapshots": closing_snapshots,
            "graded_results": graded_results,
            "graded_with_closing": graded_with_closing,
            "watchlist_items": watchlist_items,
            "watchlist_with_closing": watchlist_with_closing,
            "overlap_rate": (graded_with_closing / graded_results) if graded_results else 0.0,
        },
        "missing_reasons": missing_reasons,
        "next_actions": next_actions,
    }
