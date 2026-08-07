from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .calibration import cluster_family
from .queries import _latest_board_filter_state
from .temporal import iso_timestamp, parse_timestamp


# The stored policy string and the t60_qualified column keep their historical
# names so existing rows stay addressable. What they mean has changed: see below.
EVALUATION_POLICY = "t60"

# A qualifying capture is any pre-tip decision between T-240 and T-30.
#
# This used to be T-60 +/- 30. The band was widened once the availability feed was
# measured: injury news arrives 26 to 101 hours before tip, so a capture four
# hours out carries essentially the same information as one at T-60, while a
# narrow band forces one session per game and collects nothing. Distance to tip is
# recorded on every sample, so whether near-tip captures are actually better can
# be tested later rather than assumed now.
#
# Deliberately not still called "T-60": a label that overstates precision is how
# this pipeline previously reported three-hour-old snapshots as T-60 samples.
PREGAME_MIN_MINUTES_TO_TIP = 30
PREGAME_MAX_MINUTES_TO_TIP = 240
PREGAME_TARGET_MINUTES_TO_TIP = 60

T60_CORE_MARKETS = ("player_points", "player_rebounds", "player_assists", "player_threes")
T60_GAME_MARKETS = ("spreads", "totals")
# Aim here when capturing by hand; anywhere in the band qualifies.
T60_RECOMMENDED_START_MINUTES = 120
T60_RECOMMENDED_END_MINUTES = 45
CAPTURE_DISTANCE_BUCKETS: tuple[tuple[str, float, float | None], ...] = (
    ("30-60 min to tip", 30, 60),
    ("60-120 min to tip", 60, 120),
    ("120-240 min to tip", 120, 240),
    ("over 240 min to tip", 240, None),
)


def evaluation_source_category(
    *,
    source: Any,
    sample_mode: str,
    eligibility_status: str,
) -> str:
    source_value = str(source or "").lower()
    if source_value == "bovada_experimental":
        return "experimental_bovada_observational"
    if sample_mode != "prospective":
        return "retrospective"
    if eligibility_status == "t60_qualified" and source_value == "the_odds_api":
        return "trusted_prospective_t60"
    if eligibility_status == "early_pregame" and source_value == "the_odds_api":
        return "trusted_early_pregame"
    if eligibility_status == "post_tip_ineligible":
        return "posttip"
    return "missing_time"


def _source_trust(source: Any) -> str:
    source_value = str(source or "").lower()
    if source_value == "the_odds_api":
        return "primary"
    if source_value == "bovada_experimental":
        return "experimental"
    return "unknown"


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
    target = start_time - timedelta(minutes=PREGAME_TARGET_MINUTES_TO_TIP)
    distance = int(abs((decision_time - target).total_seconds()))
    if decision_time > start_time:
        return {
            "eligibility_status": "post_tip_ineligible",
            "pregame_eligible": False,
            "t60_qualified": False,
            "distance_seconds": distance,
            "minutes_to_tip": round((start_time - decision_time).total_seconds() / 60, 3),
            "post_tip_seconds": int((decision_time - start_time).total_seconds()),
        }
    minutes_to_tip = (start_time - decision_time).total_seconds() / 60
    qualified = PREGAME_MIN_MINUTES_TO_TIP <= minutes_to_tip <= PREGAME_MAX_MINUTES_TO_TIP
    return {
        # Stored value keeps its historical name; it now means "inside the pregame
        # capture band" rather than "within 30 minutes of T-60".
        "eligibility_status": "t60_qualified" if qualified else "early_pregame",
        "pregame_eligible": True,
        "t60_qualified": qualified,
        "distance_seconds": distance,
        "minutes_to_tip": round(minutes_to_tip, 3),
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
    filter_state = _latest_board_filter_state()
    latest = filter_state.get("sync") or {}
    board_clause = "1=0"
    board_params: list[Any] = []
    if filter_state.get("uses_sync_run"):
        sync_run_ids = [int(value) for value in (filter_state.get("sync_run_ids") or [])]
        board_clause = f"pps.sync_run_id IN ({','.join('?' for _ in sync_run_ids)})"
        board_params.extend(sync_run_ids)
    elif filter_state.get("filter_value"):
        board_clause = "datetime(pps.ingested_at) >= datetime(?)"
        board_params.append(filter_state["filter_value"])
    with connect() as conn:
        games = rows_to_dicts(
            conn.execute(
                f"""
                SELECT DISTINCT g.id, g.source_event_id, g.home_team, g.away_team, g.commence_time,
                  g.status AS odds_game_status, eg.status AS linked_game_status,
                  MAX(pps.ingested_at) AS latest_snapshot_at,
                  MAX(CASE WHEN pps.prop_type IN ('player_points','player_rebounds','player_assists','player_threes')
                           THEN pps.ingested_at END) AS latest_core_snapshot_at
                FROM player_prop_snapshots pps
                JOIN games g ON g.id=pps.game_id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id=g.id AND gsl.deleted_at IS NULL
                LEFT JOIN games eg ON eg.id=gsl.espn_game_id
                WHERE {board_clause} AND g.source='the_odds_api'
                GROUP BY g.id
                ORDER BY g.commence_time, g.id
                """,
                board_params,
            ).fetchall()
        ) if latest else []
        sample_rows = rows_to_dicts(
            conn.execute(
                """
                SELECT game_id, COUNT(*) AS sample_count, COUNT(DISTINCT prop_type) AS market_count,
                  MIN(distance_seconds) AS closest_distance_seconds,
                  MAX(decision_time) AS latest_decision_time,
                  SUM(CASE WHEN prediction_decision_id IS NOT NULL THEN 1 ELSE 0 END) AS immutable_decision_count,
                  SUM(CASE WHEN market_consensus_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS consensus_snapshot_count,
                  SUM(CASE WHEN learning_eligible=1 THEN 1 ELSE 0 END) AS learning_eligible_count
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
        game_status = str(game.get("linked_game_status") or game.get("odds_game_status") or "scheduled").lower()
        if game_status in {"postponed", "postponed_game"}:
            status = "postponed"
            window_start = window_end = recommended_start = recommended_end = None
        elif game_status in {"cancelled", "canceled", "cancelled_game", "canceled_game"}:
            status = "cancelled"
            window_start = window_end = recommended_start = recommended_end = None
        elif not start:
            status = "missing_time"
            window_start = window_end = recommended_start = recommended_end = None
        else:
            # The capture window is exactly the qualification band, so a capture the
            # plan says is open can never land outside eligibility.
            window_start = start - timedelta(minutes=PREGAME_MAX_MINUTES_TO_TIP)
            window_end = start - timedelta(minutes=PREGAME_MIN_MINUTES_TO_TIP)
            recommended_start = start - timedelta(minutes=T60_RECOMMENDED_START_MINUTES)
            recommended_end = start - timedelta(minutes=T60_RECOMMENDED_END_MINUTES)
            if int(game["id"]) in samples:
                status = "captured"
            elif current < window_start:
                status = "too_early"
            elif current <= window_end:
                status = "window_open"
            else:
                status = "missed"
        latest_core = parse_timestamp(game.get("latest_core_snapshot_at"))
        recent_age = int((current - latest_core).total_seconds() // 60) if latest_core else None
        duplicate_cooldown_warning = bool(recent_age is not None and 0 <= recent_age < 10)
        capture_eligible = status == "window_open" and not duplicate_cooldown_warning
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
                "duplicate_cooldown_warning": duplicate_cooldown_warning,
                "capture_eligible": capture_eligible,
                "qualified_sample_count": int(sample.get("sample_count") or 0),
                "qualified_market_count": int(sample.get("market_count") or 0),
                "immutable_decision_count": int(sample.get("immutable_decision_count") or 0),
                "consensus_snapshot_count": int(sample.get("consensus_snapshot_count") or 0),
                "learning_eligible_count": int(sample.get("learning_eligible_count") or 0),
                "closest_distance_seconds": sample.get("closest_distance_seconds"),
                "latest_decision_time": sample.get("latest_decision_time"),
                "estimated_credits": len(T60_CORE_MARKETS) + (len(T60_GAME_MARKETS) if include_game_context else 0),
            }
        )
    eligible = [row for row in rows if row["capture_eligible"] and (not selected or row["game_id"] in selected)]
    return {
        "generated_at": iso_timestamp(current),
        "latest_board_sync_run_id": latest.get("id"),
        "latest_board_sync_run_ids": filter_state.get("sync_run_ids") or [],
        "markets": list(T60_CORE_MARKETS),
        "player_markets": list(T60_CORE_MARKETS),
        "game_markets": list(T60_GAME_MARKETS) if include_game_context else [],
        "include_game_context": include_game_context,
        "games": rows,
        "eligible_game_ids": [row["game_id"] for row in eligible],
        "estimated_credits": sum(int(row["estimated_credits"]) for row in eligible),
        "summary": {
            "too_early": sum(row["status"] == "too_early" for row in rows),
            "window_open": sum(row["status"] == "window_open" for row in rows),
            "captured": sum(row["status"] == "captured" for row in rows),
            "missed": sum(row["status"] == "missed" for row in rows),
            "postponed": sum(row["status"] == "postponed" for row in rows),
            "cancelled": sum(row["status"] == "cancelled" for row in rows),
        },
        "warnings": [
            *(
["Only games inside the pregame capture band can be captured by this step."]
                if selected and any(row["selected"] and row["status"] != "window_open" for row in rows)
                else []
            ),
            *(
                ["A selected game was skipped because a core snapshot was captured within the 10-minute duplicate cooldown."]
                if selected and any(row["selected"] and row["duplicate_cooldown_warning"] for row in rows)
                else []
            ),
        ],
    }


def _json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _capture_provenance(row: dict[str, Any], decision: datetime, start: datetime) -> dict[str, Any]:
    context_snapshot = _json(row.get("context_snapshot_json"), {})
    availability = context_snapshot.get("availability") or {}
    game_context = context_snapshot.get("game_context") or {}
    excluded = {book.lower() for book in get_settings().odds_excluded_bookmakers}
    with connect() as conn:
        offer_row = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS offer_count,COUNT(DISTINCT bookmaker) AS bookmaker_count
                FROM player_prop_snapshots
                WHERE source='the_odds_api' AND sync_run_id=? AND game_id=? AND player_id=? AND prop_type=?
                  AND LOWER(bookmaker) NOT IN ({})
                """.format(",".join("?" for _ in excluded) or "''"),
                (row.get("sync_run_id"), row["game_id"], row["player_id"], row["prop_type"], *sorted(excluded)),
            ).fetchone()
        ) or {}
        context_runs = rows_to_dicts(
            conn.execute(
                """
                SELECT * FROM context_refresh_runs
                WHERE dry_run=0 AND status IN ('success','warning')
                  AND datetime(COALESCE(finished_at,started_at)) <= datetime(?)
                ORDER BY datetime(COALESCE(finished_at,started_at)) DESC,id DESC
                """,
                (iso_timestamp(decision),),
            ).fetchall()
        )
    context_run = next(
        (
            candidate
            for candidate in context_runs
            if int(row["game_id"]) in {int(value) for value in _json(candidate.get("game_ids_json"), [])}
        ),
        None,
    )
    context_status = "missing"
    hermes_reviewed = False
    if context_run:
        run_time = parse_timestamp(context_run.get("finished_at") or context_run.get("started_at"))
        age_minutes = (decision - run_time).total_seconds() / 60 if run_time else None
        context_status = "stale" if age_minutes is None or age_minutes < 0 or age_minutes > 180 else "clean"
        metadata = _json(context_run.get("metadata_json"), {})
        hermes = metadata.get("hermes") or {}
        hermes_reviewed = str(hermes.get("status") or hermes.get("result_status") or "").lower() in {"success", "warning"}
        with connect() as conn:
            severities = [
                str(item["severity"] or "info").lower()
                for item in conn.execute(
                    """
                    SELECT severity FROM context_prop_impacts
                    WHERE context_run_id=? AND (prop_snapshot_id=? OR (game_id=? AND player_id=?))
                    """,
                    (context_run["id"], row["id"], row["game_id"], row["player_id"]),
                ).fetchall()
            ]
        if any(severity == "danger" for severity in severities):
            context_status = "needs_review"
        elif severities and context_status != "stale":
            context_status = "warning"
        with connect() as conn:
            update = row_to_dict(
                conn.execute(
                """
                SELECT * FROM context_player_updates
                WHERE context_run_id=? AND game_id=? AND player_id=?
                ORDER BY id DESC LIMIT 1
                """,
                (context_run["id"], row["game_id"], row["player_id"]),
                ).fetchone()
            )
        if update:
            availability = {
                **availability,
                "player_status": update.get("status"),
                "source": update.get("source"),
                "freshness_status": update.get("freshness_status"),
                "policy_default": bool(update.get("policy_default")),
            }
    sync_meta = _json(row.get("sync_metadata_json"), {})
    return {
        "minutes_to_tip": round((start - decision).total_seconds() / 60, 3),
        "source_sync_run_id": row.get("sync_run_id"),
        "context_run_id": context_run.get("id") if context_run else None,
        "context_review_status": context_status,
        "availability_status": availability.get("player_status"),
        "availability_source": availability.get("source"),
        "availability_freshness": availability.get("freshness_status"),
        "availability_policy_default": 1 if availability.get("policy_default") or availability.get("freshness_status") == "policy_default" else 0,
        "hermes_reviewed": 1 if hermes_reviewed else 0,
        "bookmaker_count": int(offer_row.get("bookmaker_count") or 0),
        "offer_count": int(offer_row.get("offer_count") or 0),
        "game_context_snapshot_json": json_dumps(game_context),
        "capture_metadata_json": json_dumps(
            {
                "sync_type": row.get("sync_type"),
                "market_mode": row.get("market_mode"),
                "source_sync_run_id": row.get("sync_run_id"),
                "sync_metadata": sync_meta,
                "excluded_bookmakers": sorted(excluded),
            }
        ),
    }


CLUSTER_SELECTION_POLICY = "highest_frozen_edge_probability_confidence"
# An edge of exactly 0.0 is a real, market-neutral value. It must never be
# treated as "missing" and demoted below a genuinely negative edge.
MISSING_EDGE_SENTINEL = -1e9


def _optional_float(value: Any, missing: float) -> float:
    if value is None:
        return missing
    try:
        return float(value)
    except (TypeError, ValueError):
        return missing


def _cluster_score(candidate: dict[str, Any]) -> tuple[float, float, float, int]:
    side = str(candidate.get("side") or "MORE").upper()
    selected_probability = candidate.get("probability_less" if side == "LESS" else "probability_more")
    return (
        _optional_float(candidate.get("model_market_edge"), MISSING_EDGE_SENTINEL),
        _optional_float(selected_probability, 0.0),
        _optional_float(candidate.get("confidence"), 0.0),
        -int(candidate["id"]),
    )


def _graded_snapshot_ids(conn: Any, candidates: list[dict[str, Any]]) -> set[int]:
    snapshot_ids = [int(candidate["prop_snapshot_id"]) for candidate in candidates if candidate.get("prop_snapshot_id")]
    if not snapshot_ids:
        return set()
    rows = conn.execute(
        f"""
        SELECT DISTINCT prop_snapshot_id FROM outcomes
        WHERE prop_snapshot_id IN ({','.join('?' for _ in snapshot_ids)})
          AND result IN ('hit','miss')
        """,
        snapshot_ids,
    ).fetchall()
    return {int(row[0]) for row in rows}


def _refresh_cluster_primary(
    conn: Any,
    *,
    sample_mode: str,
    game_id: int,
    player_id: int,
    model_version: str,
) -> None:
    rows = rows_to_dicts(
        conn.execute(
            """
            SELECT mes.*,pd.model_market_edge,pd.side,pd.confidence,
              pd.probability_more,pd.probability_less
            FROM model_evaluation_samples mes
            LEFT JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
            WHERE mes.policy=? AND mes.sample_mode=? AND mes.game_id=?
              AND mes.player_id=? AND mes.model_version=?
            ORDER BY mes.id
            """,
            (EVALUATION_POLICY, sample_mode, game_id, player_id, model_version),
        ).fetchall()
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for candidate in rows:
        family = cluster_family(candidate.get("prop_type"))
        candidate["cluster_family"] = family
        grouped.setdefault(family, []).append(candidate)

    for family, candidates in grouped.items():
        frozen_at = next(
            (str(candidate["cluster_primary_frozen_at"]) for candidate in candidates if candidate.get("cluster_primary_frozen_at")),
            None,
        )
        if frozen_at:
            # The group has already been scored as learning evidence. Late arrivals
            # are recorded but can never displace the primary that was evaluated.
            for candidate in candidates:
                if candidate.get("cluster_primary_frozen_at"):
                    continue
                selection_snapshot = _json(candidate.get("selection_snapshot_json"), {})
                selection_snapshot["cluster"] = {
                    "family": family,
                    "primary": False,
                    "selection_policy": CLUSTER_SELECTION_POLICY,
                    "frozen_at": frozen_at,
                    "reason": "Cluster primary was frozen when this group was graded; later samples cannot displace it.",
                }
                conn.execute(
                    """
                    UPDATE model_evaluation_samples
                    SET cluster_family=?,cluster_primary=0,selection_snapshot_json=?,
                      updated_at=CURRENT_TIMESTAMP
                    WHERE id=?
                    """,
                    (family, json_dumps(selection_snapshot), candidate["id"]),
                )
            continue

        graded_ids = _graded_snapshot_ids(conn, candidates)
        if graded_ids:
            # The group has been scored. Preserve whichever row was primary when it was
            # graded rather than re-ranking it against samples that arrived afterwards.
            graded = [
                candidate
                for candidate in candidates
                if int(candidate.get("prop_snapshot_id") or 0) in graded_ids
            ]
            already_primary = [candidate for candidate in graded if int(candidate.get("cluster_primary") or 0) == 1]
            primary_id = int(max(already_primary or graded, key=_cluster_score)["id"])
            freeze_now = True
        else:
            primary_id = int(max(candidates, key=_cluster_score)["id"])
            freeze_now = False
        for candidate in candidates:
            primary = int(candidate["id"]) == primary_id
            selection_snapshot = _json(candidate.get("selection_snapshot_json"), {})
            selection_snapshot["cluster"] = {
                "family": family,
                "primary": primary,
                "selection_policy": CLUSTER_SELECTION_POLICY,
                "frozen": bool(freeze_now),
            }
            conn.execute(
                """
                UPDATE model_evaluation_samples
                SET cluster_family=?,cluster_primary=?,selection_snapshot_json=?,
                  cluster_primary_frozen_at=CASE WHEN ? THEN CURRENT_TIMESTAMP ELSE cluster_primary_frozen_at END,
                  updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (family, 1 if primary else 0, json_dumps(selection_snapshot), 1 if freeze_now else 0, candidate["id"]),
            )


def record_evaluation_candidate(
    *,
    prop_snapshot_id: int,
    projection_id: int,
    recommendation_id: int,
    sample_mode: str = "prospective",
    selection_method: str = "closest_trusted_snapshot_to_t60",
    prefer_equal_distance: bool = False,
) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                """
                SELECT pps.*, pp.model_version, pp.as_of_time AS projection_as_of_time,
                  pp.context_snapshot_json,pp.evidence_json,pp.projected_mean,
                  pp.probability_more,pp.probability_less,pp.prob_over,pp.prob_under,pp.confidence,
                  r.label AS recommendation_label,r.side AS recommendation_side,
                  pd.id AS prediction_decision_id,pd.decision_key,pd.decision_snapshot_json,
                  mcs.id AS market_consensus_snapshot_id,
                  sv32.projected_mean AS v32_projected_mean,
                  sv32.probability_more AS v32_probability_more,
                  sv32.probability_less AS v32_probability_less,
                  sv32.label AS v32_label,sv32.side AS v32_side,
                  sv32.evidence_json AS v32_evidence_json,
                  g.commence_time, g.game_date,
                  ssr.sync_type, ssr.market_mode, ssr.metadata_json AS sync_metadata_json
                FROM player_prop_snapshots pps
                JOIN prop_projections pp ON pp.id = ?
                JOIN recommendations r ON r.id = ?
                LEFT JOIN prediction_decisions pd
                  ON pd.prop_snapshot_id=pps.id AND pd.projection_id=pp.id AND pd.recommendation_id=r.id
                LEFT JOIN market_consensus_snapshots mcs
                  ON mcs.main_prop_snapshot_id=pps.id AND mcs.source_sync_run_id=pps.sync_run_id
                LEFT JOIN shadow_projection_snapshots sv32 ON sv32.id=(
                  SELECT MAX(candidate.id) FROM shadow_projection_snapshots candidate
                  WHERE candidate.prop_snapshot_id=pps.id
                    AND candidate.model_version='player_history_v3_2'
                )
                JOIN games g ON g.id = pps.game_id
                LEFT JOIN source_sync_runs ssr ON ssr.id=pps.sync_run_id
                WHERE pps.id = ?
                """,
                (projection_id, recommendation_id, prop_snapshot_id),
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
    provenance = _capture_provenance(row, decision, start)
    source_category = evaluation_source_category(
        source=row.get("source"),
        sample_mode=sample_mode,
        eligibility_status=classification["eligibility_status"],
    )
    source_trust = _source_trust(row.get("source"))
    decision_snapshot = _json(row.get("decision_snapshot_json"), {})
    if not decision_snapshot:
        evidence = _json(row.get("evidence_json"), {})
        raw_model = evidence.get("raw_model") or {}
        decision_snapshot = {
            "schema_version": "prediction_decision_legacy_fallback_v1",
            "prop_snapshot_id": prop_snapshot_id,
            "projection_id": projection_id,
            "recommendation_id": recommendation_id,
            "model_version": row.get("model_version"),
            "decision_time": iso_timestamp(decision),
            "raw_model": {
                "label": raw_model.get("recommendation") or row.get("recommendation_label"),
                "side": raw_model.get("side") or row.get("recommendation_side"),
                "confidence": raw_model.get("confidence") if raw_model.get("confidence") is not None else row.get("confidence"),
            },
            "decision": {
                "label": row.get("recommendation_label"),
                "side": row.get("recommendation_side"),
                "confidence": row.get("confidence"),
                "probability_more": row.get("probability_more") if row.get("probability_more") is not None else row.get("prob_over"),
                "probability_less": row.get("probability_less") if row.get("probability_less") is not None else row.get("prob_under"),
                "projected_mean": row.get("projected_mean"),
            },
            "calibration": evidence.get("calibration") or {},
        }
    learning_eligible = bool(
        source_category == "trusted_prospective_t60"
        and row.get("prediction_decision_id")
    )
    selection_snapshot = {
        "schema_version": "prospective_evaluation_selection_v1",
        "decision_key": row.get("decision_key"),
        "source_category": source_category,
        "source_trust": source_trust,
        "learning_eligible": learning_eligible,
        "capture": {
            "policy": EVALUATION_POLICY,
            "sample_mode": sample_mode,
            "eligibility_status": classification["eligibility_status"],
            "target_time": iso_timestamp(target),
            "decision_time": iso_timestamp(decision),
            "distance_seconds": distance,
            "minutes_to_tip": provenance["minutes_to_tip"],
            "source_sync_run_id": provenance["source_sync_run_id"],
            "selection_method": selection_method,
        },
        "prediction_decision": decision_snapshot,
        "shadow_v3_2": {
            "model_version": "player_history_v3_2",
            "projected_mean": row.get("v32_projected_mean"),
            "probability_more": row.get("v32_probability_more"),
            "probability_less": row.get("v32_probability_less"),
            "label": row.get("v32_label"),
            "side": row.get("v32_side"),
            "evidence": _json(row.get("v32_evidence_json"), {}),
        } if row.get("v32_projected_mean") is not None else None,
        "market_consensus_snapshot_id": row.get("market_consensus_snapshot_id"),
        "context": {
            "context_run_id": provenance["context_run_id"],
            "status": provenance["context_review_status"],
            "availability_status": provenance["availability_status"],
            "availability_source": provenance["availability_source"],
            "availability_freshness": provenance["availability_freshness"],
            "availability_policy_default": bool(provenance["availability_policy_default"]),
            "hermes_reviewed": bool(provenance["hermes_reviewed"]),
            "game_context": _json(provenance["game_context_snapshot_json"], {}),
        },
        "cluster": {
            "family": cluster_family(row.get("prop_type")),
            "primary": True,
            "selection_policy": "highest_frozen_edge_probability_confidence",
        },
    }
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
        row.get("projection_as_of_time") or iso_timestamp(decision),
        distance,
        selection_method,
        classification["eligibility_status"],
        1,
        1 if classification["t60_qualified"] else 0,
        classification["post_tip_seconds"],
        provenance["minutes_to_tip"],
        provenance["source_sync_run_id"],
        provenance["context_run_id"],
        provenance["context_review_status"],
        provenance["availability_status"],
        provenance["availability_source"],
        provenance["availability_freshness"],
        provenance["availability_policy_default"],
        provenance["hermes_reviewed"],
        provenance["bookmaker_count"],
        provenance["offer_count"],
        provenance["game_context_snapshot_json"],
        provenance["capture_metadata_json"],
        row.get("prediction_decision_id"),
        json_dumps(decision_snapshot),
        row.get("market_consensus_snapshot_id"),
        source_category,
        source_trust,
        1 if learning_eligible else 0,
        cluster_family(row.get("prop_type")),
        1,
        json_dumps(selection_snapshot),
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
                and (
                    int(existing["distance_seconds"]) < distance
                    or (int(existing["distance_seconds"]) == distance and not prefer_equal_distance)
                )
            )
        ):
            return existing
        conn.execute(
            """
            INSERT INTO model_evaluation_samples(
              policy, sample_mode, game_id, player_id, prop_type, model_version,
              prop_snapshot_id, projection_id, recommendation_id, game_date,
              target_time, decision_time, as_of_time, distance_seconds, selection_method,
              eligibility_status, pregame_eligible, t60_qualified, post_tip_seconds,
              minutes_to_tip, source_sync_run_id, context_run_id, context_review_status,
              availability_status, availability_source, availability_freshness,
              availability_policy_default, hermes_reviewed, bookmaker_count, offer_count,
              game_context_snapshot_json, capture_metadata_json,prediction_decision_id,
              decision_snapshot_json,market_consensus_snapshot_id,evaluation_source_category,
              source_trust,learning_eligible,cluster_family,cluster_primary,selection_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
              minutes_to_tip=excluded.minutes_to_tip,
              source_sync_run_id=excluded.source_sync_run_id,
              context_run_id=excluded.context_run_id,
              context_review_status=excluded.context_review_status,
              availability_status=excluded.availability_status,
              availability_source=excluded.availability_source,
              availability_freshness=excluded.availability_freshness,
              availability_policy_default=excluded.availability_policy_default,
              hermes_reviewed=excluded.hermes_reviewed,
              bookmaker_count=excluded.bookmaker_count,
              offer_count=excluded.offer_count,
              game_context_snapshot_json=excluded.game_context_snapshot_json,
              capture_metadata_json=excluded.capture_metadata_json,
              prediction_decision_id=excluded.prediction_decision_id,
              decision_snapshot_json=excluded.decision_snapshot_json,
              market_consensus_snapshot_id=excluded.market_consensus_snapshot_id,
              evaluation_source_category=excluded.evaluation_source_category,
              source_trust=excluded.source_trust,
              learning_eligible=excluded.learning_eligible,
              cluster_family=excluded.cluster_family,
              cluster_primary=excluded.cluster_primary,
              selection_snapshot_json=excluded.selection_snapshot_json,
              updated_at=CURRENT_TIMESTAMP
            """,
            values,
        )
        _refresh_cluster_primary(
            conn,
            sample_mode=sample_mode,
            game_id=int(row["game_id"]),
            player_id=int(row["player_id"]),
            model_version=str(row["model_version"]),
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


def refresh_evaluation_provenance_for_sync(
    sync_run_id: int,
    *,
    game_id: int | None = None,
    capture_source: str | None = None,
) -> dict[str, Any]:
    consensus_params: list[Any] = [sync_run_id]
    consensus_game_filter = ""
    if game_id is not None:
        consensus_game_filter = " AND mcs.game_id=?"
        consensus_params.append(game_id)
    with connect() as conn:
        consensus_rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT mcs.main_prop_snapshot_id AS prop_snapshot_id,
                  pp.id AS projection_id,r.id AS recommendation_id
                FROM market_consensus_snapshots mcs
                JOIN prop_projections pp ON pp.id=(
                  SELECT MAX(candidate.id) FROM prop_projections candidate
                  WHERE candidate.prop_snapshot_id=mcs.main_prop_snapshot_id
                )
                JOIN recommendations r ON r.id=(
                  SELECT MAX(candidate.id) FROM recommendations candidate
                  WHERE candidate.projection_id=pp.id
                )
                WHERE mcs.source_sync_run_id=?{consensus_game_filter}
                """,
                consensus_params,
            ).fetchall()
        )
    for candidate in consensus_rows:
        record_evaluation_candidate(
            prop_snapshot_id=int(candidate["prop_snapshot_id"]),
            projection_id=int(candidate["projection_id"]),
            recommendation_id=int(candidate["recommendation_id"]),
            selection_method="market_consensus_main_closest_to_t60",
            prefer_equal_distance=True,
        )

    params: list[Any] = [sync_run_id]
    game_filter = ""
    if game_id is not None:
        game_filter = " AND pps.game_id=?"
        params.append(game_id)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT pps.*,pp.context_snapshot_json,g.commence_time,
                  ssr.sync_type,ssr.market_mode,ssr.metadata_json AS sync_metadata_json,
                  mes.id AS evaluation_sample_id,mes.decision_time,mes.selection_snapshot_json
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                JOIN prop_projections pp ON pp.id=mes.projection_id
                JOIN games g ON g.id=pps.game_id
                LEFT JOIN source_sync_runs ssr ON ssr.id=pps.sync_run_id
                WHERE pps.sync_run_id=?{game_filter}
                """,
                params,
            ).fetchall()
        )
    updated = 0
    for row in rows:
        decision = parse_timestamp(row.get("decision_time"))
        start = parse_timestamp(row.get("commence_time"))
        if not decision or not start:
            continue
        provenance = _capture_provenance(row, decision, start)
        metadata = _json(provenance["capture_metadata_json"], {})
        if capture_source:
            metadata["capture_source"] = capture_source
        selection_snapshot = _json(row.get("selection_snapshot_json"), {})
        selection_snapshot["context"] = {
            "context_run_id": provenance["context_run_id"],
            "status": provenance["context_review_status"],
            "availability_status": provenance["availability_status"],
            "availability_source": provenance["availability_source"],
            "availability_freshness": provenance["availability_freshness"],
            "availability_policy_default": bool(provenance["availability_policy_default"]),
            "hermes_reviewed": bool(provenance["hermes_reviewed"]),
            "game_context": _json(provenance["game_context_snapshot_json"], {}),
        }
        selection_snapshot.setdefault("capture", {})["capture_source"] = capture_source
        with connect() as conn:
            conn.execute(
                """
                UPDATE model_evaluation_samples SET
                  minutes_to_tip=?,source_sync_run_id=?,context_run_id=?,context_review_status=?,
                  availability_status=?,availability_source=?,availability_freshness=?,
                  availability_policy_default=?,hermes_reviewed=?,bookmaker_count=?,offer_count=?,
                  game_context_snapshot_json=?,capture_metadata_json=?,selection_snapshot_json=?,
                  updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (
                    provenance["minutes_to_tip"], provenance["source_sync_run_id"], provenance["context_run_id"],
                    provenance["context_review_status"], provenance["availability_status"],
                    provenance["availability_source"], provenance["availability_freshness"],
                    provenance["availability_policy_default"], provenance["hermes_reviewed"],
                    provenance["bookmaker_count"], provenance["offer_count"],
                    provenance["game_context_snapshot_json"], json_dumps(metadata),
                    json_dumps(selection_snapshot), row["evaluation_sample_id"],
                ),
            )
        updated += 1
    return {"sync_run_id": sync_run_id, "game_id": game_id, "updated": updated}


def refresh_evaluation_context_provenance(game_ids: list[int] | None = None) -> dict[str, Any]:
    params: list[Any] = []
    game_filter = ""
    if game_ids:
        placeholders = ",".join("?" for _ in game_ids)
        game_filter = f" AND mes.game_id IN ({placeholders})"
        params.extend(int(game_id) for game_id in game_ids)
    with connect() as conn:
        sync_rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT DISTINCT mes.source_sync_run_id,mes.game_id
                FROM model_evaluation_samples mes
                WHERE mes.sample_mode='prospective' AND mes.source_sync_run_id IS NOT NULL{game_filter}
                """,
                params,
            ).fetchall()
        )
    updated = 0
    for row in sync_rows:
        result = refresh_evaluation_provenance_for_sync(
            int(row["source_sync_run_id"]), game_id=int(row["game_id"])
        )
        updated += int(result.get("updated") or 0)
    return {"updated": updated, "games": len(sync_rows)}


def _check(name: str, passed: bool, detail: str, remediation: str | None = None) -> dict[str, Any]:
    return {
        "check": name,
        "passed": bool(passed),
        "detail": detail,
        "remediation": None if passed else remediation,
    }


def capture_self_check(sync_run_id: int | None = None) -> dict[str, Any]:
    """Verify a trusted capture actually produced usable learning evidence.

    The v1.1 chain is snapshot -> projection -> immutable decision -> evaluation
    sample -> learning-eligible cluster primary. Every link can fail silently: a
    supplemental source is rejected at the sample stage, a missing decision row
    leaves the sample legacy-only, and a non-primary sample is excluded from
    activation evidence. This reports each link so a capture that produced nothing
    usable cannot be mistaken for a successful one.
    """
    with connect() as conn:
        if sync_run_id is None:
            row = row_to_dict(
                conn.execute(
                    """
                    SELECT sync_run_id FROM player_prop_snapshots
                    WHERE source='the_odds_api' AND sync_run_id IS NOT NULL
                    ORDER BY sync_run_id DESC LIMIT 1
                    """
                ).fetchone()
            )
            sync_run_id = int(row["sync_run_id"]) if row else None
        if sync_run_id is None:
            return {
                "sync_run_id": None,
                "status": "no_capture",
                "checks": [
                    _check(
                        "trusted_capture_exists",
                        False,
                        "No trusted Odds API snapshot has ever been ingested.",
                        "Run a trusted refresh or T-60 capture once Odds API credits are available.",
                    )
                ],
                "counts": {},
                "warnings": ["No trusted capture is available to verify."],
            }
        run = row_to_dict(
            conn.execute("SELECT * FROM source_sync_runs WHERE id=?", (sync_run_id,)).fetchone()
        ) or {}
        counts = row_to_dict(
            conn.execute(
                """
                SELECT
                  (SELECT COUNT(*) FROM player_prop_snapshots
                    WHERE sync_run_id=? AND source='the_odds_api') AS snapshots,
                  (SELECT COUNT(*) FROM prop_projections pp
                    JOIN player_prop_snapshots pps ON pps.id=pp.prop_snapshot_id
                    WHERE pps.sync_run_id=? AND pps.source='the_odds_api') AS projections,
                  (SELECT COUNT(*) FROM prediction_decisions pd
                    JOIN player_prop_snapshots pps ON pps.id=pd.prop_snapshot_id
                    WHERE pps.sync_run_id=? AND pps.source='the_odds_api') AS decisions,
                  (SELECT COUNT(*) FROM market_consensus_snapshots
                    WHERE source_sync_run_id=?) AS consensus_snapshots
                """,
                (sync_run_id, sync_run_id, sync_run_id, sync_run_id),
            ).fetchone()
        ) or {}
        sample_counts = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS samples,
                  SUM(CASE WHEN t60_qualified=1 THEN 1 ELSE 0 END) AS t60_qualified,
                  SUM(CASE WHEN prediction_decision_id IS NOT NULL THEN 1 ELSE 0 END) AS immutable_linked,
                  SUM(CASE WHEN learning_eligible=1 THEN 1 ELSE 0 END) AS learning_eligible,
                  SUM(CASE WHEN cluster_primary=1 THEN 1 ELSE 0 END) AS cluster_primary,
                  SUM(CASE WHEN market_consensus_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS consensus_linked,
                  COUNT(DISTINCT game_date) AS game_dates
                FROM model_evaluation_samples
                WHERE source_sync_run_id=? AND sample_mode='prospective'
                """,
                (sync_run_id,),
            ).fetchone()
        ) or {}
        duplicate_primaries = rows_to_dicts(
            conn.execute(
                """
                SELECT game_id,player_id,cluster_family,COUNT(*) AS primary_count
                FROM model_evaluation_samples
                WHERE source_sync_run_id=? AND sample_mode='prospective' AND cluster_primary=1
                GROUP BY game_id,player_id,cluster_family,model_version
                HAVING COUNT(*) > 1
                """,
                (sync_run_id,),
            ).fetchall()
        )

    merged = {
        "snapshots": int(counts.get("snapshots") or 0),
        "projections": int(counts.get("projections") or 0),
        "decisions": int(counts.get("decisions") or 0),
        "consensus_snapshots": int(counts.get("consensus_snapshots") or 0),
        "samples": int(sample_counts.get("samples") or 0),
        "t60_qualified": int(sample_counts.get("t60_qualified") or 0),
        "immutable_linked": int(sample_counts.get("immutable_linked") or 0),
        "learning_eligible": int(sample_counts.get("learning_eligible") or 0),
        "cluster_primary": int(sample_counts.get("cluster_primary") or 0),
        "consensus_linked": int(sample_counts.get("consensus_linked") or 0),
        "game_dates": int(sample_counts.get("game_dates") or 0),
    }
    checks = [
        _check(
            "trusted_snapshots_written",
            merged["snapshots"] > 0,
            f"{merged['snapshots']} trusted snapshots stored for sync run {sync_run_id}.",
            "Confirm the refresh targeted The Odds API and that the bookmaker filter did not remove every offer.",
        ),
        _check(
            "projections_written",
            merged["projections"] > 0,
            f"{merged['projections']} projections stored.",
            "Check _insert_projection for errors; a projection failure blocks every downstream link.",
        ),
        _check(
            "immutable_decisions_written",
            merged["decisions"] > 0,
            f"{merged['decisions']} immutable prediction decisions stored.",
            "store_prediction_decision did not run. Without it no sample can ever be learning-eligible.",
        ),
        _check(
            "evaluation_samples_created",
            merged["samples"] > 0,
            f"{merged['samples']} prospective evaluation samples created.",
            "record_evaluation_candidate rejected every row. Verify the source is the_odds_api and the snapshot is pre-tip.",
        ),
        _check(
            "t60_qualified_present",
            merged["t60_qualified"] > 0,
            f"{merged['t60_qualified']} samples fall inside the T-60 window.",
            "Capture inside the recommended window; snapshots outside it are recorded as early pregame only.",
        ),
        _check(
            "samples_linked_to_decisions",
            merged["samples"] == 0 or merged["immutable_linked"] == merged["samples"],
            f"{merged['immutable_linked']} of {merged['samples']} samples link to an immutable decision.",
            "Samples exist without decision rows. They stay legacy-only and are excluded from activation evidence.",
        ),
        _check(
            "learning_eligible_present",
            merged["learning_eligible"] > 0,
            f"{merged['learning_eligible']} samples are learning-eligible.",
            "This capture produced no usable learning evidence. Do not count it toward the activation sample.",
        ),
        _check(
            "cluster_primary_assigned",
            merged["learning_eligible"] == 0 or merged["cluster_primary"] > 0,
            f"{merged['cluster_primary']} samples are cluster primary.",
            "No cluster primary was selected, so correlated markets cannot be deduplicated for evaluation.",
        ),
        _check(
            "cluster_primary_unique",
            not duplicate_primaries,
            f"{len(duplicate_primaries)} cluster groups have more than one primary.",
            "Duplicate primaries inflate the sample. Re-run cluster primary selection for the affected groups.",
        ),
        _check(
            "market_consensus_captured",
            merged["consensus_snapshots"] > 0,
            f"{merged['consensus_snapshots']} market consensus snapshots stored.",
            "Consensus is the evaluation benchmark. Without it model-vs-market cannot be scored for this capture.",
        ),
    ]
    failed = [check for check in checks if not check["passed"]]
    return {
        "sync_run_id": sync_run_id,
        "sync_run": {
            "status": run.get("status"),
            "sync_type": run.get("sync_type"),
            "market_mode": run.get("market_mode"),
            "started_at": run.get("started_at"),
            "finished_at": run.get("finished_at"),
        },
        "status": "pass" if not failed else "fail",
        "checks": checks,
        "failed_checks": [check["check"] for check in failed],
        "counts": merged,
        "duplicate_primary_groups": duplicate_primaries,
        "warnings": [check["remediation"] for check in failed if check["remediation"]],
    }


def capture_readiness_status() -> dict[str, Any]:
    """Whether the trusted evaluation chain has ever produced learning evidence."""
    with connect() as conn:
        totals = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS prospective_samples,
                  SUM(CASE WHEN learning_eligible=1 THEN 1 ELSE 0 END) AS learning_eligible,
                  SUM(CASE WHEN learning_eligible=1 AND cluster_primary=1 THEN 1 ELSE 0 END)
                    AS captured_primary,
                  SUM(CASE WHEN learning_eligible=1 AND cluster_primary=1 AND graded=1 THEN 1 ELSE 0 END)
                    AS learning_primary,
                  COUNT(DISTINCT CASE WHEN learning_eligible=1 AND cluster_primary=1 AND graded=1
                                      THEN COALESCE(slate_date, game_date) END) AS learning_dates,
                  COUNT(DISTINCT CASE WHEN learning_eligible=1 AND cluster_primary=1 AND graded=1
                                      THEN player_id || '-' || game_id END) AS learning_player_games,
                  COUNT(DISTINCT CASE WHEN learning_eligible=1 AND cluster_primary=1 AND graded=1
                                      THEN game_id END) AS learning_games,
                  SUM(CASE WHEN learning_eligible=1 AND cluster_primary=1 AND graded=0 THEN 1 ELSE 0 END)
                    AS awaiting_grade
                FROM (
                  SELECT m.*,
                    -- Only a graded sample is evidence. Counting captures instead
                    -- overstated progress by the entire backlog whenever grading
                    -- fell behind - and it silently fell behind for nine days.
                    CASE WHEN EXISTS (
                      SELECT 1 FROM outcomes o
                      WHERE o.prop_snapshot_id = m.prop_snapshot_id AND o.actual_value IS NOT NULL
                    ) THEN 1 ELSE 0 END AS graded,
                    -- The activation gate counts independent game DATES because
                    -- samples from one evening share an information environment
                    -- and are not independent evidence. game_date is UTC, which
                    -- rolls over at 7pm Chicago - mid-slate - so a 6pm and a
                    -- 7:30pm tip on the same night counted as two dates and
                    -- quietly inflated the independence the gate is meant to
                    -- guarantee. Shifting to the league's own evening fixes it;
                    -- the WNBA season runs entirely in daylight time, so the
                    -- offset is constant.
                    date(g.commence_time, '-5 hours') AS slate_date
                  FROM model_evaluation_samples m
                  LEFT JOIN games g ON g.id = m.game_id
                )
                WHERE sample_mode='prospective' AND t60_qualified=1
                """
            ).fetchone()
        ) or {}
        trusted_decisions = int(
            conn.execute(
                """
                SELECT COUNT(*) FROM prediction_decisions pd
                JOIN player_prop_snapshots pps ON pps.id=pd.prop_snapshot_id
                WHERE pps.source='the_odds_api'
                """
            ).fetchone()[0]
            or 0
        )
    learning_primary = int(totals.get("learning_primary") or 0)
    learning_dates = int(totals.get("learning_dates") or 0)
    # The capture chain is proven the moment it produces a learning-eligible
    # primary. Grading is a separate downstream step, so a captured-but-ungraded
    # sample still proves capture works - it just does not count as evidence yet.
    chain_proven = int(totals.get("captured_primary") or 0) > 0
    return {
        "chain_proven": chain_proven,
        "trusted_immutable_decisions": trusted_decisions,
        "prospective_t60_samples": int(totals.get("prospective_samples") or 0),
        "learning_eligible_samples": int(totals.get("learning_eligible") or 0),
        "learning_eligible_cluster_primary": learning_primary,
        "learning_eligible_game_dates": learning_dates,
        # Reported alongside the row count because the row count is not a count of
        # independent observations. Up to three props share one player-game and so
        # one minutes outcome; a whole slate shares one information environment.
        # 364 rows was 147 player-games from 14 games - roughly an order of
        # magnitude less evidence than the headline implies.
        "learning_eligible_player_games": int(totals.get("learning_player_games") or 0),
        "learning_eligible_games": int(totals.get("learning_games") or 0),
        "awaiting_grade": int(totals.get("awaiting_grade") or 0),
        "required_samples": 200,
        "required_game_dates": 20,
        "samples_remaining": max(0, 200 - learning_primary),
        "game_dates_remaining": max(0, 20 - learning_dates),
        "message": (
            f"{learning_primary} of 200 graded cluster-primary samples across "
            f"{learning_dates} of 20 game dates "
            f"({int(totals.get('learning_player_games') or 0)} player-games, "
            f"{int(totals.get('learning_games') or 0)} games"
            + (f", {int(totals.get('awaiting_grade') or 0)} awaiting grade" if totals.get("awaiting_grade") else "")
            + ")."
            if chain_proven
            else (
                "The trusted capture chain has never produced a learning-eligible sample. "
                "Verify it with a capture self-check before counting any evidence."
            )
        ),
    }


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
        decision_coverage = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS total,
                  SUM(CASE WHEN prediction_decision_id IS NOT NULL THEN 1 ELSE 0 END) AS immutable_decision_rows,
                  SUM(CASE WHEN decision_snapshot_json IS NOT NULL AND decision_snapshot_json<>'{}' THEN 1 ELSE 0 END) AS frozen_payload_rows,
                  SUM(CASE WHEN market_consensus_snapshot_id IS NOT NULL THEN 1 ELSE 0 END) AS market_consensus_rows,
                  SUM(CASE WHEN learning_eligible=1 THEN 1 ELSE 0 END) AS learning_eligible_rows,
                  SUM(CASE WHEN cluster_primary=1 THEN 1 ELSE 0 END) AS cluster_primary_rows
                FROM model_evaluation_samples
                WHERE sample_mode='prospective' AND t60_qualified=1
                """
            ).fetchone()
        ) or {}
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
        source_categories = rows_to_dicts(
            conn.execute(
                """
                SELECT evaluation_source_category,source_trust,learning_eligible,
                  COUNT(*) AS count,COUNT(DISTINCT game_date) AS game_date_count
                FROM model_evaluation_samples
                GROUP BY evaluation_source_category,source_trust,learning_eligible
                ORDER BY evaluation_source_category,source_trust,learning_eligible DESC
                """
            ).fetchall()
        )
    eligibility_counts = {key: 0 for key in ("t60_qualified", "early_pregame", "post_tip_ineligible", "missing_time")}
    distance_histogram = [
        {"label": label, "min_minutes": low, "max_minutes": high, "count": 0, "qualified_count": 0}
        for label, low, high in CAPTURE_DISTANCE_BUCKETS
    ]
    for row in snapshot_rows:
        classified = classify_evaluation_snapshot(row.get("ingested_at") or row.get("source_updated_at"), row.get("commence_time"))
        eligibility_counts[classified["eligibility_status"]] += 1
        minutes_to_tip = classified.get("minutes_to_tip")
        if minutes_to_tip is None or not classified["pregame_eligible"]:
            continue
        distance_minutes = float(minutes_to_tip)
        for bucket, (_, low, high) in zip(distance_histogram, CAPTURE_DISTANCE_BUCKETS):
            if distance_minutes >= low and (high is None or distance_minutes < high):
                bucket["count"] += 1
                if classified["t60_qualified"]:
                    bucket["qualified_count"] += 1
                break
    prospective_dates = max((
        int(row.get("game_date_count") or 0)
        for row in samples
        if row.get("sample_mode") == "prospective" and row.get("eligibility_status") == "t60_qualified"
    ), default=0)
    immutable_count = int(decision_coverage.get("immutable_decision_rows") or 0)
    warnings: list[str] = []
    if any(row.get("sample_mode") == "retrospective" for row in samples):
        warnings.append("Retrospective T-60 samples are reconstructed and must not be mixed with prospective samples.")
    if int(decision_coverage.get("total") or 0) > immutable_count:
        warnings.append("Legacy T-60 samples without immutable prediction decisions are excluded from calibration and activation evidence.")
    return {
        "policy": EVALUATION_POLICY,
        "capture_band_minutes": {
            "min_minutes_to_tip": PREGAME_MIN_MINUTES_TO_TIP,
            "max_minutes_to_tip": PREGAME_MAX_MINUTES_TO_TIP,
        },
        "window_description": (
            f"Pregame capture band: decision time between T-{PREGAME_MAX_MINUTES_TO_TIP} and "
            f"T-{PREGAME_MIN_MINUTES_TO_TIP}. Distance to tip is recorded per sample so near-tip "
            "captures can be compared against earlier ones."
        ),
        "distance_histogram": distance_histogram,
        "samples": samples,
        "eligibility": eligibility_counts,
        "excluded_from_t60": eligibility_counts["early_pregame"] + eligibility_counts["post_tip_ineligible"] + eligibility_counts["missing_time"],
        "projection_provenance": provenance,
        "active_calibration_profiles": profiles,
        "immutable_decision_coverage": decision_coverage,
        "source_categories": source_categories,
        "prospective_game_date_count": prospective_dates,
        "calibration_eligible": prospective_dates >= 20 and immutable_count >= 200,
        "warnings": warnings,
    }
