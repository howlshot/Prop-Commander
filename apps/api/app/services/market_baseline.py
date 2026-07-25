from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from statistics import mean, median, pstdev
from typing import Any

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .calibration import cluster_family, market_family
from .projections import no_vig_probabilities


ACTIVE_VERSION = "player_history_v3"
SHADOW_VERSIONS = ("player_history_v3_2", "player_history_v3_4")


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _price_rank(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -100000


def _offer_rows(prop_snapshot_id: int) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str], int]:
    excluded_names = list(get_settings().odds_excluded_bookmakers)
    excluded = {value.lower() for value in excluded_names}
    with connect() as conn:
        target = row_to_dict(
            conn.execute("SELECT * FROM player_prop_snapshots WHERE id=?", (prop_snapshot_id,)).fetchone()
        )
        if not target:
            return None, [], sorted(excluded_names), 0
        if target.get("source") != "the_odds_api" or target.get("sync_run_id") is None:
            return target, [], sorted(excluded_names), 0
        all_rows = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM player_prop_snapshots
                WHERE source='the_odds_api' AND sync_run_id=?
                  AND game_id=? AND player_id=? AND prop_type=?
                ORDER BY id DESC
                """,
                (target["sync_run_id"], target["game_id"], target["player_id"], target["prop_type"]),
            ).fetchall()
        )
    excluded_count = sum(str(row.get("bookmaker") or "").lower() in excluded for row in all_rows)
    rows = [row for row in all_rows if str(row.get("bookmaker") or "").lower() not in excluded]
    return target, rows, sorted(excluded_names), excluded_count


def _one_main_line_per_book(offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    latest_by_book_line: dict[tuple[str, float], dict[str, Any]] = {}
    for offer in offers:
        key = (str(offer.get("bookmaker") or "unknown"), float(offer["line_value"]))
        if key not in latest_by_book_line or int(offer["id"]) > int(latest_by_book_line[key]["id"]):
            latest_by_book_line[key] = offer
    candidates = list(latest_by_book_line.values())
    if not candidates:
        return []
    center = float(median(float(row["line_value"]) for row in candidates))
    by_book: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in candidates:
        by_book[str(row.get("bookmaker") or "unknown")].append(row)
    selected = []
    for rows in by_book.values():
        selected.append(
            min(rows, key=lambda row: (abs(float(row["line_value"]) - center), -int(row["id"])))
        )
    return selected


def _main_line(selected: list[dict[str, Any]]) -> float | None:
    if not selected:
        return None
    counts = Counter(float(row["line_value"]) for row in selected)
    med = float(median(counts.elements()))
    return min(counts, key=lambda line: (-counts[line], abs(line - med), line))


def _hold(row: dict[str, Any]) -> float:
    more, less = no_vig_probabilities(row.get("over_price"), row.get("under_price"))
    if row.get("over_price") is None or row.get("under_price") is None:
        return 99.0
    raw_more = _raw_implied(row.get("over_price"))
    raw_less = _raw_implied(row.get("under_price"))
    if raw_more is None or raw_less is None or more is None or less is None:
        return 99.0
    return abs((raw_more + raw_less) - 1.0)


def _raw_implied(price: Any) -> float | None:
    try:
        value = int(price)
    except (TypeError, ValueError):
        return None
    if value == 0:
        return None
    return abs(value) / (abs(value) + 100) if value < 0 else 100 / (value + 100)


def _best_offer(offers: list[dict[str, Any]], side: str) -> dict[str, Any] | None:
    price_key = "over_price" if side == "MORE" else "under_price"
    available = [row for row in offers if row.get(price_key) is not None]
    if not available:
        return None
    if side == "MORE":
        return min(available, key=lambda row: (float(row["line_value"]), -_price_rank(row.get(price_key)), -int(row["id"])))
    return min(available, key=lambda row: (-float(row["line_value"]), -_price_rank(row.get(price_key)), -int(row["id"])))


def compute_market_consensus(prop_snapshot_id: int, *, store: bool = False) -> dict[str, Any] | None:
    target, offers, excluded, excluded_count = _offer_rows(prop_snapshot_id)
    if not target:
        return None
    selected = _one_main_line_per_book(offers)
    if not selected:
        return {
            "available": False,
            "prop_snapshot_id": prop_snapshot_id,
            "reason": "no_trusted_same_sync_offers",
            "excluded_bookmakers": excluded,
        }
    lines = [float(row["line_value"]) for row in selected]
    main_line = _main_line(selected)
    same_line = [row for row in selected if float(row["line_value"]) == float(main_line)] if main_line is not None else []
    paired = [row for row in same_line if row.get("over_price") is not None and row.get("under_price") is not None]
    probabilities = [no_vig_probabilities(row.get("over_price"), row.get("under_price")) for row in paired]
    probabilities = [(more, less) for more, less in probabilities if more is not None and less is not None]
    consensus_more = mean(more for more, _ in probabilities) if probabilities else None
    consensus_less = mean(less for _, less in probabilities) if probabilities else None
    main_offer = min(same_line or selected, key=lambda row: (_hold(row), -int(row["id"])))
    best_more = _best_offer(selected, "MORE")
    best_less = _best_offer(selected, "LESS")
    payload = {
        "available": True,
        "prop_snapshot_id": prop_snapshot_id,
        "game_id": int(target["game_id"]),
        "player_id": int(target["player_id"]),
        "prop_type": target["prop_type"],
        "source_sync_run_id": target.get("sync_run_id"),
        "as_of_time": target.get("ingested_at") or target.get("source_updated_at"),
        "main_offer": {
            "prop_snapshot_id": int(main_offer["id"]),
            "bookmaker": main_offer.get("bookmaker"),
            "line": float(main_offer["line_value"]),
            "over_price": main_offer.get("over_price"),
            "under_price": main_offer.get("under_price"),
        },
        "median_line": round(float(median(lines)), 4),
        "min_line": min(lines),
        "max_line": max(lines),
        "line_dispersion": round(float(pstdev(lines)), 6) if len(lines) > 1 else 0.0,
        "distinct_line_count": len(set(lines)),
        "bookmaker_count": len(selected),
        "offer_count": len(offers),
        "same_line_book_count": len(same_line),
        "consensus_probability_more": round(consensus_more, 6) if consensus_more is not None else None,
        "consensus_probability_less": round(consensus_less, 6) if consensus_less is not None else None,
        "best_more": {
            "prop_snapshot_id": int(best_more["id"]),
            "bookmaker": best_more.get("bookmaker"),
            "line": float(best_more["line_value"]),
            "price": best_more.get("over_price"),
        } if best_more else None,
        "best_less": {
            "prop_snapshot_id": int(best_less["id"]),
            "bookmaker": best_less.get("bookmaker"),
            "line": float(best_less["line_value"]),
            "price": best_less.get("under_price"),
        } if best_less else None,
        "excluded_bookmakers": excluded,
        "excluded_offer_count": excluded_count,
        "warnings": (["No same-line books supplied complete two-way prices; consensus probability is unavailable."] if not probabilities else [])
        + (["Sportsbooks disagree on the main line; probabilities are computed only at the modal line."] if len(set(lines)) > 1 else []),
    }
    if store:
        evidence = {
            "line_counts": dict(Counter(str(line) for line in lines)),
            "selected_book_offers": [
                {
                    "prop_snapshot_id": int(row["id"]),
                    "bookmaker": row.get("bookmaker"),
                    "line": float(row["line_value"]),
                    "over_price": row.get("over_price"),
                    "under_price": row.get("under_price"),
                }
                for row in selected
            ],
            "excluded_offer_count": excluded_count,
            "warnings": payload["warnings"],
        }
        stored_prop_snapshot_id = int(payload["main_offer"]["prop_snapshot_id"])
        payload["stored_prop_snapshot_id"] = stored_prop_snapshot_id
        with connect() as conn:
            conn.execute(
                """
                DELETE FROM market_consensus_snapshots
                WHERE game_id=? AND player_id=? AND prop_type=? AND source_sync_run_id=?
                  AND prop_snapshot_id<>?
                """,
                (
                    target["game_id"], target["player_id"], target["prop_type"], target.get("sync_run_id"),
                    stored_prop_snapshot_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO market_consensus_snapshots(
                  prop_snapshot_id,game_id,player_id,prop_type,source_sync_run_id,as_of_time,
                  main_prop_snapshot_id,main_bookmaker,main_line,main_over_price,main_under_price,
                  median_line,min_line,max_line,line_dispersion,distinct_line_count,bookmaker_count,
                  offer_count,same_line_book_count,consensus_probability_more,consensus_probability_less,
                  best_more_prop_snapshot_id,best_more_bookmaker,best_more_line,best_more_price,
                  best_less_prop_snapshot_id,best_less_bookmaker,best_less_line,best_less_price,
                  excluded_bookmakers_json,evidence_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(prop_snapshot_id) DO UPDATE SET
                  source_sync_run_id=excluded.source_sync_run_id,as_of_time=excluded.as_of_time,
                  main_prop_snapshot_id=excluded.main_prop_snapshot_id,main_bookmaker=excluded.main_bookmaker,
                  main_line=excluded.main_line,main_over_price=excluded.main_over_price,
                  main_under_price=excluded.main_under_price,median_line=excluded.median_line,
                  min_line=excluded.min_line,max_line=excluded.max_line,line_dispersion=excluded.line_dispersion,
                  distinct_line_count=excluded.distinct_line_count,bookmaker_count=excluded.bookmaker_count,
                  offer_count=excluded.offer_count,same_line_book_count=excluded.same_line_book_count,
                  consensus_probability_more=excluded.consensus_probability_more,
                  consensus_probability_less=excluded.consensus_probability_less,
                  best_more_prop_snapshot_id=excluded.best_more_prop_snapshot_id,
                  best_more_bookmaker=excluded.best_more_bookmaker,best_more_line=excluded.best_more_line,
                  best_more_price=excluded.best_more_price,best_less_prop_snapshot_id=excluded.best_less_prop_snapshot_id,
                  best_less_bookmaker=excluded.best_less_bookmaker,best_less_line=excluded.best_less_line,
                  best_less_price=excluded.best_less_price,excluded_bookmakers_json=excluded.excluded_bookmakers_json,
                  evidence_json=excluded.evidence_json,updated_at=CURRENT_TIMESTAMP
                """,
                (
                    stored_prop_snapshot_id, target["game_id"], target["player_id"], target["prop_type"], target.get("sync_run_id"),
                    payload["as_of_time"], payload["main_offer"]["prop_snapshot_id"], payload["main_offer"]["bookmaker"],
                    payload["main_offer"]["line"], payload["main_offer"]["over_price"], payload["main_offer"]["under_price"],
                    payload["median_line"], payload["min_line"], payload["max_line"], payload["line_dispersion"],
                    payload["distinct_line_count"], payload["bookmaker_count"], payload["offer_count"],
                    payload["same_line_book_count"], payload["consensus_probability_more"],
                    payload["consensus_probability_less"], (payload["best_more"] or {}).get("prop_snapshot_id"),
                    (payload["best_more"] or {}).get("bookmaker"), (payload["best_more"] or {}).get("line"),
                    (payload["best_more"] or {}).get("price"), (payload["best_less"] or {}).get("prop_snapshot_id"),
                    (payload["best_less"] or {}).get("bookmaker"), (payload["best_less"] or {}).get("line"),
                    (payload["best_less"] or {}).get("price"), json_dumps(excluded), json_dumps(evidence),
                ),
            )
    return payload


def market_consensus_for_prop(prop_snapshot_id: int, *, compute_if_missing: bool = True) -> dict[str, Any] | None:
    with connect() as conn:
        target = row_to_dict(
            conn.execute("SELECT * FROM player_prop_snapshots WHERE id=?", (prop_snapshot_id,)).fetchone()
        )
        if not target:
            return None
        row = row_to_dict(
            conn.execute(
                """
                SELECT * FROM market_consensus_snapshots
                WHERE prop_snapshot_id=? OR (
                  game_id=? AND player_id=? AND prop_type=? AND source_sync_run_id=?
                )
                ORDER BY CASE WHEN prop_snapshot_id=? THEN 0 ELSE 1 END,id DESC
                LIMIT 1
                """,
                (
                    prop_snapshot_id, target["game_id"], target["player_id"], target["prop_type"],
                    target.get("sync_run_id"), prop_snapshot_id,
                ),
            ).fetchone()
        )
    if not row:
        return compute_market_consensus(prop_snapshot_id, store=False) if compute_if_missing else None
    evidence = _loads(row.pop("evidence_json", None), {})
    excluded = _loads(row.pop("excluded_bookmakers_json", None), [])
    return {
        "available": True,
        **row,
        "requested_prop_snapshot_id": prop_snapshot_id,
        "main_offer": {
            "prop_snapshot_id": row.get("main_prop_snapshot_id"),
            "bookmaker": row.get("main_bookmaker"),
            "line": row.get("main_line"),
            "over_price": row.get("main_over_price"),
            "under_price": row.get("main_under_price"),
        },
        "best_more": {
            "prop_snapshot_id": row.get("best_more_prop_snapshot_id"),
            "bookmaker": row.get("best_more_bookmaker"),
            "line": row.get("best_more_line"),
            "price": row.get("best_more_price"),
        } if row.get("best_more_prop_snapshot_id") else None,
        "best_less": {
            "prop_snapshot_id": row.get("best_less_prop_snapshot_id"),
            "bookmaker": row.get("best_less_bookmaker"),
            "line": row.get("best_less_line"),
            "price": row.get("best_less_price"),
        } if row.get("best_less_prop_snapshot_id") else None,
        "excluded_bookmakers": excluded,
        "warnings": evidence.get("warnings") or [],
        "evidence": evidence,
    }


def compute_market_consensus_for_sync(sync_run_id: int, game_id: int | None = None) -> dict[str, Any]:
    params: list[Any] = [sync_run_id]
    game_filter = ""
    if game_id is not None:
        game_filter = " AND pps.game_id=?"
        params.append(game_id)
    with connect() as conn:
        ids = [
            int(row["representative_id"])
            for row in conn.execute(
                f"""
                SELECT MAX(pps.id) AS representative_id FROM player_prop_snapshots pps
                WHERE pps.source='the_odds_api' AND pps.sync_run_id=?{game_filter}
                GROUP BY pps.game_id,pps.player_id,pps.prop_type,pps.sync_run_id
                ORDER BY representative_id
                """,
                params,
            ).fetchall()
        ]
    stored = 0
    for prop_snapshot_id in ids:
        if (compute_market_consensus(prop_snapshot_id, store=True) or {}).get("available"):
            stored += 1
    return {"sync_run_id": sync_run_id, "game_id": game_id, "candidates": len(ids), "stored": stored}


def rebuild_market_baselines(*, dry_run: bool = True) -> dict[str, Any]:
    with connect() as conn:
        ids = [
            int(row["representative_id"])
            for row in conn.execute(
                """
                SELECT MAX(pps.id) AS representative_id
                FROM player_prop_snapshots pps
                WHERE pps.source='the_odds_api' AND pps.sync_run_id IS NOT NULL
                  AND EXISTS(SELECT 1 FROM prop_projections pp WHERE pp.prop_snapshot_id=pps.id)
                GROUP BY pps.game_id,pps.player_id,pps.prop_type,pps.sync_run_id
                ORDER BY representative_id
                """
            ).fetchall()
        ]
    if dry_run:
        return {"dry_run": True, "candidate_rows": len(ids), "written": 0, "provider_calls": 0}
    written = 0
    unavailable = 0
    for prop_snapshot_id in ids:
        result = compute_market_consensus(prop_snapshot_id, store=True) or {}
        if result.get("available"):
            written += 1
        else:
            unavailable += 1
    return {
        "dry_run": False,
        "candidate_rows": len(ids),
        "written": written,
        "unavailable": unavailable,
        "provider_calls": 0,
    }


def market_baseline_status() -> dict[str, Any]:
    with connect() as conn:
        summary = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS snapshot_count,COUNT(DISTINCT source_sync_run_id) AS sync_run_count,
                  COUNT(DISTINCT game_id) AS game_count,COUNT(DISTINCT prop_type) AS market_count,
                  AVG(bookmaker_count) AS average_bookmakers,AVG(line_dispersion) AS average_line_dispersion,
                  SUM(CASE WHEN consensus_probability_more IS NOT NULL THEN 1 ELSE 0 END) AS probability_count,
                  MAX(as_of_time) AS latest_as_of
                FROM market_consensus_snapshots
                """
            ).fetchone()
        ) or {}
        prospective = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(*) AS eligible_count,
                  SUM(CASE WHEN mcs.id IS NOT NULL THEN 1 ELSE 0 END) AS covered_count,
                  COUNT(DISTINCT mes.game_date) AS game_date_count
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                LEFT JOIN market_consensus_snapshots mcs
                  ON mcs.game_id=mes.game_id AND mcs.player_id=mes.player_id
                 AND mcs.prop_type=mes.prop_type
                 AND mcs.source_sync_run_id=COALESCE(mes.source_sync_run_id,pps.sync_run_id)
                WHERE mes.sample_mode='prospective' AND mes.t60_qualified=1
                  AND mes.pregame_eligible=1 AND mes.prediction_decision_id IS NOT NULL
                  AND mes.learning_eligible=1
                  AND mes.model_version=?
                """,
                (ACTIVE_VERSION,),
            ).fetchone()
        ) or {}
        by_market = rows_to_dicts(
            conn.execute(
                """
                SELECT prop_type,COUNT(*) AS count,AVG(bookmaker_count) AS average_bookmakers,
                  AVG(line_dispersion) AS average_line_dispersion,
                  SUM(CASE WHEN consensus_probability_more IS NOT NULL THEN 1 ELSE 0 END) AS probability_count
                FROM market_consensus_snapshots GROUP BY prop_type ORDER BY count DESC
                """
            ).fetchall()
        )
        examples = rows_to_dicts(
            conn.execute(
                """
                SELECT mcs.prop_snapshot_id,p.name AS player_name,mcs.prop_type,mcs.median_line,
                  mcs.line_dispersion,mcs.bookmaker_count,mcs.same_line_book_count,mcs.as_of_time
                FROM market_consensus_snapshots mcs
                JOIN players p ON p.id=mcs.player_id
                ORDER BY mcs.line_dispersion DESC,mcs.id DESC LIMIT 20
                """
            ).fetchall()
        )
    eligible = int(prospective.get("eligible_count") or 0)
    covered = int(prospective.get("covered_count") or 0)
    return {
        "summary": {
            **summary,
            "prospective_eligible_count": eligible,
            "prospective_covered_count": covered,
            "prospective_coverage_rate": round(covered / eligible, 6) if eligible else 0.0,
            "prospective_game_date_count": int(prospective.get("game_date_count") or 0),
        },
        "by_market": by_market,
        "examples": examples,
        "excluded_bookmakers": list(get_settings().odds_excluded_bookmakers),
        "warnings": [
            "The market consensus is an evaluation benchmark, not a projection input.",
            "No-vig probabilities are averaged only across books posting the same main line.",
        ],
    }


def _american_profit(price: Any) -> float | None:
    try:
        value = int(price)
    except (TypeError, ValueError):
        return None
    if value == 0:
        return None
    return value / 100 if value > 0 else 100 / abs(value)


def _hit(actual: float, line: float, side: str) -> int | None:
    if actual == line:
        return None
    return int(actual < line) if side == "LESS" else int(actual > line)


def _model_metric(rows: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    samples = []
    for row in rows:
        projected = row.get(f"{prefix}_mean")
        if projected is None:
            continue
        side = str(row.get(f"{prefix}_side") or "MORE").upper()
        probability = row.get(f"{prefix}_less" if side == "LESS" else f"{prefix}_more")
        if probability is None:
            probability = 0.5
        probability = min(1 - 1e-6, max(1e-6, float(probability)))
        hit = _hit(float(row["actual_value"]), float(row["line_value"]), side)
        price = row.get("under_price") if side == "LESS" else row.get("over_price")
        payout = _american_profit(price)
        samples.append(
            {
                "error": float(projected) - float(row["actual_value"]),
                "hit": hit,
                "brier": None if hit is None else (probability - hit) ** 2,
                "log_loss": None if hit is None else -(hit * math.log(probability) + (1 - hit) * math.log(1 - probability)),
                "roi": None if hit is None or payout is None else payout if hit else -1.0,
            }
        )
    decided = [row for row in samples if row["hit"] is not None]
    return {
        "count": len(samples),
        "mae": round(mean(abs(row["error"]) for row in samples), 6) if samples else None,
        "bias": round(mean(row["error"] for row in samples), 6) if samples else None,
        "hit_rate": round(mean(row["hit"] for row in decided), 6) if decided else None,
        "brier": round(mean(row["brier"] for row in decided), 6) if decided else None,
        "log_loss": round(mean(row["log_loss"] for row in decided), 6) if decided else None,
        "listed_price_roi": round(mean(row["roi"] for row in decided if row["roi"] is not None), 6)
        if any(row["roi"] is not None for row in decided) else None,
    }


def _consensus_metric(rows: list[dict[str, Any]]) -> dict[str, Any]:
    samples = []
    for row in rows:
        line = row.get("median_line")
        probability_more = row.get("consensus_probability_more")
        if line is None:
            continue
        actual = float(row["actual_value"])
        error = float(line) - actual
        hit = None if actual == float(line) else int(actual > float(line))
        probability = min(1 - 1e-6, max(1e-6, float(probability_more))) if probability_more is not None else None
        samples.append(
            {
                "error": error,
                "hit": hit,
                "brier": None if hit is None or probability is None else (probability - hit) ** 2,
                "log_loss": None if hit is None or probability is None else -(hit * math.log(probability) + (1 - hit) * math.log(1 - probability)),
            }
        )
    decided = [row for row in samples if row["hit"] is not None]
    probability_rows = [row for row in decided if row["brier"] is not None]
    return {
        "count": len(samples),
        "probability_count": len(probability_rows),
        "mae": round(mean(abs(row["error"]) for row in samples), 6) if samples else None,
        "bias": round(mean(row["error"] for row in samples), 6) if samples else None,
        "brier": round(mean(row["brier"] for row in probability_rows), 6) if probability_rows else None,
        "log_loss": round(mean(row["log_loss"] for row in probability_rows), 6) if probability_rows else None,
    }


def _prospective_rows() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_v32 AS (
                  SELECT MAX(id) AS id,prop_snapshot_id FROM shadow_projection_snapshots
                  WHERE model_version='player_history_v3_2' GROUP BY prop_snapshot_id
                ),latest_v34 AS (
                  SELECT MAX(id) AS id,prop_snapshot_id FROM shadow_projection_snapshots
                  WHERE model_version='player_history_v3_4' GROUP BY prop_snapshot_id
                )
                SELECT mes.*,pps.line_value,pps.over_price,pps.under_price,pps.bookmaker,
                  p.name AS player_name,g.commence_time,g.home_team,g.away_team,
                  pp.projected_mean AS active_mean,pd.probability_more AS active_more,
                  pd.probability_less AS active_less,pd.side AS active_side,pd.label AS active_label,
                  pd.model_market_edge AS active_model_market_edge,pd.confidence AS active_confidence,
                  o.actual_value,o.result,mcs.median_line,mcs.consensus_probability_more,
                  mcs.consensus_probability_less,mcs.bookmaker_count AS consensus_bookmaker_count,
                  mcs.line_dispersion,sv32.projected_mean AS v32_mean,sv32.probability_more AS v32_more,
                  sv32.probability_less AS v32_less,sv32.side AS v32_side,
                  sv34.projected_mean AS v34_mean,sv34.probability_more AS v34_more,
                  sv34.probability_less AS v34_less,sv34.side AS v34_side,
                  eg.home_score,eg.away_score
                FROM model_evaluation_samples mes
                JOIN player_prop_snapshots pps ON pps.id=mes.prop_snapshot_id
                JOIN prop_projections pp ON pp.id=mes.projection_id
                JOIN recommendations r ON r.id=mes.recommendation_id
                JOIN prediction_decisions pd ON pd.id=mes.prediction_decision_id
                JOIN outcomes o ON o.prop_snapshot_id=mes.prop_snapshot_id AND o.result IN ('hit','miss')
                JOIN players p ON p.id=mes.player_id
                JOIN games g ON g.id=mes.game_id
                LEFT JOIN market_consensus_snapshots mcs
                  ON mcs.game_id=mes.game_id AND mcs.player_id=mes.player_id
                 AND mcs.prop_type=mes.prop_type
                 AND mcs.source_sync_run_id=COALESCE(mes.source_sync_run_id,pps.sync_run_id)
                LEFT JOIN latest_v32 l32 ON l32.prop_snapshot_id=mes.prop_snapshot_id
                LEFT JOIN shadow_projection_snapshots sv32 ON sv32.id=l32.id
                LEFT JOIN latest_v34 l34 ON l34.prop_snapshot_id=mes.prop_snapshot_id
                LEFT JOIN shadow_projection_snapshots sv34 ON sv34.id=l34.id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id=mes.game_id AND gsl.deleted_at IS NULL
                LEFT JOIN games eg ON eg.id=gsl.espn_game_id
                WHERE mes.sample_mode='prospective' AND mes.t60_qualified=1
                  AND mes.pregame_eligible=1 AND mes.prediction_decision_id IS NOT NULL
                  AND mes.learning_eligible=1
                  AND mes.model_version=?
                ORDER BY mes.game_date,mes.game_id,mes.player_id,mes.prop_type
                """,
                (ACTIVE_VERSION,),
            ).fetchall()
        )
    for row in rows:
        row["market_family"] = market_family(row.get("prop_type"))
        row["cluster_family"] = cluster_family(row.get("prop_type"))
    return rows


def _cluster_primary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    frozen = [row for row in rows if bool(row.get("cluster_primary"))]
    if frozen or not rows:
        return frozen
    selected: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in rows:
        key = (int(row["game_id"]), int(row["player_id"]), str(row["cluster_family"]))
        side = str(row.get("active_side") or "MORE").upper()
        probability = float(row.get("active_less" if side == "LESS" else "active_more") or 0.5)
        current = selected.get(key)
        if current is None:
            selected[key] = row
            continue
        current_side = str(current.get("active_side") or "MORE").upper()
        current_probability = float(current.get("active_less" if current_side == "LESS" else "active_more") or 0.5)
        if probability > current_probability:
            selected[key] = row
    return list(selected.values())


def _bucket_rows(
    rows: list[dict[str, Any]],
    *,
    value_getter: Any,
    buckets: list[tuple[str, float | None, float | None]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for label, lower, upper in buckets:
        selected = []
        for row in rows:
            value = value_getter(row)
            if value is None:
                continue
            numeric = float(value)
            if lower is not None and numeric < lower:
                continue
            if upper is not None and numeric >= upper:
                continue
            selected.append(row)
        result.append(
            {
                "bucket": label,
                "count": len(selected),
                "active_v3": _model_metric(selected, "active"),
                "shadow_v3_2": _model_metric(selected, "v32"),
            }
        )
    return result


def _selected_probability(row: dict[str, Any]) -> float | None:
    side = str(row.get("active_side") or "MORE").upper()
    value = row.get("active_less" if side == "LESS" else "active_more")
    return float(value) if value is not None else None


def _monotonicity(rows: list[dict[str, Any]]) -> dict[str, Any]:
    populated = [
        row for row in rows
        if int(row.get("count") or 0) >= 10
        and (row.get("active_v3") or {}).get("hit_rate") is not None
    ]
    hit_rates = [float(row["active_v3"]["hit_rate"]) for row in populated]
    briers = [
        float(row["active_v3"]["brier"])
        for row in populated
        if row["active_v3"].get("brier") is not None
    ]
    return {
        "eligible_bucket_count": len(populated),
        "hit_rate_monotonic": len(hit_rates) >= 2 and all(
            current <= following for current, following in zip(hit_rates, hit_rates[1:])
        ),
        "brier_non_worsening": len(briers) >= 2 and all(
            current >= following for current, following in zip(briers, briers[1:])
        ),
        "minimum_bucket_count": 10,
        "warning": None if len(populated) >= 3 else "At least three buckets with 10 samples are needed for a useful monotonicity check.",
    }


def prospective_reliability() -> dict[str, Any]:
    all_rows = _prospective_rows()
    rows = _cluster_primary(all_rows)
    dates = {str(row.get("game_date")) for row in rows if row.get("game_date")}
    by_market = []
    for family in sorted({str(row["market_family"]) for row in rows}):
        segment = [row for row in rows if row["market_family"] == family]
        by_market.append(
            {
                "market_family": family,
                "active_v3": _model_metric(segment, "active"),
                "shadow_v3_2": _model_metric(segment, "v32"),
                "shadow_v3_4": _model_metric(segment, "v34"),
                "market_consensus": _consensus_metric(segment),
            }
        )
    context_segments = []
    for status in sorted({str(row.get("context_review_status") or "missing") for row in rows}):
        segment = [row for row in rows if str(row.get("context_review_status") or "missing") == status]
        context_segments.append({"status": status, "count": len(segment), "active_v3": _model_metric(segment, "active")})
    residuals = [
        float(row["active_mean"]) - float(row["median_line"])
        for row in rows
        if row.get("active_mean") is not None and row.get("median_line") is not None
    ]
    covered = sum(row.get("median_line") is not None for row in rows)
    legacy_provenance = sum(row.get("source_sync_run_id") is None for row in rows)
    probability_buckets = _bucket_rows(
        rows,
        value_getter=_selected_probability,
        buckets=[
            ("under_55", None, 0.55),
            ("55_to_60", 0.55, 0.60),
            ("60_to_65", 0.60, 0.65),
            ("65_plus", 0.65, None),
        ],
    )
    edge_buckets = _bucket_rows(
        rows,
        value_getter=lambda row: (
            abs(float(row["active_model_market_edge"]))
            if row.get("active_model_market_edge") is not None else None
        ),
        buckets=[
            ("under_2_points", None, 0.02),
            ("2_to_5_points", 0.02, 0.05),
            ("5_to_8_points", 0.05, 0.08),
            ("8_plus_points", 0.08, None),
        ],
    )
    active_metric = _model_metric(rows, "active")
    v32_metric = _model_metric(rows, "v32")
    active_mae = active_metric.get("mae")
    v32_mae = v32_metric.get("mae")
    active_brier = active_metric.get("brier")
    v32_brier = v32_metric.get("brier")
    active_log_loss = active_metric.get("log_loss")
    v32_log_loss = v32_metric.get("log_loss")
    mae_improvement = (
        (float(active_mae) - float(v32_mae)) / float(active_mae)
        if active_mae not in {None, 0} and v32_mae is not None else None
    )
    brier_improvement = (
        float(active_brier) - float(v32_brier)
        if active_brier is not None and v32_brier is not None else None
    )
    major_regressions = []
    for segment in by_market:
        active_family_mae = (segment.get("active_v3") or {}).get("mae")
        shadow_family_mae = (segment.get("shadow_v3_2") or {}).get("mae")
        if active_family_mae in {None, 0} or shadow_family_mae is None:
            continue
        regression = (float(shadow_family_mae) - float(active_family_mae)) / float(active_family_mae)
        if regression > 0.05:
            major_regressions.append(
                {
                    "market_family": segment["market_family"],
                    "mae_regression": round(regression, 6),
                }
            )
    early_review_ready = len(rows) >= 50 and len(dates) >= 5
    activation_gates = {
        "prospective_samples_200": len(rows) >= 200,
        "prospective_game_dates_20": len(dates) >= 20,
        "v3_2_mae_improvement_3pct": mae_improvement is not None and mae_improvement >= 0.03,
        "v3_2_brier_improvement_0_005": brier_improvement is not None and brier_improvement >= 0.005,
        "v3_2_log_loss_non_regression": (
            active_log_loss is not None
            and v32_log_loss is not None
            and float(v32_log_loss) <= float(active_log_loss)
        ),
        "major_market_mae_regression_under_5pct": not major_regressions,
    }
    activation_eligible = all(activation_gates.values())
    return {
        "summary": {
            "prospective_t60_count": len(rows),
            "prospective_offer_count": len(all_rows),
            "game_date_count": len(dates),
            "game_count": len({int(row["game_id"]) for row in rows}),
            "market_consensus_covered": covered,
            "market_consensus_coverage_rate": round(covered / len(rows), 6) if rows else 0.0,
            "average_minutes_to_tip": round(mean(float(row["minutes_to_tip"]) for row in rows if row.get("minutes_to_tip") is not None), 3)
            if any(row.get("minutes_to_tip") is not None for row in rows) else None,
            "policy_default_availability_count": sum(bool(row.get("availability_policy_default")) for row in rows),
            "legacy_provenance_count": legacy_provenance,
            "average_model_minus_market_line": round(mean(residuals), 6) if residuals else None,
        },
        "models": {
            "active_v3": active_metric,
            "shadow_v3_2": v32_metric,
            "shadow_v3_4": _model_metric(rows, "v34"),
            "market_consensus": _consensus_metric(rows),
        },
        "by_market_family": by_market,
        "by_context_status": context_segments,
        "by_probability_bucket": probability_buckets,
        "by_edge_bucket": edge_buckets,
        "probability_monotonicity": _monotonicity(probability_buckets),
        "edge_monotonicity": _monotonicity(edge_buckets),
        "early_review": {
            "ready": early_review_ready,
            "status": "ready_for_directional_review" if early_review_ready else "collecting",
            "sample_target": 50,
            "game_date_target": 5,
            "remaining_samples": max(0, 50 - len(rows)),
            "remaining_game_dates": max(0, 5 - len(dates)),
            "activation_allowed": False,
        },
        "activation": {
            "eligible": activation_eligible,
            "gates": activation_gates,
            "mae_improvement": round(mae_improvement, 6) if mae_improvement is not None else None,
            "brier_improvement": round(brier_improvement, 6) if brier_improvement is not None else None,
            "major_market_regressions": major_regressions,
            "automatic_activation_available": False,
        },
        "capture_quality": {
            "clean_context": sum(str(row.get("context_review_status")) == "clean" for row in rows),
            "stale_context": sum(str(row.get("context_review_status")) == "stale" for row in rows),
            "missing_context": sum(str(row.get("context_review_status") or "missing") == "missing" for row in rows),
            "hermes_reviewed": sum(bool(row.get("hermes_reviewed")) for row in rows),
            "average_bookmakers": round(mean(float(row.get("bookmaker_count") or 0) for row in rows), 3) if rows else 0.0,
        },
        "activation_blockers": [
            *( [f"Need {200 - len(rows)} more prospective cluster-primary samples."] if len(rows) < 200 else [] ),
            *( [f"Need {20 - len(dates)} more prospective game dates."] if len(dates) < 20 else [] ),
            *(
                ["v3.2 has not yet improved paired MAE by at least 3%."]
                if mae_improvement is None or mae_improvement < 0.03 else []
            ),
            *(
                ["v3.2 has not yet improved paired Brier score by at least 0.005."]
                if brier_improvement is None or brier_improvement < 0.005 else []
            ),
            *(
                ["One or more major market families regress by more than 5% MAE."]
                if major_regressions else []
            ),
        ],
        "warnings": [
            "Market consensus is a benchmark only and does not affect production picks.",
            "Only immutable, learning-eligible, prospective T-60 rows with frozen cluster-primary selection are included.",
            "The 50-sample / 5-date milestone is directional review only and can never activate a model.",
            "No automatic model activation is available in this release.",
            *(
                [f"{legacy_provenance} prospective rows predate v0.9.7 capture provenance; their original prop sync is used for market coverage."]
                if legacy_provenance else []
            ),
        ],
    }
