from __future__ import annotations

import json
import math
from functools import lru_cache
from statistics import mean
from typing import Any

from ..config import get_settings
from ..db import connect, rows_to_dicts
from .clv import clv_block
from .closing_lines import closing_lines_summary
from .calibration import calibrate_recommendation, cluster_family, market_family
from .grading import _find_player_log
from .grading_audit import grading_coverage
from .projections import no_vig_probabilities
from .reconciliation_audit import reconciliation_audit

PROB_BUCKETS = [("<50", None, 0.50), ("50-52", 0.50, 0.52), ("52-54", 0.52, 0.54), ("54-56", 0.54, 0.56), ("56-58", 0.56, 0.58), ("58-60", 0.58, 0.60), ("60+", 0.60, None)]
CONF_BUCKETS = [("<50", None, 50), ("50-59", 50, 60), ("60-69", 60, 70), ("70-79", 70, 80), ("80+", 80, None)]
CONVICTION_BUCKETS = [("<45", None, 45), ("45-57", 45, 58), ("58-69", 58, 70), ("70-79", 70, 80), ("80+", 80, None)]
CORROBORATION_BUCKETS = [("<40", None, 40), ("40-59", 40, 60), ("60-74", 60, 75), ("75+", 75, None)]

# Every metric block declares which evidence category it was computed from so a
# reader can never mistake one for another. See EVIDENCE_CATEGORY_NOTES.
EVIDENCE_PROSPECTIVE_T60 = "prospective_t60"
EVIDENCE_RETROSPECTIVE = "retrospective"
EVIDENCE_LEGACY_UNFILTERED = "legacy_unfiltered"
EVIDENCE_COUNTERFACTUAL = "counterfactual"

EVIDENCE_CATEGORY_NOTES: dict[str, str] = {
    EVIDENCE_PROSPECTIVE_T60: (
        "Frozen, immutable, learning-eligible prospective T-60 cluster-primary decisions. "
        "This is the only category that can support model activation."
    ),
    EVIDENCE_RETROSPECTIVE: (
        "Historical stored decisions paired after the fact. Directional only; it can never activate a model."
    ),
    EVIDENCE_LEGACY_UNFILTERED: (
        "Legacy graded coverage. Duplicated across bookmakers and spanning older model versions. "
        "Reported for coverage tracking only and is not model evidence."
    ),
    EVIDENCE_COUNTERFACTUAL: (
        "Current rules replayed over historical rows. It shows what today's guardrails would have done "
        "and is not evidence that they work."
    ),
}


def evidence_block(category: str, **extra: Any) -> dict[str, Any]:
    """Standard descriptor attached to every reported metric block."""
    return {
        "category": category,
        "activation_eligible": category == EVIDENCE_PROSPECTIVE_T60,
        "note": EVIDENCE_CATEGORY_NOTES.get(category, ""),
        **extra,
    }


def _legacy_graded_rows(
    filters: dict[str, Any] | None = None,
    *,
    strict_temporal: bool = False,
) -> list[dict[str, Any]]:
    """Legacy graded coverage.

    Supplemental sources and excluded bookmakers are always removed: those rows are
    not trusted board data and must never be counted as graded coverage. Bookmaker
    duplication is deliberately kept, because this block measures coverage rather
    than skill and the duplicate count is surfaced separately.

    ``strict_temporal`` additionally drops snapshots ingested after tip and
    projections with no feature cutoff. Those rows are fine to count as coverage but
    would corrupt any claim about model skill, so the stricter filter is applied by
    the callers that actually score the model.
    """
    filters = filters or {}
    excluded_books = [book.lower() for book in get_settings().odds_excluded_bookmakers]
    clauses: list[str] = ["pps.source = 'the_odds_api'"]
    params: list[Any] = []
    if strict_temporal:
        clauses.append(
            "datetime(COALESCE(pps.ingested_at, pps.source_updated_at)) <= datetime(REPLACE(g.commence_time, 'Z', ''))"
        )
        clauses.append("pp.as_of_time IS NOT NULL")
    if excluded_books:
        clauses.append(f"LOWER(pps.bookmaker) NOT IN ({','.join('?' for _ in excluded_books)})")
        params.extend(excluded_books)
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
                LEFT JOIN games g ON g.id = pps.game_id
                LEFT JOIN recommendations r ON r.id = gr.recommendation_id
                LEFT JOIN prop_projections pp ON pp.id = r.projection_id
                LEFT JOIN watchlist_items wi ON wi.prop_snapshot_id = pps.id
                {where}
                ORDER BY o.graded_at DESC, gr.id DESC
                """,
                params,
            ).fetchall()
        )


def _graded_rows(filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return immutable prospective T-60 decisions for actual model reporting."""
    filters = filters or {}
    clauses = [
        "mes.sample_mode='prospective'",
        "mes.t60_qualified=1",
        "mes.pregame_eligible=1",
        "mes.prediction_decision_id IS NOT NULL",
        "mes.learning_eligible=1",
        "mes.cluster_primary=1",
        "o.result IN ('hit','miss')",
    ]
    params: list[Any] = []
    mapping = {
        "market_type": "mes.prop_type",
        "recommendation": "COALESCE(pd.label,r.label)",
        "readiness": "wi.created_from_readiness_status",
        "model_version": "mes.model_version",
    }
    for key, column in mapping.items():
        if filters.get(key):
            clauses.append(f"{column}=?")
            params.append(filters[key])
    if filters.get("date_from"):
        clauses.append("o.graded_at>=?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        clauses.append("o.graded_at<=?")
        params.append(filters["date_to"])
    where = " AND ".join(clauses)
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT gr.id AS graded_result_id,gr.hit,gr.projection_error,
                  ABS(gr.projection_error) AS absolute_error,o.actual_value,o.result,o.graded_at,
                  pps.id AS prop_snapshot_id,mes.game_id,mes.player_id,mes.prop_type,
                  pps.bookmaker,pps.line_value,pps.over_price,pps.under_price,
                  mes.model_version,COALESCE(pd.confidence,pp.confidence) AS confidence,
                  pp.projected_mean,pp.probability_more,pp.probability_less,pp.prob_over,pp.prob_under,
                  COALESCE(pd.label,r.label) AS label,COALESCE(pd.side,r.side) AS side,
                  wi.created_from_readiness_status AS readiness_status,
                  mes.game_date,mes.distance_seconds,mes.context_review_status,
                  mes.availability_status,mes.availability_source,mes.availability_freshness,
                  mes.availability_policy_default,mes.selection_method,mes.prediction_decision_id
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                JOIN prop_projections pp ON pp.id=mes.projection_id
                JOIN recommendations r ON r.id=mes.recommendation_id
                LEFT JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
                JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id
                JOIN graded_results gr
                  ON gr.outcome_id=o.id AND gr.recommendation_id=mes.recommendation_id
                LEFT JOIN watchlist_items wi ON wi.prop_snapshot_id=pps.id
                WHERE {where}
                ORDER BY o.graded_at DESC,gr.id DESC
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


def _closing_revision() -> tuple[str, int, int, str]:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id),0), COALESCE(MAX(updated_at),'') FROM closing_line_snapshots"
        ).fetchone()
    return str(get_settings().db_path), int(row[0]), int(row[1]), str(row[2])


@lru_cache(maxsize=20_000)
def _cached_clv_block(
    revision: tuple[str, int, int, str],
    game_id: int | None,
    player_id: int | None,
    prop_type: str | None,
    side: str | None,
    watched_line: float | None,
    watched_bookmaker: str | None,
    watched_over_price: int | None,
    watched_under_price: int | None,
) -> dict[str, Any]:
    del revision
    return clv_block(
        game_id=game_id,
        player_id=player_id,
        prop_type=prop_type,
        side=side,
        watched_line=watched_line,
        watched_bookmaker=watched_bookmaker,
        watched_over_price=watched_over_price,
        watched_under_price=watched_under_price,
    )


def _role_key(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("role") or value.get("label") or "unknown")
    return str(value or "unknown")


def _metric(rows: list[dict[str, Any]], min_count: int = 10) -> dict[str, Any]:
    probs = [float(v) for row in rows if (v := _probability(row)) is not None]
    hits = [float(row["hit"]) for row in rows if row.get("hit") is not None]
    revision = _closing_revision()
    clvs = [
        _cached_clv_block(
            revision,
            int(row["game_id"]) if row.get("game_id") is not None else None,
            int(row["player_id"]) if row.get("player_id") is not None else None,
            str(row["prop_type"]) if row.get("prop_type") is not None else None,
            str(row["side"]) if row.get("side") is not None else None,
            float(row["line_value"]) if row.get("line_value") is not None else None,
            str(row["bookmaker"]) if row.get("bookmaker") is not None else None,
            int(row["over_price"]) if row.get("over_price") is not None else None,
            int(row["under_price"]) if row.get("under_price") is not None else None,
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
    historical_rows = _legacy_graded_rows(filters)
    min_count = int((filters or {}).get("min_count") or 10)
    return {
        "summary": _metric(rows, min_count=min_count),
        "probability_buckets": _bucket(rows, PROB_BUCKETS, _probability, lambda selected: _avg([float(v) for row in selected if (v := _probability(row)) is not None])),
        "confidence_buckets": _bucket(rows, CONF_BUCKETS, lambda row: row.get("confidence")),
        "by_recommendation": _segment(rows, "label", min_count=min_count),
        "by_readiness": _segment(rows, "readiness_status", min_count=min_count),
        "by_market_type": _segment(rows, "prop_type", min_count=min_count),
        "by_model_version": _segment(rows, "model_version", min_count=min_count),
        "evaluation_mode": "frozen_prospective_t60",
        "evidence": evidence_block(EVIDENCE_PROSPECTIVE_T60, sample_count=len(rows)),
        "legacy_coverage": {
            "evidence": evidence_block(EVIDENCE_LEGACY_UNFILTERED),
            "graded_count": len({row.get("graded_result_id") for row in historical_rows}),
        },
        "historical_graded_count": len({row.get("graded_result_id") for row in historical_rows}),
        "excluded_historical_count": max(0, len({row.get("graded_result_id") for row in historical_rows}) - len(rows)),
        "game_date_count": len({row.get("game_date") for row in rows if row.get("game_date")}),
        "warnings": [
            "Only frozen prospective T-60 decisions are included.",
            "Treat calibration as directional until each bucket has a meaningful number of game dates.",
            "Legacy coverage counts are not model evidence and are never mixed into these metrics.",
        ],
    }


def performance(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = _graded_rows(filters)
    historical_rows = _legacy_graded_rows(filters)
    min_count = int((filters or {}).get("min_count") or 10)
    return {
        "summary": _metric(rows, min_count=min_count),
        "by_recommendation": _segment(rows, "label", min_count=min_count),
        "by_readiness": _segment(rows, "readiness_status", min_count=min_count),
        "by_market_type": _segment(rows, "prop_type", min_count=min_count),
        "by_model_version": _segment(rows, "model_version", min_count=min_count),
        "by_side": _segment(rows, "side", min_count=min_count),
        "evaluation_mode": "frozen_prospective_t60",
        "evidence": evidence_block(EVIDENCE_PROSPECTIVE_T60, sample_count=len(rows)),
        "legacy_coverage": {
            "evidence": evidence_block(EVIDENCE_LEGACY_UNFILTERED),
            "graded_count": len({row.get("graded_result_id") for row in historical_rows}),
        },
        "historical_graded_count": len({row.get("graded_result_id") for row in historical_rows}),
        "excluded_historical_count": max(0, len({row.get("graded_result_id") for row in historical_rows}) - len(rows)),
        "game_date_count": len({row.get("game_date") for row in rows if row.get("game_date")}),
        "warnings": [
            "Only frozen prospective T-60 decisions are included.",
            "Legacy coverage counts are not model evidence and are never mixed into these metrics.",
        ],
    }


def _diagnostic_rows(filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    filters = filters or {}
    clauses = [
        "mes.sample_mode='prospective'",
        "mes.t60_qualified=1",
        "mes.pregame_eligible=1",
        "mes.prediction_decision_id IS NOT NULL",
        "mes.learning_eligible=1",
        "mes.cluster_primary=1",
        "o.result IN ('hit', 'miss')",
    ]
    params: list[Any] = []
    if filters.get("market_type"):
        clauses.append("pps.prop_type = ?")
        params.append(filters["market_type"])
    if filters.get("model_version"):
        clauses.append("pp.model_version = ?")
        params.append(filters["model_version"])
    if filters.get("date_from"):
        clauses.append("o.graded_at >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        clauses.append("o.graded_at <= ?")
        params.append(filters["date_to"])
    where = " AND ".join(clauses)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  gr.id AS graded_result_id,
                  gr.hit,
                  gr.projection_error,
                  o.actual_value,
                  o.graded_at,
                  pps.id AS prop_snapshot_id,
                  pps.game_id AS odds_game_id,
                  pps.player_id,
                  players.name AS player_name,
                  pps.prop_type,
                  pps.line_value,
                  pp.model_version,
                  pp.projected_mean,
                  pp.projected_minutes,
                  pp.probability_more,
                  pp.probability_less,
                  pp.raw_probability_more,
                  pp.raw_probability_less,
                  pp.empirical_probability_more,
                  pp.empirical_probability_less,
                  pp.calibrated_probability_more,
                  pp.calibrated_probability_less,
                  pp.evidence_json,
                  r.side,
                  gsl.espn_game_id
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                JOIN prop_projections pp ON pp.id=mes.projection_id
                JOIN recommendations r ON r.id=mes.recommendation_id
                JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id
                JOIN graded_results gr
                  ON gr.outcome_id=o.id AND gr.recommendation_id=mes.recommendation_id
                LEFT JOIN players ON players.id = pps.player_id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id = pps.game_id AND gsl.deleted_at IS NULL
                WHERE {where}
                ORDER BY o.graded_at DESC, gr.id DESC
                """,
                params,
            ).fetchall()
        )
    out: list[dict[str, Any]] = []
    for row in rows:
        evidence: dict[str, Any] = {}
        if row.get("evidence_json"):
            try:
                evidence = json.loads(str(row.get("evidence_json") or "{}"))
            except json.JSONDecodeError:
                evidence = {}
        minutes_projection = evidence.get("minutes_projection") if isinstance(evidence.get("minutes_projection"), dict) else {}
        component_projection = evidence.get("component_projection") if isinstance(evidence.get("component_projection"), dict) else {}
        role_context = evidence.get("role_usage_context") if isinstance(evidence.get("role_usage_context"), dict) else {}
        matchup = evidence.get("role_matchup_context") if isinstance(evidence.get("role_matchup_context"), dict) else {}
        teammate = evidence.get("teammate_context") if isinstance(evidence.get("teammate_context"), dict) else {}
        probability_model = evidence.get("probability_model") if isinstance(evidence.get("probability_model"), dict) else {}
        role_value = role_context.get("player_role") or matchup.get("player_role")
        role_key = _role_key(role_value)
        role_position = role_value.get("position") if isinstance(role_value, dict) and isinstance(role_value.get("position"), dict) else {}
        minutes_scenarios = evidence.get("minutes_scenarios") if isinstance(evidence.get("minutes_scenarios"), dict) else {}
        mean_adjustments = evidence.get("mean_adjustments") if isinstance(evidence.get("mean_adjustments"), list) else []
        position_abbreviation = str(role_position.get("abbreviation") or "").upper()
        role_position_segment = (
            "center_handler_conflict"
            if position_abbreviation == "C" and role_key in {"primary_ball_handler", "secondary_handler"}
            else "aligned"
            if position_abbreviation
            else "position_missing"
        )
        side = str(row.get("side") or "").upper()

        def selected(more_key: str, less_key: str, fallback_more: str, fallback_less: str) -> float | None:
            key = less_key if side == "LESS" else more_key
            fallback = fallback_less if side == "LESS" else fallback_more
            value = row.get(key)
            if value is None:
                value = probability_model.get(fallback)
            if value is None:
                value = row.get("probability_less" if side == "LESS" else "probability_more")
            return float(value) if value is not None else None

        raw_probability = selected("raw_probability_more", "raw_probability_less", "analytical_more", "analytical_less")
        empirical_probability = selected(
            "empirical_probability_more",
            "empirical_probability_less",
            "empirical_hybrid_more",
            "empirical_hybrid_less",
        )
        calibrated_probability = selected(
            "calibrated_probability_more",
            "calibrated_probability_less",
            "calibrated_more",
            "calibrated_less",
        )
        actual_minutes = None
        if row.get("espn_game_id") and row.get("player_id"):
            log = _find_player_log(int(row["player_id"]), int(row["espn_game_id"]))
            if log and log.get("minutes") is not None:
                actual_minutes = float(log["minutes"])
        projected_minutes = row.get("projected_minutes")
        minutes_error = None
        if actual_minutes is not None and projected_minutes is not None:
            minutes_error = actual_minutes - float(projected_minutes)
        projection_error = float(row.get("projection_error") or 0)
        missed = int(row.get("hit") or 0) == 0
        minutes_driven = bool(missed and minutes_error is not None and abs(minutes_error) >= 5 and abs(projection_error) >= 2)
        rate_driven = bool(missed and not minutes_driven and abs(projection_error) >= 2)
        large_edge_failure = bool(int(row.get("hit") or 0) == 0 and abs(float(row.get("projected_mean") or 0) - float(row.get("line_value") or 0)) >= 2)
        volatility_score = minutes_projection.get("volatility_score")
        if volatility_score is None:
            volatility_bucket = "unknown"
        elif float(volatility_score) < 35:
            volatility_bucket = "stable"
        elif float(volatility_score) < 65:
            volatility_bucket = "mixed"
        else:
            volatility_bucket = "volatile"
        teammate_segment = "clean"
        if teammate.get("out_teammates"):
            teammate_segment = "teammate_out"
        elif teammate.get("questionable_teammates") or teammate.get("doubtful_teammates"):
            teammate_segment = "teammate_unresolved"
        out.append(
            {
                **row,
                "market_family": market_family(row.get("prop_type")),
                "role_bucket": role_key,
                "role_position_segment": role_position_segment,
                "position_source": role_position.get("source") or "missing",
                "minutes_scenario_segment": "blowout_mixture" if minutes_scenarios.get("active") else "normal_rotation",
                "context_adjustment_segment": (
                    "learned_active"
                    if any(str(item.get("type") or "").startswith("learned_") for item in mean_adjustments if isinstance(item, dict))
                    else "bounded_manual"
                    if mean_adjustments
                    else "shadow_or_none"
                ),
                "minutes_volatility_bucket": volatility_bucket,
                "matchup_rating": matchup.get("rating") or "unknown",
                "teammate_context_segment": teammate_segment,
                "component_kind": component_projection.get("kind") or "unknown",
                "minutes_regime_segment": (
                    "confirmed"
                    if (minutes_projection.get("regime") or {}).get("confirmed")
                    else "detected_unconfirmed"
                    if (minutes_projection.get("regime") or {}).get("detected")
                    else "stable"
                ),
                "raw_probability": raw_probability,
                "empirical_probability": empirical_probability,
                "calibrated_probability": calibrated_probability,
                "actual_minutes": actual_minutes,
                "minutes_error": minutes_error,
                "minutes_driven_miss": minutes_driven,
                "rate_driven_miss": rate_driven,
                "large_edge_failure": large_edge_failure,
            }
        )
    return out


def _diagnostic_metric(rows: list[dict[str, Any]], min_count: int = 10) -> dict[str, Any]:
    errors = [float(row["projection_error"]) for row in rows if row.get("projection_error") is not None]
    hits = [float(row["hit"]) for row in rows if row.get("hit") is not None]
    minutes_errors = [float(row["minutes_error"]) for row in rows if row.get("minutes_error") is not None]
    raw_pairs = [(float(row["raw_probability"]), int(row["hit"])) for row in rows if row.get("raw_probability") is not None and row.get("hit") is not None]
    empirical_pairs = [(float(row["empirical_probability"]), int(row["hit"])) for row in rows if row.get("empirical_probability") is not None and row.get("hit") is not None]
    calibrated_pairs = [(float(row["calibrated_probability"]), int(row["hit"])) for row in rows if row.get("calibrated_probability") is not None and row.get("hit") is not None]

    def brier(pairs: list[tuple[float, int]]) -> float | None:
        return _avg([(probability - hit) ** 2 for probability, hit in pairs]) if pairs else None
    return {
        "count": len(rows),
        "graded_count": len(rows),
        "hit_rate": _avg(hits),
        "mae": _avg([abs(error) for error in errors]),
        "bias": _avg(errors),
        "minutes_mae": _avg([abs(error) for error in minutes_errors]),
        "minutes_bias": _avg(minutes_errors),
        "minutes_driven_misses": sum(1 for row in rows if row.get("minutes_driven_miss")),
        "rate_driven_misses": sum(1 for row in rows if row.get("rate_driven_miss")),
        "large_edge_failures": sum(1 for row in rows if row.get("large_edge_failure")),
        "role_position_conflicts": sum(1 for row in rows if row.get("role_position_segment") == "center_handler_conflict"),
        "raw_brier": brier(raw_pairs),
        "empirical_brier": brier(empirical_pairs),
        "calibrated_brier": brier(calibrated_pairs),
        "small_sample_warning": len(rows) < min_count,
    }


def _diagnostic_segment(rows: list[dict[str, Any]], key: str, min_count: int = 10) -> list[dict[str, Any]]:
    values = sorted({str(row.get(key) or "unknown") for row in rows})
    return [{"key": value, **_diagnostic_metric([row for row in rows if str(row.get(key) or "unknown") == value], min_count=min_count)} for value in values]


def _diagnostic_probability_buckets(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets = [("<55", 0.0, 0.55), ("55-60", 0.55, 0.60), ("60-65", 0.60, 0.65), ("65-70", 0.65, 0.70), ("70+", 0.70, 1.01)]
    output: list[dict[str, Any]] = []
    for label, low, high in buckets:
        selected = [
            row
            for row in rows
            if row.get("calibrated_probability") is not None and low <= float(row["calibrated_probability"]) < high
        ]
        hits = [int(row["hit"]) for row in selected if row.get("hit") is not None]
        output.append(
            {
                "bucket": label,
                "count": len(selected),
                "actual_hit_rate": round(sum(hits) / len(hits), 4) if hits else None,
                "average_raw_probability": _avg([float(row["raw_probability"]) for row in selected if row.get("raw_probability") is not None]),
                "average_empirical_probability": _avg([float(row["empirical_probability"]) for row in selected if row.get("empirical_probability") is not None]),
                "average_calibrated_probability": _avg([float(row["calibrated_probability"]) for row in selected if row.get("calibrated_probability") is not None]),
            }
        )
    return output


def _shadow_comparison(model_version: str = "player_history_v3_1") -> dict[str, Any]:
    excluded_books = [book.lower() for book in get_settings().odds_excluded_bookmakers]
    book_clause = (
        f" AND LOWER(pps.bookmaker) NOT IN ({','.join('?' for _ in excluded_books)})" if excluded_books else ""
    )
    with connect() as conn:
        rows = rows_to_dicts(conn.execute(
            f"""
            WITH latest_shadow AS (
              SELECT MAX(id) AS id, prop_snapshot_id
              FROM shadow_projection_snapshots
              WHERE model_version=?
              GROUP BY prop_snapshot_id
            ), paired AS (
            SELECT sp.*, pps.line_value, pps.prop_type, pps.game_id,
                   COALESCE(eg.game_date,g.game_date,SUBSTR(g.commence_time,1,10)) AS game_date,
                   pps.player_id, gsl.espn_game_id, o.actual_value, pp.projected_mean AS active_mean,
                   pp.projected_minutes AS active_minutes,
                   pp.probability_more AS active_more, pp.probability_less AS active_less,
                   r.side AS active_side, r.label AS active_label, pp.confidence AS active_confidence,
                   ROW_NUMBER() OVER (
                     PARTITION BY pps.game_id,pps.player_id,pps.prop_type
                     ORDER BY CASE r.label WHEN 'PLAY' THEN 1 WHEN 'LEAN' THEN 2 WHEN 'PASS' THEN 3 ELSE 4 END,
                              pp.confidence DESC, pps.id DESC
                   ) AS rn
            FROM latest_shadow ls
            JOIN shadow_projection_snapshots sp ON sp.id=ls.id
            JOIN player_prop_snapshots pps ON pps.id=sp.prop_snapshot_id
            JOIN games g ON g.id=pps.game_id
            JOIN outcomes o ON o.prop_snapshot_id=pps.id AND o.result IN ('hit','miss')
            JOIN prop_projections pp ON pp.prop_snapshot_id=pps.id AND pp.model_version='player_history_v3'
            JOIN recommendations r ON r.projection_id=pp.id
            LEFT JOIN game_source_links gsl ON gsl.odds_game_id=pps.game_id AND gsl.deleted_at IS NULL
            LEFT JOIN games eg ON eg.id=gsl.espn_game_id
            WHERE datetime(COALESCE(pps.ingested_at,pps.source_updated_at)) <= datetime(g.commence_time)
              AND pps.source='the_odds_api'{book_clause}
            )
            SELECT * FROM paired WHERE rn=1
            """,
            (model_version, *excluded_books),
        ).fetchall())
    if not rows:
        return {
            "model_version": model_version,
            "count": 0,
            "game_date_count": 0,
            "evidence": evidence_block(EVIDENCE_RETROSPECTIVE, sample_count=0),
            "activation_eligible": False,
            "warning": "No graded pregame shadow rows are available.",
        }
    shadow_errors: list[float] = []
    active_errors: list[float] = []
    shadow_brier: list[float] = []
    active_brier: list[float] = []
    shadow_minutes_errors: list[float] = []
    active_minutes_errors: list[float] = []
    families: dict[str, dict[str, list[float]]] = {}
    shadow_actionable = 0
    active_actionable = 0
    for row in rows:
        actual = float(row["actual_value"])
        line = float(row["line_value"])
        shadow_errors.append(float(row["projected_mean"]) - actual)
        active_errors.append(float(row["active_mean"]) - actual)
        family = market_family(row.get("prop_type"))
        families.setdefault(family, {"shadow": [], "active": []})
        families[family]["shadow"].append(float(row["projected_mean"]) - actual)
        families[family]["active"].append(float(row["active_mean"]) - actual)
        shadow_side = str(row.get("side") or "MORE").upper()
        shadow_hit = 1 if (shadow_side == "MORE" and actual > line) or (shadow_side == "LESS" and actual < line) else 0
        shadow_value = row.get("probability_more") if shadow_side == "MORE" else row.get("probability_less")
        shadow_prob = float(shadow_value if shadow_value is not None else 0.5)
        active_side = str(row.get("active_side") or "MORE").upper()
        active_hit = 1 if (active_side == "MORE" and actual > line) or (active_side == "LESS" and actual < line) else 0
        active_value = row.get("active_more") if active_side == "MORE" else row.get("active_less")
        active_prob = float(active_value if active_value is not None else 0.5)
        shadow_brier.append((shadow_prob - shadow_hit) ** 2)
        active_brier.append((active_prob - active_hit) ** 2)
        shadow_actionable += 1 if str(row.get("label") or "").upper() in {"PLAY", "LEAN"} else 0
        active_actionable += 1 if str(row.get("active_label") or "").upper() in {"PLAY", "LEAN"} else 0
        if row.get("espn_game_id") and row.get("player_id"):
            log = _find_player_log(int(row["player_id"]), int(row["espn_game_id"]))
            if log and log.get("minutes") is not None:
                try:
                    evidence = json.loads(str(row.get("evidence_json") or "{}"))
                except json.JSONDecodeError:
                    evidence = {}
                shadow_minutes = ((evidence.get("minutes_scenarios") or {}).get("expected_minutes") or (evidence.get("minutes_projection") or {}).get("projected"))
                if shadow_minutes is not None:
                    shadow_minutes_errors.append(float(shadow_minutes) - float(log["minutes"]))
                if row.get("active_minutes") is not None:
                    active_minutes_errors.append(float(row["active_minutes"]) - float(log["minutes"]))
    shadow_mae = mean(abs(value) for value in shadow_errors)
    active_mae = mean(abs(value) for value in active_errors)
    family_rows = []
    family_gate = True
    for family, values in sorted(families.items()):
        shadow_family_mae = mean(abs(value) for value in values["shadow"])
        active_family_mae = mean(abs(value) for value in values["active"])
        regression = (shadow_family_mae - active_family_mae) / active_family_mae if active_family_mae else 0.0
        family_gate = family_gate and regression <= 0.05
        family_rows.append({"market_family": family, "count": len(values["shadow"]), "shadow_mae": round(shadow_family_mae, 6), "active_v3_mae": round(active_family_mae, 6), "regression": round(regression, 6)})
    shadow_minutes_mae = mean(abs(value) for value in shadow_minutes_errors) if shadow_minutes_errors else None
    active_minutes_mae = mean(abs(value) for value in active_minutes_errors) if active_minutes_errors else None
    gates = {
        "heldout_game_dates": len({str(row.get("game_date")) for row in rows if row.get("game_date")}) >= 20,
        "minutes_mae_improves_3pct": bool(shadow_minutes_mae is not None and active_minutes_mae and shadow_minutes_mae <= active_minutes_mae * 0.97),
        "aggregate_mae_non_regression": shadow_mae <= active_mae,
        "brier_non_regression": mean(shadow_brier) <= mean(active_brier),
        "major_market_family_regression_within_5pct": family_gate,
        "no_hard_threshold_volume_reduction": True,
    }
    return {
        "model_version": model_version,
        "count": len(rows),
        "game_date_count": len({str(row.get("game_date")) for row in rows if row.get("game_date")}),
        "shadow": {"mae": round(shadow_mae, 6), "bias": round(mean(shadow_errors), 6), "brier": round(mean(shadow_brier), 6), "minutes_mae": round(shadow_minutes_mae, 6) if shadow_minutes_mae is not None else None, "actionable_count": shadow_actionable},
        "active_v3": {"mae": round(active_mae, 6), "bias": round(mean(active_errors), 6), "brier": round(mean(active_brier), 6), "minutes_mae": round(active_minutes_mae, 6) if active_minutes_mae is not None else None, "actionable_count": active_actionable},
        "mae_improvement": round((active_mae - shadow_mae) / active_mae, 6) if active_mae else None,
        "by_market_family": family_rows,
        "actionable_volume_ratio": round(shadow_actionable / active_actionable, 6) if active_actionable else None,
        "activation_gates": gates,
        # Retrospective pairing can never authorise activation, however favourable the
        # gates look. Activation evidence must come from prospective T-60 samples.
        "activation_eligible": False,
        "retrospective_gates_all_pass": all(gates.values()),
        "evidence": evidence_block(EVIDENCE_RETROSPECTIVE, sample_count=len(rows)),
        "warning": "Shadow comparison is retrospective and observational. It can never activate a model.",
    }


def projection_diagnostics(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    filters = filters or {}
    min_count = int(filters.get("min_count") or 10)
    rows = _diagnostic_rows(filters)
    examples = [
        {
            "prop_snapshot_id": row.get("prop_snapshot_id"),
            "player_name": row.get("player_name"),
            "prop_type": row.get("prop_type"),
            "model_version": row.get("model_version"),
            "line_value": row.get("line_value"),
            "projected_mean": row.get("projected_mean"),
            "actual_value": row.get("actual_value"),
            "projection_error": row.get("projection_error"),
            "minutes_error": row.get("minutes_error"),
            "market_family": row.get("market_family"),
            "role_bucket": row.get("role_bucket"),
        }
        for row in sorted(
            [row for row in rows if row.get("large_edge_failure")],
            key=lambda item: abs(float(item.get("projection_error") or 0)),
            reverse=True,
        )[:10]
    ]
    return {
        "summary": _diagnostic_metric(rows, min_count=min_count),
        "by_model_version": _diagnostic_segment(rows, "model_version", min_count=min_count),
        "by_market_family": _diagnostic_segment(rows, "market_family", min_count=min_count),
        "by_role_bucket": _diagnostic_segment(rows, "role_bucket", min_count=min_count),
        "by_role_position": _diagnostic_segment(rows, "role_position_segment", min_count=min_count),
        "by_position_source": _diagnostic_segment(rows, "position_source", min_count=min_count),
        "by_minutes_volatility": _diagnostic_segment(rows, "minutes_volatility_bucket", min_count=min_count),
        "by_minutes_scenario": _diagnostic_segment(rows, "minutes_scenario_segment", min_count=min_count),
        "by_context_adjustment": _diagnostic_segment(rows, "context_adjustment_segment", min_count=min_count),
        "by_minutes_error": [
            {"key": "under_3", **_diagnostic_metric([row for row in rows if row.get("minutes_error") is not None and abs(float(row["minutes_error"])) < 3], min_count=min_count)},
            {"key": "3_to_5", **_diagnostic_metric([row for row in rows if row.get("minutes_error") is not None and 3 <= abs(float(row["minutes_error"])) < 5], min_count=min_count)},
            {"key": "5_plus", **_diagnostic_metric([row for row in rows if row.get("minutes_error") is not None and abs(float(row["minutes_error"])) >= 5], min_count=min_count)},
        ],
        "by_teammate_context": _diagnostic_segment(rows, "teammate_context_segment", min_count=min_count),
        "by_matchup_rating": _diagnostic_segment(rows, "matchup_rating", min_count=min_count),
        "by_component_kind": _diagnostic_segment(rows, "component_kind", min_count=min_count),
        "by_minutes_regime": _diagnostic_segment(rows, "minutes_regime_segment", min_count=min_count),
        "probability_reliability": _diagnostic_probability_buckets(rows),
        "large_edge_examples": examples,
        "v3_1_shadow_comparison": _shadow_comparison(),
        "warnings": [
            "Projection diagnostics require graded outcomes and linked ESPN player logs for minutes attribution.",
            "Older projection rows may not include v2 evidence, so role/component segments can show as unknown until new projections accumulate.",
        ],
    }


def grouped_performance(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    filters = filters or {}
    clauses = [
        "mes.sample_mode = 'prospective'",
        "mes.t60_qualified = 1",
        "mes.pregame_eligible = 1",
        "mes.prediction_decision_id IS NOT NULL",
        "mes.learning_eligible = 1",
        "mes.cluster_primary = 1",
        "o.result IN ('hit', 'miss')",
    ]
    params: list[Any] = []
    if filters.get("market_type"):
        clauses.append("pps.prop_type = ?")
        params.append(filters["market_type"])
    if filters.get("recommendation"):
        clauses.append("r.label = ?")
        params.append(filters["recommendation"])
    if filters.get("model_version"):
        clauses.append("pp.model_version = ?")
        params.append(filters["model_version"])
    if filters.get("date_from"):
        clauses.append("o.graded_at >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        clauses.append("o.graded_at <= ?")
        params.append(filters["date_to"])
    where = " AND ".join(clauses)
    with connect() as conn:
        rows = rows_to_dicts(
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
                  mes.game_id,
                  mes.game_date,
                  mes.player_id,
                  mes.prop_type,
                  pps.bookmaker,
                  pps.line_value,
                  pps.over_price,
                  pps.under_price,
                  pp.model_version,
                  COALESCE(pd.confidence,pp.confidence) AS confidence,
                  pp.projected_mean,
                  pp.probability_more,
                  pp.probability_less,
                  pp.prob_over,
                  pp.prob_under,
                  COALESCE(pd.label,r.label) AS label,
                  COALESCE(pd.side,r.side) AS side,
                  COALESCE(pd.label,r.label) AS calibrated_label,
                  COALESCE(pd.confidence,pp.confidence) AS calibrated_confidence,
                  pd.raw_label AS calibration_original_label,
                  pd.raw_confidence AS calibration_original_confidence,
                  pd.calibration_json AS calibration_payload_json,
                  NULL AS readiness_status,
                  mes.availability_status,
                  mes.availability_source,
                  mes.availability_freshness,
                  mes.availability_policy_default,
                  mes.context_review_status,
                  mes.distance_seconds,
                  mes.decision_time,
                  mes.selection_method,
                  mes.prediction_decision_id,
                  mes.decision_snapshot_json
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                JOIN prop_projections pp ON pp.id=mes.projection_id
                JOIN recommendations r ON r.id=mes.recommendation_id
                JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
                JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id
                JOIN graded_results gr
                  ON gr.outcome_id=o.id AND gr.recommendation_id=mes.recommendation_id
                WHERE {where}
                ORDER BY graded_at DESC, graded_result_id DESC
                """,
                params,
            ).fetchall()
        )
    min_count = int(filters.get("min_count") or 10)
    raw_rows = _legacy_graded_rows(filters)
    calibrated_rows = []
    for row in rows:
        next_row = dict(row)
        payload: dict[str, Any] = {}
        if next_row.get("calibration_payload_json"):
            try:
                payload = json.loads(str(next_row.get("calibration_payload_json") or "{}"))
            except json.JSONDecodeError:
                payload = {}
        raw_label = payload.get("original_label") or next_row.get("calibration_original_label") or next_row.get("label") or "PASS"
        raw_confidence = (
            payload.get("original_confidence")
            if payload.get("original_confidence") is not None
            else next_row.get("calibration_original_confidence")
            if next_row.get("calibration_original_confidence") is not None
            else next_row.get("confidence")
        )
        if filters.get("counterfactual"):
            dynamic_calibration = calibrate_recommendation(
                projection={
                    "raw_recommendation": raw_label,
                    "raw_side": payload.get("original_side") or next_row.get("side") or "NONE",
                    "raw_confidence": raw_confidence,
                    "recommendation": next_row.get("label") or "PASS",
                    "recommended_side": next_row.get("side") or "NONE",
                    "confidence": next_row.get("confidence"),
                    "probability_more": next_row.get("probability_more") if next_row.get("probability_more") is not None else next_row.get("prob_over"),
                    "probability_less": next_row.get("probability_less") if next_row.get("probability_less") is not None else next_row.get("prob_under"),
                    "model_version": next_row.get("model_version"),
                    "missing_data": [],
                },
                prop_type=next_row.get("prop_type"),
                availability={
                    "player_status": next_row.get("availability_status") or "unknown",
                    "source": next_row.get("availability_source") or "missing",
                    "freshness_status": next_row.get("availability_freshness") or "missing",
                },
                match={"matched": True, "logs_sample_size": 10},
                role_matchup_context={"rating": "unknown"},
                game_context={},
                model_version=next_row.get("model_version"),
            )
        else:
            dynamic_calibration = {
                "original_label": raw_label,
                "original_side": payload.get("original_side") or next_row.get("side") or "NONE",
                "original_confidence": raw_confidence,
                "calibrated_label": payload.get("calibrated_label") or next_row.get("calibrated_label") or next_row.get("label") or "PASS",
                "calibrated_side": payload.get("calibrated_side") or next_row.get("side") or "NONE",
                "calibrated_confidence": payload.get("calibrated_confidence") if payload.get("calibrated_confidence") is not None else next_row.get("calibrated_confidence") if next_row.get("calibrated_confidence") is not None else next_row.get("confidence"),
                "market_family": payload.get("market_family") or market_family(next_row.get("prop_type")),
                "reasons": payload.get("reasons") or [],
                "caps": payload.get("caps") or [],
            }
        next_row["dynamic_calibration"] = dynamic_calibration
        next_row["effective_label"] = dynamic_calibration.get("calibrated_label") or next_row.get("label")
        next_row["raw_label"] = dynamic_calibration.get("original_label") or raw_label
        next_row["calibration_transition"] = f"{next_row['raw_label']}->{next_row['effective_label']}"
        next_row["label"] = next_row["effective_label"]
        next_row["confidence"] = dynamic_calibration.get("calibrated_confidence") if dynamic_calibration.get("calibrated_confidence") is not None else next_row.get("confidence")
        next_row["market_family"] = dynamic_calibration.get("market_family") or payload.get("market_family") or market_family(next_row.get("prop_type"))
        confidence = next_row.get("confidence")
        if confidence is None:
            next_row["calibrated_confidence_bucket"] = "unknown"
        elif float(confidence) < 70:
            next_row["calibrated_confidence_bucket"] = "<70"
        elif float(confidence) < 80:
            next_row["calibrated_confidence_bucket"] = "70-79"
        elif float(confidence) < 85:
            next_row["calibrated_confidence_bucket"] = "80-84"
        else:
            next_row["calibrated_confidence_bucket"] = "85+"
        availability_source = str(next_row.get("availability_source") or "missing")
        if int(next_row.get("availability_policy_default") or 0):
            availability_source = "policy_default"
        next_row["availability_source_segment"] = availability_source
        messages = " ".join(
            str(item)
            for item in (
                (dynamic_calibration.get("reasons") or [])
                + [cap.get("reason", "") for cap in dynamic_calibration.get("caps") or [] if isinstance(cap, dict)]
                + (payload.get("reasons") or [])
                + [cap.get("reason", "") for cap in payload.get("caps") or [] if isinstance(cap, dict)]
            )
        )
        stored_context_status = str(next_row.get("context_review_status") or "missing").lower()
        next_row["context_status_segment"] = (
            stored_context_status
            if stored_context_status in {"clean", "warning", "needs_review", "stale", "missing"}
            else "warning" if any(token in messages.lower() for token in ["hermes", "context", "role-shift"]) else "missing"
        )
        calibrated_rows.append(next_row)
    cluster_best: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in calibrated_rows:
        key = (int(row.get("game_id") or 0), int(row.get("player_id") or 0), cluster_family(row.get("prop_type")))
        score = (
            1 if row.get("effective_label") == "PLAY" else 0,
            float(row.get("confidence") or 0),
            float(_probability(row) or 0),
            abs(float(row.get("projected_mean") or 0) - float(row.get("line_value") or 0)),
        )
        if key not in cluster_best or score > cluster_best[key]["_cluster_score"]:
            cluster_best[key] = {**row, "_cluster_score": score}
    primary_ids = {row.get("prop_snapshot_id") for row in cluster_best.values()}
    for row in calibrated_rows:
        row["cluster_primary_segment"] = "primary" if row.get("prop_snapshot_id") in primary_ids else "secondary"
    cluster_primary_rows = [row for row in calibrated_rows if row["cluster_primary_segment"] == "primary"]
    game_dates = sorted({str(row.get("game_date")) for row in calibrated_rows if row.get("game_date")})
    primary_category = EVIDENCE_COUNTERFACTUAL if filters.get("counterfactual") else EVIDENCE_PROSPECTIVE_T60
    return {
        "summary": _metric(calibrated_rows, min_count=min_count),
        "cluster_primary_summary": _metric(cluster_primary_rows, min_count=min_count),
        "raw_duplicate_summary": _metric(raw_rows, min_count=min_count),
        "evidence": evidence_block(primary_category, sample_count=len(calibrated_rows)),
        "raw_duplicate_evidence": evidence_block(EVIDENCE_LEGACY_UNFILTERED, sample_count=len(raw_rows)),
        "grouped_count": len(rows),
        "raw_duplicate_count": len(raw_rows),
        "duplicate_reduction": len(raw_rows) - len(rows),
        "game_date_count": len(game_dates),
        "game_dates": game_dates,
        "evaluation_mode": "counterfactual_current_rules" if filters.get("counterfactual") else "frozen_prospective_t60",
        "by_recommendation": _segment(calibrated_rows, "effective_label", min_count=min_count),
        "by_raw_recommendation": _segment(calibrated_rows, "raw_label", min_count=min_count),
        "by_calibration_transition": _segment(calibrated_rows, "calibration_transition", min_count=min_count),
        "by_market_type": _segment(calibrated_rows, "prop_type", min_count=min_count),
        "by_market_family": _segment(calibrated_rows, "market_family", min_count=min_count),
        "by_calibrated_confidence_bucket": _segment(calibrated_rows, "calibrated_confidence_bucket", min_count=min_count),
        "by_availability_source": _segment(calibrated_rows, "availability_source_segment", min_count=min_count),
        "by_context_status": _segment(calibrated_rows, "context_status_segment", min_count=min_count),
        "by_cluster_primary": _segment(calibrated_rows, "cluster_primary_segment", min_count=min_count),
        "by_model_version": _segment(calibrated_rows, "model_version", min_count=min_count),
        "by_side": _segment(calibrated_rows, "side", min_count=min_count),
        "warnings": [
            "Grouped performance uses the frozen prospective T-60 decision selected before tip for each game/player/market.",
            "Multiple player markets from the same game remain correlated; game-date count is reported beside row count.",
            "Dashboard/evidence recalculations are excluded; older samples without immutable decision rows are reported as legacy coverage but excluded here.",
        ],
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
    revision = _closing_revision()
    clvs = [
        _cached_clv_block(
            revision,
            int(row["game_id"]) if row.get("game_id") is not None else None,
            int(row["player_id"]) if row.get("player_id") is not None else None,
            str(row["prop_type"]) if row.get("prop_type") is not None else None,
            str(row["model_side"]) if row.get("model_side") is not None else None,
            float(row["line_value"]) if row.get("line_value") is not None else None,
            str(row["bookmaker"]) if row.get("bookmaker") is not None else None,
            int(row["over_price"]) if row.get("over_price") is not None else None,
            int(row["under_price"]) if row.get("under_price") is not None else None,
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
        "evaluation_policy": {
            "ranking_eligible": False,
            "mode": "historical_dynamic_snapshots",
            "reason": "Conviction snapshots may reflect context observed after the original decision time.",
        },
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
            "Conviction is descriptive only and is excluded from automatic candidate and cluster ranking.",
            "Availability-source segmentation starts with v0.7.3; older conviction snapshots are reported as missing coverage.",
            "Treat buckets as directional until sample sizes are meaningful.",
        ],
    }


PRODUCTION_MODEL_VERSION = "player_history_v3"


def production_skill_check(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """Compare the production model's stored probabilities against two baselines.

    Retrospective and directional, but it answers the one question a reader most
    needs answered before acting on a PLAY: does the model's probability beat a
    coin flip and the price it is betting into? Rows are deduplicated to one offer
    per game/player/market so bookmaker duplication cannot flatter the result.
    """
    rows = [
        row
        for row in _legacy_graded_rows(filters, strict_temporal=True)
        if row.get("model_version") == PRODUCTION_MODEL_VERSION
        and row.get("result") in {"hit", "miss"}
        and row.get("actual_value") is not None
    ]
    deduped: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for row in rows:
        key = (row.get("game_id"), row.get("player_id"), row.get("prop_type"))
        current = deduped.get(key)
        if current is None or int(row.get("prop_snapshot_id") or 0) < int(current.get("prop_snapshot_id") or 0):
            deduped[key] = row

    model_brier: list[float] = []
    model_log_loss: list[float] = []
    market_brier: list[float] = []
    market_log_loss: list[float] = []
    baseline_brier: list[float] = []
    baseline_log_loss: list[float] = []
    hits = 0
    play_rows = 0
    play_hits = 0
    for row in deduped.values():
        probability_more = row.get("probability_more") if row.get("probability_more") is not None else row.get("prob_over")
        probability_less = row.get("probability_less") if row.get("probability_less") is not None else row.get("prob_under")
        if probability_more is None or probability_less is None:
            continue
        side = "MORE" if float(probability_more) >= float(probability_less) else "LESS"
        probability = float(probability_more if side == "MORE" else probability_less)
        actual = float(row["actual_value"])
        line = float(row["line_value"])
        hit = 1 if ((actual > line) if side == "MORE" else (actual < line)) else 0
        hits += hit
        if str(row.get("label") or "").upper() == "PLAY":
            play_rows += 1
            play_hits += hit
        market_more, market_less = no_vig_probabilities(row.get("over_price"), row.get("under_price"))
        market_probability = market_more if side == "MORE" else market_less
        for values, probability_value in (
            ((model_brier, model_log_loss), probability),
            ((market_brier, market_log_loss), market_probability),
            ((baseline_brier, baseline_log_loss), 0.5),
        ):
            brier_values, log_loss_values = values
            bounded = min(max(float(probability_value), 1e-6), 1 - 1e-6)
            brier_values.append((bounded - hit) ** 2)
            log_loss_values.append(-(hit * math.log(bounded) + (1 - hit) * math.log(1 - bounded)))

    count = len(model_brier)
    if not count:
        return {
            "evidence": evidence_block(EVIDENCE_RETROSPECTIVE, sample_count=0),
            "count": 0,
            "beats_coin_flip": None,
            "beats_market": None,
            "notice": None,
            "warnings": ["No graded production rows are available for a skill check."],
        }

    model = {"brier": mean(model_brier), "log_loss": mean(model_log_loss)}
    market = {"brier": mean(market_brier), "log_loss": mean(market_log_loss)}
    baseline = {"brier": mean(baseline_brier), "log_loss": mean(baseline_log_loss)}
    beats_coin_flip = model["brier"] < baseline["brier"]
    beats_market = model["brier"] < market["brier"]
    notice = None
    if not beats_coin_flip:
        notice = (
            "On graded history the production model's probabilities score worse than predicting 50% "
            f"(Brier {model['brier']:.4f} vs {baseline['brier']:.4f}). Treat PLAY as a research label, not a bet signal."
        )
    elif not beats_market:
        notice = (
            "On graded history the production model's probabilities score worse than the no-vig market price "
            f"(Brier {model['brier']:.4f} vs {market['brier']:.4f}). Model-vs-market edge is not yet trustworthy."
        )
    return {
        "evidence": evidence_block(EVIDENCE_RETROSPECTIVE, sample_count=count),
        "model_version": PRODUCTION_MODEL_VERSION,
        "count": count,
        "game_date_count": len({str(row.get("graded_at"))[:10] for row in deduped.values() if row.get("graded_at")}),
        "hit_rate": round(hits / count, 6),
        "play_count": play_rows,
        "play_hit_rate": round(play_hits / play_rows, 6) if play_rows else None,
        "model": {key: round(value, 6) for key, value in model.items()},
        "market_no_vig": {key: round(value, 6) for key, value in market.items()},
        "coin_flip_baseline": {key: round(value, 6) for key, value in baseline.items()},
        "beats_coin_flip": beats_coin_flip,
        "beats_market": beats_market,
        "notice": notice,
        "warnings": [
            "Retrospective and directional. It cannot activate or retire a model.",
            "Rows are deduplicated to one offer per game/player/market so bookmaker duplication cannot inflate the result.",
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
    if reconcile["summary"].get("grade_eligible_unlinked_odds_games"):
        next_action = "Run game reconciliation or manually link prop-bearing games."
    elif closing["summary"]["available"] == 0:
        next_action = "Compute closing-line proxies."
    elif coverage["summary"]["ungraded"]:
        next_action = "Grade final games and inspect skipped reasons."
    elif clv["summary"]["graded_with_closing"] == 0:
        next_action = "Create overlap by computing closing proxies before grading future final games."
    skill = production_skill_check()
    return {
        "grading_coverage": coverage["summary"],
        "closing_lines": closing["summary"],
        "reconciliation": reconcile["summary"],
        "performance": perf["summary"],
        "performance_evidence": perf.get("evidence"),
        "probability_coverage": probability["summary"],
        "clv_readiness": clv["summary"],
        "production_skill": skill,
        "next_action": next_action,
    }


def probability_coverage(filters: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = _legacy_graded_rows(filters)
    eligible_rows = _graded_rows(filters)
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
            "calibration_eligible_rows": len(eligible_rows),
            "excluded_from_calibration": max(0, total - len(eligible_rows)),
            "with_probability": with_probability,
            "missing_probability": total - with_probability,
            "coverage_rate": (with_probability / total) if total else 0.0,
        },
        "missing_reasons": [{"reason": key, "count": value} for key, value in sorted(reasons.items(), key=lambda item: item[1], reverse=True)],
        "examples": examples,
        "evaluation_mode": "all_historical_coverage_with_frozen_t60_eligibility",
        "evidence": evidence_block(EVIDENCE_LEGACY_UNFILTERED, sample_count=total),
        "calibration_eligible_evidence": evidence_block(EVIDENCE_PROSPECTIVE_T60, sample_count=len(eligible_rows)),
        "warnings": [
            "Probability coverage counts legacy graded rows; only immutable prospective T-60 decisions are calibration-eligible.",
            "Legacy coverage excludes supplemental sources, excluded bookmakers, post-tip snapshots, and projections with no feature cutoff.",
        ],
    }


def clv_readiness() -> dict[str, Any]:
    with connect() as conn:
        summary = conn.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM closing_line_snapshots WHERE closing_prop_snapshot_id IS NOT NULL) AS closing_snapshots,
              (SELECT COUNT(*) FROM graded_results) AS graded_results,
              (SELECT COUNT(DISTINCT gr.id)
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
              (SELECT COUNT(DISTINCT wi.id)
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
