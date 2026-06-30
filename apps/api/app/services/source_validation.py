from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .odds_providers import BovadaExperimentalProvider
from .source_coverage import source_coverage


SOURCE = "bovada_experimental"
PROVIDER = "bovada"
CADENCE_SLOTS = {"morning", "midday", "pre_tip", "final_pre_tip", "manual"}


def _loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def _latest_run_id(source: str = SOURCE) -> int | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id
            FROM supplemental_source_runs
            WHERE source = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (source,),
        ).fetchone()
    return int(row["id"]) if row else None


def _metrics_from_coverage(coverage: dict[str, Any], result: dict[str, Any] | None = None) -> dict[str, Any]:
    sources = coverage.get("sources") or []
    bovada = next((source for source in sources if source.get("source") == SOURCE), {})
    overlap = coverage.get("overlap") or {}
    metadata = (result or {}).get("metadata") or {}
    warnings = list((result or {}).get("warnings") or bovada.get("warnings") or [])
    offers_by_market = metadata.get("offers_by_market")
    if not offers_by_market:
        offers_by_market = {
            str(row.get("prop_type")): int(row.get("offers") or 0)
            for row in (bovada.get("offers_by_market") or [])
            if row.get("prop_type")
        }
    return {
        "events_found": int((result or {}).get("events_found") or bovada.get("events") or 0),
        "prop_events_found": int(metadata.get("events_with_player_props") or bovada.get("events_with_player_props") or 0),
        "offers_found": int((result or {}).get("offers_found") or bovada.get("offers") or 0),
        "matched_games": int(metadata.get("matched_games") or bovada.get("matched_events") or 0),
        "matched_players": int(metadata.get("matched_players") or bovada.get("matched_players") or 0),
        "game_overlap": int(overlap.get("game_overlap") or 0),
        "player_overlap": int(overlap.get("player_overlap") or 0),
        "market_overlap": int(overlap.get("market_overlap") or 0),
        "offer_overlap": int(overlap.get("offer_overlap") or 0),
        "parse_failures": int((result or {}).get("parse_failures") or bovada.get("parse_failures") or 0),
        "markets_covered": offers_by_market,
        "warnings": warnings,
    }


def _insert_snapshot(
    *,
    cadence_slot: str,
    supplemental_run_id: int | None,
    metrics: dict[str, Any],
    dry_run: bool,
    notes: str | None,
) -> dict[str, Any]:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO source_coverage_snapshots(
              source, provider, cadence_slot, supplemental_run_id, events_found,
              prop_events_found, offers_found, matched_games, matched_players,
              game_overlap, player_overlap, market_overlap, offer_overlap,
              parse_failures, markets_covered_json, warnings_json, dry_run, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                SOURCE,
                PROVIDER,
                cadence_slot,
                supplemental_run_id,
                metrics["events_found"],
                metrics["prop_events_found"],
                metrics["offers_found"],
                metrics["matched_games"],
                metrics["matched_players"],
                metrics["game_overlap"],
                metrics["player_overlap"],
                metrics["market_overlap"],
                metrics["offer_overlap"],
                metrics["parse_failures"],
                json_dumps(metrics["markets_covered"]),
                json_dumps(metrics["warnings"]),
                1 if dry_run else 0,
                notes,
            ),
        )
        row = conn.execute("SELECT * FROM source_coverage_snapshots WHERE id = ?", (cur.lastrowid,)).fetchone()
    return _snapshot_row(dict(row))


def _snapshot_row(row: dict[str, Any]) -> dict[str, Any]:
    row["markets_covered"] = _loads(row.pop("markets_covered_json", None), {})
    row["warnings"] = _loads(row.pop("warnings_json", None), [])
    row["dry_run"] = bool(row.get("dry_run"))
    return row


async def capture_sources(
    payload: dict[str, Any] | None = None,
    *,
    bovada_provider: BovadaExperimentalProvider | None = None,
) -> dict[str, Any]:
    payload = payload or {}
    cadence_slot = str(payload.get("cadence_slot") or "manual")
    if cadence_slot not in CADENCE_SLOTS:
        cadence_slot = "manual"
    run_bovada = bool(payload.get("run_bovada", True))
    dry_run = bool(payload.get("dry_run", False))
    max_events = payload.get("max_events")
    store_raw = bool(payload.get("store_raw", True))
    notes = payload.get("notes")
    before_run_id = _latest_run_id()
    result_dict: dict[str, Any] | None = None
    warnings: list[str] = []

    if run_bovada:
        provider = bovada_provider or BovadaExperimentalProvider()
        result = await provider.probe(
            sport="wnba",
            dry_run=dry_run,
            max_events=int(max_events) if max_events is not None else None,
            store_raw=store_raw,
        )
        result_dict = result.to_dict()
        warnings.extend(result.warnings)
    else:
        warnings.append("Bovada probe skipped by request.")

    coverage = source_coverage()
    metrics = _metrics_from_coverage(coverage, result_dict)
    if warnings:
        metrics["warnings"] = list(dict.fromkeys([*metrics.get("warnings", []), *warnings]))
    latest_run_id = _latest_run_id()
    supplemental_run_id = latest_run_id if latest_run_id != before_run_id and not dry_run else None
    status = (result_dict or {}).get("status")
    should_write_snapshot = not dry_run and status not in {"disabled", "unsupported_sport"}
    snapshot = None if not should_write_snapshot else _insert_snapshot(
        cadence_slot=cadence_slot,
        supplemental_run_id=supplemental_run_id,
        metrics=metrics,
        dry_run=dry_run,
        notes=str(notes) if notes else None,
    )
    return {
        "ok": not bool(result_dict and result_dict.get("status") == "failed"),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cadence_slot": cadence_slot,
        "dry_run": dry_run,
        "bovada": result_dict,
        "metrics": metrics,
        "snapshot": snapshot,
        "coverage": coverage,
        "warnings": metrics.get("warnings") or [],
    }


def capture_history(source: str = SOURCE, days: int = 7, limit: int = 50) -> dict[str, Any]:
    days = max(1, min(int(days or 7), 90))
    limit = max(1, min(int(limit or 50), 250))
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM source_coverage_snapshots
                WHERE source = ?
                  AND datetime(created_at) >= datetime('now', ?)
                ORDER BY datetime(created_at) DESC, id DESC
                LIMIT ?
                """,
                (source, f"-{days} days", limit),
            ).fetchall()
        )
    snapshots = [_snapshot_row(row) for row in rows]
    return {
        "source": source,
        "days": days,
        "count": len(snapshots),
        "snapshots": snapshots,
    }


def source_validation(days: int = 7) -> dict[str, Any]:
    history = capture_history(days=days, limit=250)
    snapshots = history["snapshots"]
    live = [row for row in snapshots if not row.get("dry_run")]
    total_captures = len(live)
    events = sum(int(row.get("events_found") or 0) for row in live)
    prop_events = sum(int(row.get("prop_events_found") or 0) for row in live)
    offers = sum(int(row.get("offers_found") or 0) for row in live)
    matched_games = sum(int(row.get("matched_games") or 0) for row in live)
    matched_players = sum(int(row.get("matched_players") or 0) for row in live)
    offer_overlap = sum(int(row.get("offer_overlap") or 0) for row in live)
    parse_failures = sum(int(row.get("parse_failures") or 0) for row in live)
    capture_days = len({str(row.get("created_at") or "")[:10] for row in live if row.get("created_at")})
    markets: dict[str, int] = {}
    by_slot: dict[str, dict[str, Any]] = {}
    for row in live:
        slot = str(row.get("cadence_slot") or "manual")
        slot_summary = by_slot.setdefault(slot, {"captures": 0, "events_found": 0, "prop_events_found": 0, "offers_found": 0})
        slot_summary["captures"] += 1
        slot_summary["events_found"] += int(row.get("events_found") or 0)
        slot_summary["prop_events_found"] += int(row.get("prop_events_found") or 0)
        slot_summary["offers_found"] += int(row.get("offers_found") or 0)
        for market, count in (row.get("markets_covered") or {}).items():
            markets[str(market)] = markets.get(str(market), 0) + int(count or 0)

    coverage = source_coverage()
    overlap = coverage.get("overlap") or {}
    prop_event_rate = prop_events / events if events else 0.0
    major_market_coverage_rate = len(markets) / 8 if markets else 0.0
    trusted_overlap_rate = offer_overlap / offers if offers else 0.0
    matched_game_rate = matched_games / prop_events if prop_events else 0.0
    matched_player_rate = matched_players / offers if offers else 0.0
    recommendation = _recommendation(
        capture_days=capture_days,
        total_captures=total_captures,
        prop_event_rate=prop_event_rate,
        major_market_coverage_rate=major_market_coverage_rate,
        trusted_overlap_rate=trusted_overlap_rate,
        offers=offers,
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": SOURCE,
        "latest_coverage": coverage,
        "history": history,
        "summary": {
            "days": days,
            "capture_days": capture_days,
            "captures": total_captures,
            "events_found": events,
            "prop_events_found": prop_events,
            "offers_found": offers,
            "matched_games": matched_games,
            "matched_players": matched_players,
            "offer_overlap": offer_overlap,
            "parse_failures": parse_failures,
            "events_with_player_props_rate": prop_event_rate,
            "major_market_coverage_rate": min(major_market_coverage_rate, 1.0),
            "trusted_overlap_rate": trusted_overlap_rate,
            "matched_game_rate": min(matched_game_rate, 1.0),
            "matched_player_rate": min(matched_player_rate, 1.0),
            "markets_covered": markets,
            "captures_by_slot": by_slot,
            "recommendation": recommendation,
        },
        "examples": {
            "line_disagreements": overlap.get("line_disagreements") or [],
            "unmatched": overlap.get("unmatched_examples") or [],
        },
        "next_actions": _next_actions(recommendation),
    }


def _recommendation(
    *,
    capture_days: int,
    total_captures: int,
    prop_event_rate: float,
    major_market_coverage_rate: float,
    trusted_overlap_rate: float,
    offers: int,
) -> str:
    if total_captures == 0 or offers == 0:
        return "not_enough_coverage"
    if capture_days < 3:
        return "keep_testing"
    if prop_event_rate >= 0.5 and major_market_coverage_rate >= 0.75 and trusted_overlap_rate >= 0.15:
        return "use_for_watchlist_context"
    if prop_event_rate >= 0.75 and major_market_coverage_rate >= 1.0 and trusted_overlap_rate >= 0.5:
        return "promote_candidate_later"
    return "keep_testing"


def _next_actions(recommendation: str) -> list[str]:
    if recommendation == "not_enough_coverage":
        return ["Enable Bovada only when testing, then run dry-run and live captures across several WNBA slates."]
    if recommendation == "use_for_watchlist_context":
        return ["Keep Bovada supplemental and review watchlist overlap before considering automation."]
    if recommendation == "promote_candidate_later":
        return ["Continue collecting source snapshots; promotion still requires a separate explicit trusted-source review."]
    return ["Run 3-5 captures per game day for at least three days before making source decisions."]
