from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from ..db import connect, json_dumps, row_to_dict
from .calibration import cluster_family
from .conviction import conviction_for_evidence
from .entity_matching import match_provenance
from .projections import ProjectionResult, no_vig_probabilities
from .readiness import market_readiness


DECISION_SCHEMA_VERSION = "prediction_decision_v2"


def _loads(value: Any, default: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if value is None:
        return default
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _selected_edge(
    side: str,
    probability_more: float | None,
    probability_less: float | None,
    market_more: float | None,
    market_less: float | None,
) -> float | None:
    if side == "MORE" and probability_more is not None and market_more is not None:
        return float(probability_more) - float(market_more)
    if side == "LESS" and probability_less is not None and market_less is not None:
        return float(probability_less) - float(market_less)
    return None


def _source_trust(source: Any) -> str:
    value = str(source or "").lower()
    if value == "the_odds_api":
        return "primary"
    if value == "bovada_experimental":
        return "experimental"
    return "unknown"


def _decision_key(snapshot: dict[str, Any], projection: ProjectionResult) -> str:
    payload = {
        "prop_snapshot_id": snapshot.get("id"),
        "source": snapshot.get("source"),
        "source_sync_run_id": snapshot.get("sync_run_id"),
        "decision_time": snapshot.get("ingested_at") or snapshot.get("source_updated_at"),
        "inputs_hash": projection.inputs_hash,
        "model_version": projection.model_version,
    }
    return hashlib.sha256(json_dumps(payload).encode("utf-8")).hexdigest()


def build_prediction_decision(
    *,
    snapshot: dict[str, Any],
    projection: ProjectionResult,
    projection_id: int,
    recommendation_id: int,
    context: dict[str, Any],
) -> dict[str, Any]:
    evidence = projection.evidence or {}
    raw_model = evidence.get("raw_model") or {}
    calibration = evidence.get("calibration") or {}
    probability_more = projection.probability_more if projection.probability_more is not None else projection.prob_over
    probability_less = projection.probability_less if projection.probability_less is not None else projection.prob_under
    market_available = snapshot.get("over_price") is not None or snapshot.get("under_price") is not None
    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    if not market_available:
        market_more = market_less = None
    edge = _selected_edge(projection.side, probability_more, probability_less, market_more, market_less)
    decision_time = str(snapshot.get("ingested_at") or snapshot.get("source_updated_at") or "")
    match = match_provenance(int(snapshot.get("player_id") or 0)) if snapshot.get("player_id") else {}
    projection_block = {
        "model_version": projection.model_version,
        "projected_mean": projection.projected_mean,
        "projected_median": projection.projected_median,
        "probability_more": probability_more,
        "probability_less": probability_less,
        "confidence": projection.confidence,
        "recommendation": projection.label,
        "recommended_side": projection.side,
    }
    availability = context.get("availability") or {}
    game_context = context.get("game_context") or {}
    readiness = market_readiness(
        match=match,
        availability=availability,
        projection=projection_block,
        game_context=game_context,
    )
    evidence_packet = {
        "market": {
            "line_value": snapshot.get("line_value"),
            "over_price": snapshot.get("over_price"),
            "under_price": snapshot.get("under_price"),
        },
        "projection": projection_block,
        "match_provenance": match,
        "availability": availability,
        "game_context": game_context,
        "opponent_context": context.get("opponent_context") or {},
        "role_matchup_context": context.get("role_matchup_context") or {},
        "teammate_context": context.get("teammate_context") or {},
        "readiness": readiness,
        "missing_data": projection.missing_data,
    }
    conviction = conviction_for_evidence(evidence_packet, store=False)
    raw_probability_more = (
        projection.raw_probability_more
        if projection.raw_probability_more is not None
        else projection.prob_over
    )
    raw_probability_less = (
        projection.raw_probability_less
        if projection.raw_probability_less is not None
        else projection.prob_under
    )
    feature_provenance = evidence.get("projection_provenance") or context.get("projection_provenance") or {}
    source = snapshot.get("source")
    source_trust = _source_trust(source)
    decision = {
        "schema_version": DECISION_SCHEMA_VERSION,
        "decision_key": _decision_key(snapshot, projection),
        "prop_snapshot_id": int(snapshot["id"]),
        "projection_id": projection_id,
        "recommendation_id": recommendation_id,
        "model_version": projection.model_version,
        "decision_time": decision_time,
        "source": {
            "name": source,
            "trust": source_trust,
            "sync_run_id": snapshot.get("sync_run_id"),
        },
        "entity": {
            "game_id": snapshot.get("game_id"),
            "player_id": snapshot.get("player_id"),
            "prop_type": snapshot.get("prop_type"),
            "home_team": snapshot.get("home_team"),
            "away_team": snapshot.get("away_team"),
            "commence_time": snapshot.get("commence_time"),
        },
        "raw_model": {
            "label": raw_model.get("recommendation") or calibration.get("original_label") or projection.label,
            "side": raw_model.get("side") or calibration.get("original_side") or projection.side,
            "confidence": raw_model.get("confidence") if raw_model.get("confidence") is not None else calibration.get("original_confidence") if calibration.get("original_confidence") is not None else projection.confidence,
            "probability_more": raw_probability_more,
            "probability_less": raw_probability_less,
        },
        "decision": {
            "label": projection.label,
            "side": projection.side,
            "confidence": projection.confidence,
            "probability_more": probability_more,
            "probability_less": probability_less,
            "projected_mean": projection.projected_mean,
            "projected_median": projection.projected_median,
        },
        "market": {
            "source": source,
            "source_trust": source_trust,
            "bookmaker": snapshot.get("bookmaker"),
            "line": snapshot.get("line_value"),
            "over_price": snapshot.get("over_price"),
            "under_price": snapshot.get("under_price"),
            "probability_more": market_more,
            "probability_less": market_less,
        },
        "model_market_edge": edge,
        "positive_market_edge": bool(edge is not None and edge > 0),
        "calibration": calibration,
        "readiness": readiness,
        "conviction": conviction.get("conviction") or {},
        "availability": availability,
        "context_review": {
            "status": str(context.get("context_review_status") or "missing"),
            "run_id": context.get("context_run_id"),
            "hermes_reviewed": bool(context.get("hermes_reviewed")),
        },
        "cluster": {
            "family": cluster_family(snapshot.get("prop_type")),
            "primary": None,
            "primary_frozen_at_evaluation": True,
        },
        "projection_provenance": feature_provenance,
        "inputs_hash": projection.inputs_hash,
    }
    return {"decision": decision, "context": context}


def store_prediction_decision(
    *,
    snapshot: dict[str, Any],
    projection: ProjectionResult,
    projection_id: int,
    recommendation_id: int,
    context: dict[str, Any],
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    payload = build_prediction_decision(
        snapshot=snapshot,
        projection=projection,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
        context=context,
    )
    decision = payload["decision"]
    raw = decision["raw_model"]
    selected = decision["decision"]
    market = decision["market"]
    def store(target: sqlite3.Connection) -> dict[str, Any]:
        target.execute(
            """
            INSERT OR IGNORE INTO prediction_decisions(
              prop_snapshot_id,projection_id,recommendation_id,decision_key,model_version,decision_time,
              source,source_trust,source_sync_run_id,
              raw_label,raw_side,raw_confidence,label,side,confidence,
              probability_more,probability_less,market_probability_more,market_probability_less,
              model_market_edge,positive_market_edge,calibration_json,context_snapshot_json,
              decision_snapshot_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                decision["prop_snapshot_id"], projection_id, recommendation_id,
                decision["decision_key"], decision["model_version"], decision["decision_time"],
                decision["source"]["name"], decision["source"]["trust"], decision["source"]["sync_run_id"],
                raw.get("label"), raw.get("side"), raw.get("confidence"),
                selected["label"], selected["side"], selected["confidence"],
                selected.get("probability_more"), selected.get("probability_less"),
                market.get("probability_more"), market.get("probability_less"),
                decision.get("model_market_edge"), 1 if decision.get("positive_market_edge") else 0,
                json_dumps(decision.get("calibration") or {}), json_dumps(payload["context"]),
                json_dumps(decision),
            ),
        )
        return row_to_dict(
            target.execute(
                "SELECT * FROM prediction_decisions WHERE prop_snapshot_id=?",
                (decision["prop_snapshot_id"],),
            ).fetchone()
        ) or {}

    if conn is not None:
        return store(conn)
    with connect() as owned_conn:
        return store(owned_conn)


def prediction_decision_for_prop(prop_snapshot_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                "SELECT * FROM prediction_decisions WHERE prop_snapshot_id=?",
                (prop_snapshot_id,),
            ).fetchone()
        )
    if not row:
        return None
    row["calibration"] = _loads(row.pop("calibration_json", None), {})
    row["context_snapshot"] = _loads(row.pop("context_snapshot_json", None), {})
    row["decision_snapshot"] = _loads(row.pop("decision_snapshot_json", None), {})
    row["positive_market_edge"] = bool(row.get("positive_market_edge"))
    return row
