from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .clv import clv_block
from .hermes_edge_analysis import latest_edge_analysis_compact
from .notifications import create_notification
from .queries import latest_sync, prop_detail, prop_evidence


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_side(value: str | None) -> str | None:
    text = str(value or "").strip().upper()
    if text in {"OVER", "MORE"}:
        return "MORE"
    if text in {"UNDER", "LESS"}:
        return "LESS"
    return None


def _side_probability(detail: dict[str, Any], side: str | None) -> float | None:
    if side == "LESS":
        value = detail.get("probability_less") or detail.get("prob_under")
    else:
        value = detail.get("probability_more") or detail.get("prob_over")
    return float(value) if value is not None else None


def _label_rank(label: str | None) -> int:
    return {"PLAY": 4, "LEAN": 3, "PASS": 2, "AVOID": 1}.get(str(label or "").upper(), 0)


def _offer_sort_key(offer: dict[str, Any]) -> tuple[Any, ...]:
    side = normalize_side(offer.get("recommended_side"))
    line = float(offer.get("line_value") or 0)
    side_line_score = -line if side == "MORE" else line if side == "LESS" else 0
    return (
        _label_rank(offer.get("recommendation")),
        int(offer.get("confidence") or 0),
        float(offer.get("probability") or 0),
        side_line_score,
        str(offer.get("source_updated_at") or offer.get("ingested_at") or ""),
    )


def _detail_with_ids(prop_snapshot_id: int) -> dict[str, Any] | None:
    detail = prop_detail(prop_snapshot_id)
    if detail is None:
        return None
    with connect() as conn:
        row = conn.execute(
            """
            SELECT pp.id AS projection_id, r.id AS recommendation_id
            FROM player_prop_snapshots pps
            LEFT JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
            LEFT JOIN recommendations r ON r.projection_id = pp.id
            WHERE pps.id = ?
            ORDER BY pp.id DESC
            LIMIT 1
            """,
            (prop_snapshot_id,),
        ).fetchone()
    ids = row_to_dict(row) or {}
    detail.update(ids)
    return detail


def _offer_from_detail(detail: dict[str, Any]) -> dict[str, Any]:
    evidence = prop_evidence(int(detail["id"])) or {}
    projection = evidence.get("projection") or {}
    readiness = evidence.get("readiness") or {}
    availability = evidence.get("availability") or {}
    side = normalize_side(detail.get("side"))
    return {
        "prop_snapshot_id": detail.get("id"),
        "sync_run_id": detail.get("sync_run_id"),
        "bookmaker": detail.get("bookmaker"),
        "line_value": detail.get("line_value"),
        "over_price": detail.get("over_price"),
        "under_price": detail.get("under_price"),
        "recommendation": detail.get("label"),
        "recommended_side": side,
        "probability": _side_probability(detail, side),
        "confidence": detail.get("confidence"),
        "projected_mean": detail.get("projected_mean"),
        "readiness": readiness,
        "readiness_status": readiness.get("status"),
        "actionable": bool(readiness.get("actionable")),
        "availability": availability,
        "availability_status": availability.get("player_status"),
        "source_updated_at": detail.get("source_updated_at"),
        "ingested_at": detail.get("ingested_at"),
    }


def _current_offer_details(item: dict[str, Any]) -> list[dict[str, Any]]:
    sync = latest_sync("the_odds_api", "success") or latest_sync("the_odds_api")
    params: list[Any] = [item["game_id"], item["player_id"], item["prop_type"]]
    sync_clause = ""
    with connect() as conn:
        if sync:
            has_rows = conn.execute(
                """
                SELECT 1
                FROM player_prop_snapshots
                WHERE game_id = ? AND player_id = ? AND prop_type = ? AND sync_run_id = ?
                LIMIT 1
                """,
                (*params, sync["id"]),
            ).fetchone()
            if has_rows:
                sync_clause = "AND sync_run_id = ?"
                params.append(sync["id"])
            else:
                sync_clause = "AND ingested_at >= ?"
                params.append(sync["started_at"])
        rows = conn.execute(
            f"""
            SELECT id
            FROM player_prop_snapshots
            WHERE game_id = ? AND player_id = ? AND prop_type = ?
              {sync_clause}
            ORDER BY id DESC
            """,
            params,
        ).fetchall()
    details: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()
    for row in rows:
        detail = _detail_with_ids(int(row["id"]))
        if not detail:
            continue
        key = (str(detail.get("bookmaker")), float(detail.get("line_value") or 0))
        if key in seen:
            continue
        seen.add(key)
        details.append(detail)
    return details


def _current_offers(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [_offer_from_detail(detail) for detail in _current_offer_details(item)]


def _best_offer(offers: list[dict[str, Any]]) -> dict[str, Any] | None:
    return sorted(offers, key=_offer_sort_key, reverse=True)[0] if offers else None


def _same_book_offer(item: dict[str, Any], offers: list[dict[str, Any]]) -> dict[str, Any] | None:
    book = item.get("watched_bookmaker")
    if not book:
        return None
    matching = [offer for offer in offers if offer.get("bookmaker") == book]
    return sorted(matching, key=_offer_sort_key, reverse=True)[0] if matching else None


def _line_direction(side: str | None, delta: float | None) -> str:
    if delta is None or delta == 0:
        return "neutral"
    if side == "MORE":
        return "better" if delta < 0 else "worse"
    if side == "LESS":
        return "better" if delta > 0 else "worse"
    return "neutral"


def movement_summary(item: dict[str, Any], current_best: dict[str, Any] | None, same_book: dict[str, Any] | None) -> dict[str, Any]:
    watched_line = item.get("watched_line_value")
    watched_side = normalize_side(item.get("watched_side"))
    current_line = current_best.get("line_value") if current_best else None
    same_book_line = same_book.get("line_value") if same_book else None
    line_delta = float(current_line) - float(watched_line) if current_line is not None and watched_line is not None else None
    same_book_line_delta = (
        float(same_book_line) - float(watched_line) if same_book_line is not None and watched_line is not None else None
    )
    over_delta = (
        int(current_best["over_price"]) - int(item["created_from_over_price"])
        if current_best
        and current_best.get("over_price") is not None
        and item.get("created_from_over_price") is not None
        else None
    )
    under_delta = (
        int(current_best["under_price"]) - int(item["created_from_under_price"])
        if current_best
        and current_best.get("under_price") is not None
        and item.get("created_from_under_price") is not None
        else None
    )
    probability = current_best.get("probability") if current_best else None
    confidence = current_best.get("confidence") if current_best else None
    readiness = current_best.get("readiness_status") if current_best else None
    availability = current_best.get("availability_status") if current_best else None
    recommendation = current_best.get("recommendation") if current_best else None
    parts: list[str] = []
    if line_delta is not None and line_delta != 0:
        parts.append(f"Best line moved from {watched_line} to {current_line}.")
    if recommendation and recommendation != item.get("created_from_recommendation_label"):
        parts.append(f"Recommendation changed from {item.get('created_from_recommendation_label')} to {recommendation}.")
    if readiness and readiness != item.get("created_from_readiness_status"):
        parts.append(f"Readiness changed from {item.get('created_from_readiness_status')} to {readiness}.")
    if not parts:
        parts.append("No major watchlist movement detected.")
    return {
        "line_moved": line_delta is not None and line_delta != 0,
        "line_delta": line_delta,
        "line_direction": _line_direction(watched_side, line_delta),
        "same_book_line": same_book_line,
        "same_book_line_delta": same_book_line_delta,
        "same_book_line_direction": _line_direction(watched_side, same_book_line_delta),
        "price_moved": (over_delta not in {None, 0}) or (under_delta not in {None, 0}),
        "over_price_delta": over_delta,
        "under_price_delta": under_delta,
        "best_book_changed": bool(current_best and item.get("watched_bookmaker") and current_best.get("bookmaker") != item.get("watched_bookmaker")),
        "same_book_available": same_book is not None if item.get("watched_bookmaker") else None,
        "recommendation_changed": recommendation is not None and recommendation != item.get("created_from_recommendation_label"),
        "old_recommendation": item.get("created_from_recommendation_label"),
        "new_recommendation": recommendation,
        "confidence_delta": int(confidence) - int(item["created_from_confidence"])
        if confidence is not None and item.get("created_from_confidence") is not None
        else None,
        "probability_delta": round(float(probability) - float(item["created_from_probability"]), 4)
        if probability is not None and item.get("created_from_probability") is not None
        else None,
        "readiness_changed": readiness is not None and readiness != item.get("created_from_readiness_status"),
        "old_readiness": item.get("created_from_readiness_status"),
        "new_readiness": readiness,
        "availability_changed": availability is not None and availability != item.get("created_from_availability_status"),
        "old_availability": item.get("created_from_availability_status"),
        "new_availability": availability,
        "summary": " ".join(parts),
    }


def _insert_event(
    item_id: int,
    event_type: str,
    message: str,
    *,
    sync_run_id: int | None = None,
    prop_snapshot_id: int | None = None,
    old_value: Any = None,
    new_value: Any = None,
    severity: str = "info",
    payload: dict[str, Any] | None = None,
) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO watchlist_events(
              watchlist_item_id, event_type, sync_run_id, prop_snapshot_id, message,
              old_value, new_value, severity, payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                event_type,
                sync_run_id,
                prop_snapshot_id,
                message,
                None if old_value is None else str(old_value),
                None if new_value is None else str(new_value),
                severity,
                json_dumps(payload or {}),
            ),
        )
    if event_type in {"recommendation_changed", "readiness_changed", "availability_changed", "graded"}:
        level = "warning" if severity in {"warning", "important"} else "info"
        create_notification(
            level=level,
            category="watchlist",
            title="Watchlist changed",
            message=message,
            source="watchlist",
            related_entity_type="watchlist_item",
            related_entity_id=item_id,
            action_label="Open watchlist",
            action_href="/watchlist",
            dedupe_key=f"watchlist:{item_id}:{event_type}:{sync_run_id or 'none'}:{new_value}",
            dedupe_minutes=120,
        )


def _snapshot_offer(item_id: int, offer: dict[str, Any] | None) -> None:
    if not offer:
        return
    with connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO watchlist_offer_snapshots(
              watchlist_item_id, prop_snapshot_id, sync_run_id, bookmaker, line_value,
              over_price, under_price, recommendation, recommended_side, probability,
              confidence, readiness_status, actionable, source_updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                offer.get("prop_snapshot_id"),
                offer.get("sync_run_id"),
                offer.get("bookmaker"),
                offer.get("line_value"),
                offer.get("over_price"),
                offer.get("under_price"),
                offer.get("recommendation"),
                offer.get("recommended_side"),
                offer.get("probability"),
                offer.get("confidence"),
                offer.get("readiness_status"),
                1 if offer.get("actionable") else 0,
                offer.get("source_updated_at"),
            ),
        )


def _grading_result(item: dict[str, Any]) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT o.*, gr.hit, gr.projection_error, gr.closing_line_value
            FROM outcomes o
            LEFT JOIN graded_results gr ON gr.outcome_id = o.id
            JOIN player_prop_snapshots pps ON pps.id = o.prop_snapshot_id
            WHERE pps.game_id = ? AND pps.player_id = ? AND pps.prop_type = ?
            ORDER BY o.graded_at DESC, o.id DESC
            LIMIT 1
            """,
            (item["game_id"], item["player_id"], item["prop_type"]),
        ).fetchone()
    return row_to_dict(row)


def _supplemental_offers(item: dict[str, Any]) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  id, source, provider, bookmaker, prop_type, market_label, line_value,
                  over_price, under_price, source_updated_at, source_start_time,
                  source_home_team, source_away_team, fetched_at, confidence, parse_status
                FROM supplemental_prop_offers
                WHERE game_id = ?
                  AND player_id = ?
                  AND prop_type = ?
                ORDER BY fetched_at DESC, confidence DESC, id DESC
                LIMIT 10
                """,
                (item.get("game_id"), item.get("player_id"), item.get("prop_type")),
            ).fetchall()
        )
    for row in rows:
        row["trusted_level"] = "experimental"
        row["used_for_recommendation"] = False
    return rows


def _at_watch_context(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "conviction": {
            "score": item.get("created_from_conviction_score"),
            "label": item.get("created_from_conviction_label"),
        },
        "readiness": {
            "status": item.get("created_from_readiness_status"),
        },
        "availability": {
            "status": item.get("created_from_availability_status"),
            "source": item.get("created_from_availability_source"),
            "freshness": item.get("created_from_availability_freshness"),
            "policy_default": bool(item.get("created_from_availability_policy_default")),
        },
        "market_vs_model": {
            "edge": item.get("created_from_market_vs_model_edge"),
            "model_probability": item.get("created_from_model_probability"),
            "market_probability": item.get("created_from_market_probability"),
        },
        "top_signals": _loads(item.get("created_from_top_signals_json"), []),
        "known_gaps": _loads(item.get("created_from_known_gaps_json"), []),
        "context_review": {
            "status": item.get("created_from_context_review_status") or "unknown",
            "warning_count": item.get("created_from_context_warning_count") or 0,
            "messages": _loads(item.get("created_from_context_warnings_json"), []),
            "sources": _loads(item.get("created_from_context_sources_json"), []),
        },
        "evaluation_sample": bool(item.get("evaluation_sample")),
    }


def _item_response(item: dict[str, Any], *, persist_snapshot: bool = False, create_events: bool = False) -> dict[str, Any]:
    offers = _current_offers(item)
    best = _best_offer(offers)
    same_book = _same_book_offer(item, offers)
    movement = movement_summary(item, best, same_book)
    result = _grading_result(item)
    clv = clv_block(
        game_id=item.get("game_id"),
        player_id=item.get("player_id"),
        prop_type=item.get("prop_type"),
        side=item.get("watched_side"),
        watched_line=item.get("watched_line_value"),
        watched_bookmaker=item.get("watched_bookmaker"),
        watched_over_price=item.get("created_from_over_price"),
        watched_under_price=item.get("created_from_under_price"),
    )
    if persist_snapshot:
        _snapshot_offer(int(item["id"]), best)
    if create_events:
        _events_from_movement(item, best, movement, result)
        _events_from_clv(item, clv, best)
    with connect() as conn:
        recent_events = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM watchlist_events
                WHERE watchlist_item_id = ?
                ORDER BY event_time DESC, id DESC
                LIMIT 8
                """,
                (item["id"],),
            ).fetchall()
        )
        event_count = int(
            conn.execute(
                "SELECT COUNT(*) AS count FROM watchlist_events WHERE watchlist_item_id = ?",
                (item["id"],),
            ).fetchone()["count"]
        )
    for event in recent_events:
        event["payload"] = _loads(event.pop("payload_json", None), {})
    return {
        **item,
        "current_best_offer": best,
        "same_book_offer": same_book,
        "latest_offers": offers,
        "movement": movement,
        "clv": clv,
        "at_watch_context": _at_watch_context(item),
        "hermes_edge_analysis": latest_edge_analysis_compact(item.get("prop_snapshot_id")),
        "supplemental_offers": _supplemental_offers(item),
        "result": result,
        "recent_events": recent_events,
        "event_count": event_count,
    }


def _events_from_clv(item: dict[str, Any], clv: dict[str, Any], best: dict[str, Any] | None) -> None:
    if not clv.get("available"):
        return
    item_id = int(item["id"])
    sync_run_id = best.get("sync_run_id") if best else item.get("created_from_sync_run_id")
    _insert_event(
        item_id,
        "closing_line_available",
        f"Closing proxy available at {clv.get('closing_line')} from {clv.get('closing_bookmaker')}.",
        sync_run_id=sync_run_id,
        prop_snapshot_id=clv.get("closing_snapshot_id"),
        new_value=clv.get("closing_line"),
        payload=clv,
    )
    _insert_event(
        item_id,
        "clv_updated",
        f"Side-adjusted CLV is {clv.get('side_adjusted_clv')}.",
        sync_run_id=sync_run_id,
        prop_snapshot_id=clv.get("closing_snapshot_id"),
        new_value=clv.get("side_adjusted_clv"),
        severity="important" if clv.get("beat_closing_line") else "info",
        payload=clv,
    )


def _events_from_movement(
    item: dict[str, Any],
    best: dict[str, Any] | None,
    movement: dict[str, Any],
    result: dict[str, Any] | None,
) -> None:
    sync_run_id = best.get("sync_run_id") if best else None
    prop_snapshot_id = best.get("prop_snapshot_id") if best else None
    item_id = int(item["id"])
    if best is None:
        _insert_event(item_id, "offer_disappeared", "No current offer is available for this watched market.", severity="warning")
        return
    if movement["line_moved"]:
        _insert_event(
            item_id,
            "line_moved",
            f"Best line moved from {item.get('watched_line_value')} to {best.get('line_value')}.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=prop_snapshot_id,
            old_value=item.get("watched_line_value"),
            new_value=best.get("line_value"),
            severity="important" if movement["line_direction"] == "better" else "warning",
            payload=movement,
        )
    if movement["price_moved"]:
        _insert_event(
            item_id,
            "price_moved",
            "Best offer price changed.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=prop_snapshot_id,
            old_value=f"{item.get('created_from_over_price')}/{item.get('created_from_under_price')}",
            new_value=f"{best.get('over_price')}/{best.get('under_price')}",
            payload=movement,
        )
    if movement["best_book_changed"]:
        _insert_event(
            item_id,
            "best_book_changed",
            f"Best book changed from {item.get('watched_bookmaker')} to {best.get('bookmaker')}.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=prop_snapshot_id,
            old_value=item.get("watched_bookmaker"),
            new_value=best.get("bookmaker"),
            severity="important",
            payload=movement,
        )
    if movement["recommendation_changed"]:
        _insert_event(
            item_id,
            "recommendation_changed",
            f"Recommendation changed from {movement['old_recommendation']} to {movement['new_recommendation']}.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=prop_snapshot_id,
            old_value=movement["old_recommendation"],
            new_value=movement["new_recommendation"],
            severity="important",
            payload=movement,
        )
    if movement["readiness_changed"]:
        _insert_event(
            item_id,
            "readiness_changed",
            f"Readiness changed from {movement['old_readiness']} to {movement['new_readiness']}.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=prop_snapshot_id,
            old_value=movement["old_readiness"],
            new_value=movement["new_readiness"],
            severity="important",
            payload=movement,
        )
    if movement["availability_changed"]:
        _insert_event(
            item_id,
            "availability_changed",
            f"Availability changed from {movement['old_availability']} to {movement['new_availability']}.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=prop_snapshot_id,
            old_value=movement["old_availability"],
            new_value=movement["new_availability"],
            severity="warning",
            payload=movement,
        )
    if item.get("watched_bookmaker") and movement["same_book_available"] is False:
        _insert_event(
            item_id,
            "offer_disappeared",
            f"{item.get('watched_bookmaker')} no longer has a current offer for this market.",
            sync_run_id=sync_run_id,
            severity="warning",
        )
    if result:
        _insert_event(
            item_id,
            "graded",
            f"Watched market graded {result.get('result')}.",
            sync_run_id=sync_run_id,
            prop_snapshot_id=result.get("prop_snapshot_id"),
            new_value=result.get("result"),
            severity="important",
            payload=result,
        )


def create_watchlist_item(
    prop_snapshot_id: int,
    group_id: str | None = None,
    watched_side: str | None = None,
    watched_bookmaker: str | None = None,
    notes: str | None = None,
    evaluation_sample: bool = False,
) -> dict[str, Any]:
    detail = _detail_with_ids(prop_snapshot_id)
    if detail is None:
        raise ValueError("Prop not found.")
    evidence = prop_evidence(prop_snapshot_id) or {}
    readiness = evidence.get("readiness") or {}
    availability = evidence.get("availability") or {}
    conviction = evidence.get("conviction") or {}
    market_vs_model = evidence.get("market_vs_model") or {}
    corroboration = evidence.get("corroboration") or {}
    context_review = ((evidence.get("context_refresh") or {}).get("context_review") or {})
    top_signals = [
        signal.get("label") or signal.get("name")
        for signal in (corroboration.get("primary_supporting_signals") or [])[:2]
        if signal.get("label") or signal.get("name")
    ]
    known_gaps = (conviction.get("known_gaps") or corroboration.get("known_gaps") or [])[:5]
    availability_freshness = availability.get("freshness_status")
    availability_source = availability.get("source")
    availability_policy_default = availability_freshness == "policy_default" or availability_source == "availability_default_policy"
    side = normalize_side(watched_side) or normalize_side(detail.get("side"))
    book = watched_bookmaker or detail.get("bookmaker")
    group_key = group_id or f"{detail.get('game_id')}_{detail.get('player_id')}_{detail.get('prop_type')}"
    with connect() as conn:
        duplicate = conn.execute(
            """
            SELECT *
            FROM watchlist_items
            WHERE status = 'active'
              AND group_key = ?
              AND ((watched_side IS NULL AND ? IS NULL) OR watched_side = ?)
              AND ((watched_bookmaker IS NULL AND ? IS NULL) OR watched_bookmaker = ?)
            ORDER BY id DESC
            LIMIT 1
            """,
            (group_key, side, side, book, book),
        ).fetchone()
        if duplicate:
            item = row_to_dict(duplicate) or {}
            return {"duplicate": True, "item": _item_response(item)}
        cur = conn.execute(
            """
            INSERT INTO watchlist_items(
              prop_snapshot_id, game_id, player_id, player_name, team, opponent,
              prop_type, market_label, group_key, watched_side, watched_bookmaker,
              watched_line_value, watched_prop_snapshot_id, created_from_sync_run_id,
              created_from_projection_id, created_from_recommendation_id,
              created_from_readiness_status, created_from_availability_status,
              created_from_recommendation_label, created_from_probability,
              created_from_confidence, created_from_projected_mean,
              created_from_over_price, created_from_under_price,
              created_from_conviction_score, created_from_conviction_label,
              created_from_market_vs_model_edge, created_from_model_probability,
              created_from_market_probability, created_from_availability_source,
              created_from_availability_freshness,
              created_from_availability_policy_default,
              created_from_top_signals_json, created_from_known_gaps_json,
              created_from_context_review_status, created_from_context_warning_count,
              created_from_context_warnings_json, created_from_context_sources_json,
              evaluation_sample, notes, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (
                prop_snapshot_id,
                detail.get("game_id"),
                detail.get("player_id"),
                detail.get("player_name"),
                None,
                None,
                detail.get("prop_type"),
                detail.get("market_label"),
                group_key,
                side,
                book,
                detail.get("line_value"),
                prop_snapshot_id,
                detail.get("sync_run_id"),
                detail.get("projection_id"),
                detail.get("recommendation_id"),
                readiness.get("status"),
                availability.get("player_status"),
                detail.get("label"),
                _side_probability(detail, side),
                detail.get("confidence"),
                detail.get("projected_mean"),
                detail.get("over_price"),
                detail.get("under_price"),
                conviction.get("score"),
                conviction.get("label"),
                market_vs_model.get("raw_probability_edge"),
                market_vs_model.get("model_probability"),
                market_vs_model.get("market_probability"),
                availability_source,
                availability_freshness,
                1 if availability_policy_default else 0,
                json_dumps(top_signals),
                json_dumps(known_gaps),
                context_review.get("context_review_status"),
                int(context_review.get("warning_count") or 0),
                json_dumps(context_review.get("messages") or []),
                json_dumps(context_review.get("sources") or []),
                1 if evaluation_sample else 0,
                notes,
            ),
        )
        item_id = int(cur.lastrowid)
        item = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone()) or {}
    _insert_event(item_id, "created", "Added watched market.", sync_run_id=detail.get("sync_run_id"), prop_snapshot_id=prop_snapshot_id)
    response = _item_response(item, persist_snapshot=True)
    return {"duplicate": False, "item": response}


def list_watchlist_items(include_archived: bool = False) -> dict[str, Any]:
    clause = "" if include_archived else "WHERE status = 'active'"
    with connect() as conn:
        items = rows_to_dicts(
            conn.execute(
                f"""
                SELECT *
                FROM watchlist_items
                {clause}
                ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, created_at DESC, id DESC
                """
            ).fetchall()
        )
    rows = [_item_response(item) for item in items]
    summary = {
        "active": sum(1 for item in rows if item.get("status") == "active"),
        "actionable": sum(1 for item in rows if (item.get("current_best_offer") or {}).get("actionable")),
        "needs_review": sum(1 for item in rows if (item.get("current_best_offer") or {}).get("readiness_status") == "needs_review"),
        "line_moved": sum(1 for item in rows if (item.get("movement") or {}).get("line_moved")),
        "recommendation_changed": sum(1 for item in rows if (item.get("movement") or {}).get("recommendation_changed")),
        "availability_changed": sum(1 for item in rows if (item.get("movement") or {}).get("availability_changed")),
        "graded": sum(1 for item in rows if item.get("result")),
    }
    latest_offer_updated_at = max(
        (
            str((item.get("current_best_offer") or {}).get("source_updated_at"))
            for item in rows
            if (item.get("current_best_offer") or {}).get("source_updated_at")
        ),
        default=None,
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "latest_offer_updated_at": latest_offer_updated_at,
        "summary": summary,
        "items": rows,
    }


def watch_ready_edges(group_ids: list[str] | None = None, all_ready: bool = False) -> dict[str, Any]:
    from .queries import dashboard_grouped

    board = dashboard_grouped(include_secondary=False)
    ready_edges = board.get("ready_edges") or board.get("top_edges") or []
    selected_ids = set(group_ids or [])
    created = 0
    duplicates = 0
    skipped: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []

    for market in ready_edges:
        group_id = str(market.get("group_id"))
        if not all_ready and group_id not in selected_ids:
            continue
        offer = market.get("best_offer") or {}
        prop_snapshot_id = offer.get("prop_snapshot_id")
        if not prop_snapshot_id:
            skipped.append({"group_id": group_id, "reason": "Ready edge is missing a best offer prop snapshot."})
            continue
        try:
            result = create_watchlist_item(
                int(prop_snapshot_id),
                group_id=group_id,
                watched_side=offer.get("recommended_side"),
                watched_bookmaker=offer.get("bookmaker"),
                notes="Watched from Ready Edge queue.",
            )
        except ValueError as exc:
            skipped.append({"group_id": group_id, "reason": str(exc)})
            continue
        if result.get("duplicate"):
            duplicates += 1
        else:
            created += 1
        items.append(result["item"])

    return {
        "created_count": created,
        "duplicate_count": duplicates,
        "skipped_count": len(skipped),
        "items": items,
        "skipped": skipped,
        "warnings": [f"{len(skipped)} ready edges were skipped."] if skipped else [],
        "watchlist": list_watchlist_items(),
    }


def update_watchlist_item(item_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    allowed = {
        "notes": payload.get("notes"),
        "watched_side": normalize_side(payload.get("watched_side")) if "watched_side" in payload else None,
        "watched_bookmaker": payload.get("watched_bookmaker"),
        "watched_line_value": payload.get("watched_line_value"),
        "status": payload.get("status"),
    }
    updates = {key: value for key, value in allowed.items() if key in payload}
    if not updates:
        return get_watchlist_item(item_id)
    set_clause = ", ".join(f"{key} = ?" for key in updates)
    values = list(updates.values())
    with connect() as conn:
        existing = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone())
        if not existing:
            return None
        conn.execute(
            f"UPDATE watchlist_items SET {set_clause}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (*values, item_id),
        )
        row = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone())
    if "notes" in updates and updates.get("notes") != existing.get("notes"):
        _insert_event(item_id, "note_updated", "Watchlist note updated.", old_value=existing.get("notes"), new_value=updates.get("notes"))
    return _item_response(row or {})


def archive_watchlist_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        existing = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone())
        if not existing:
            return None
        conn.execute(
            """
            UPDATE watchlist_items
            SET status = 'archived', archived_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (item_id,),
        )
        row = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone())
    _insert_event(item_id, "archived", "Watchlist item archived.", severity="info")
    return _item_response(row or {})


def get_watchlist_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone())
    return _item_response(row) if row else None


def refresh_watchlist_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM watchlist_items WHERE id = ?", (item_id,)).fetchone())
    if not row:
        return None
    return _item_response(row, persist_snapshot=True, create_events=True)


def refresh_watchlist_items() -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(conn.execute("SELECT * FROM watchlist_items WHERE status = 'active' ORDER BY id").fetchall())
    refreshed = [refresh_watchlist_item(int(row["id"])) for row in rows]
    return {"refreshed": len([item for item in refreshed if item]), "watchlist": list_watchlist_items()}


def watchlist_history(item_id: int) -> dict[str, Any] | None:
    item = get_watchlist_item(item_id)
    if not item:
        return None
    with connect() as conn:
        events = rows_to_dicts(
            conn.execute(
                "SELECT * FROM watchlist_events WHERE watchlist_item_id = ? ORDER BY event_time DESC, id DESC",
                (item_id,),
            ).fetchall()
        )
        snapshots = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM watchlist_offer_snapshots
                WHERE watchlist_item_id = ?
                ORDER BY created_at DESC, id DESC
                """,
                (item_id,),
            ).fetchall()
        )
    for event in events:
        event["payload"] = _loads(event.pop("payload_json", None), {})
    return {"item": item, "events": events, "snapshots": snapshots}
