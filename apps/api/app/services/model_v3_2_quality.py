from __future__ import annotations

import json
import math
import random
from collections import defaultdict
from datetime import datetime
from statistics import mean
from typing import Any

from ..db import connect, rows_to_dicts
from .calibration import cluster_family, market_family
from .grading import _find_player_log


SHADOW_VERSION = "player_history_v3_2"
ACTIVE_VERSION = "player_history_v3"


def _evaluation_rows(game_date: str | None = None) -> list[dict[str, Any]]:
    date_clause = "AND COALESCE(eg.game_date,g.game_date,SUBSTR(g.commence_time,1,10))=?" if game_date else ""
    params: list[Any] = [SHADOW_VERSION, ACTIVE_VERSION]
    if game_date:
        params.append(game_date)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                WITH latest_shadow AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM shadow_projection_snapshots
                  WHERE model_version=?
                  GROUP BY prop_snapshot_id
                ),
                latest_active AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM prop_projections
                  WHERE model_version=?
                  GROUP BY prop_snapshot_id
                ),
                joined AS (
                  SELECT
                    pps.id AS prop_snapshot_id, pps.game_id, pps.player_id, pps.prop_type,
                    pps.bookmaker, pps.line_value, pps.over_price, pps.under_price,
                    p.name AS player_name, g.home_team, g.away_team, g.commence_time,
                    COALESCE(eg.game_date,g.game_date,SUBSTR(g.commence_time,1,10)) AS game_date,
                    gsl.espn_game_id, o.actual_value, o.result,
                    ap.id AS active_projection_id, ap.projected_mean AS active_mean,
                    ap.projected_minutes AS active_minutes, ap.probability_more AS active_more,
                    ap.probability_less AS active_less, ar.label AS active_label,
                    ar.side AS active_side, ap.confidence AS active_confidence,
                    sp.projected_mean AS shadow_mean, sp.projected_median AS shadow_median,
                    sp.probability_more AS shadow_more, sp.probability_less AS shadow_less,
                    sp.probability_push AS shadow_push, sp.label AS shadow_label,
                    sp.side AS shadow_side, sp.confidence AS shadow_confidence,
                    sp.evidence_json AS shadow_evidence_json,
                    es.sample_mode, es.t60_qualified, es.eligibility_status,
                    ROW_NUMBER() OVER (
                      PARTITION BY pps.game_id,pps.player_id,pps.prop_type
                      ORDER BY
                        CASE ar.label WHEN 'PLAY' THEN 1 WHEN 'LEAN' THEN 2 WHEN 'PASS' THEN 3 ELSE 4 END,
                        ap.confidence DESC, pps.id DESC
                    ) AS offer_rank
                  FROM latest_active la
                  JOIN prop_projections ap ON ap.id=la.id
                  JOIN player_prop_snapshots pps ON pps.id=ap.prop_snapshot_id
                  LEFT JOIN latest_shadow ls ON ls.prop_snapshot_id=pps.id
                  LEFT JOIN shadow_projection_snapshots sp ON sp.id=ls.id
                  LEFT JOIN recommendations ar ON ar.projection_id=ap.id
                  JOIN outcomes o ON o.prop_snapshot_id=pps.id AND o.result IN ('hit','miss')
                  JOIN players p ON p.id=pps.player_id
                  JOIN games g ON g.id=pps.game_id
                  LEFT JOIN game_source_links gsl ON gsl.odds_game_id=pps.game_id AND gsl.deleted_at IS NULL
                  LEFT JOIN games eg ON eg.id=gsl.espn_game_id
                  LEFT JOIN model_evaluation_samples es
                    ON es.prop_snapshot_id=pps.id AND es.model_version=ap.model_version
                  WHERE datetime(COALESCE(pps.ingested_at,pps.source_updated_at)) <= datetime(g.commence_time)
                    {date_clause}
                )
                SELECT * FROM joined WHERE offer_rank=1
                ORDER BY game_date,game_id,player_id,prop_type
                """,
                params,
            ).fetchall()
        )
    for row in rows:
        row["market_family"] = market_family(row.get("prop_type"))
        row["cluster_family"] = cluster_family(row.get("prop_type"))
        row["prospective_t60"] = bool(row.get("sample_mode") == "prospective" and row.get("t60_qualified"))
        try:
            row["shadow_evidence"] = json.loads(str(row.get("shadow_evidence_json") or "{}"))
        except json.JSONDecodeError:
            row["shadow_evidence"] = {}
    return rows


def _has_projection(row: dict[str, Any], prefix: str) -> bool:
    return row.get(f"{prefix}_mean") is not None


def _paired_rows(game_date: str | None = None) -> list[dict[str, Any]]:
    return [row for row in _evaluation_rows(game_date) if _has_projection(row, "shadow")]


def _selected_probability(row: dict[str, Any], prefix: str) -> tuple[str, float]:
    side = str(row.get(f"{prefix}_side") or "MORE").upper()
    key = f"{prefix}_less" if side in {"LESS", "UNDER"} else f"{prefix}_more"
    value = row.get(key)
    return ("LESS" if side in {"LESS", "UNDER"} else "MORE", float(value if value is not None else 0.5))


def _hit(actual: float, line: float, side: str) -> int | None:
    if actual == line:
        return None
    return int(actual < line) if side == "LESS" else int(actual > line)


def _american_profit(price: Any) -> float | None:
    try:
        value = int(price)
    except (TypeError, ValueError):
        return None
    if value == 0:
        return None
    return value / 100 if value > 0 else 100 / abs(value)


def _row_metrics(row: dict[str, Any], prefix: str) -> dict[str, Any]:
    actual = float(row["actual_value"])
    line = float(row["line_value"])
    side, probability = _selected_probability(row, prefix)
    hit = _hit(actual, line, side)
    probability = min(1 - 1e-6, max(1e-6, probability))
    price = row.get("under_price") if side == "LESS" else row.get("over_price")
    payout = _american_profit(price)
    roi = None if hit is None or payout is None else payout if hit else -1.0
    return {
        "side": side,
        "probability": probability,
        "hit": hit,
        "error": float(row[f"{prefix}_mean"]) - actual,
        "brier": None if hit is None else (probability - hit) ** 2,
        "log_loss": None if hit is None else -(hit * math.log(probability) + (1 - hit) * math.log(1 - probability)),
        "roi": roi,
    }


def _metric(rows: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    available = [row for row in rows if _has_projection(row, prefix)]
    metrics = [_row_metrics(row, prefix) for row in available]
    decided = [item for item in metrics if item["hit"] is not None]
    return {
        "count": len(available),
        "game_date_count": len({str(row.get("game_date")) for row in available if row.get("game_date")}),
        "mae": round(mean(abs(item["error"]) for item in metrics), 6) if metrics else None,
        "bias": round(mean(item["error"] for item in metrics), 6) if metrics else None,
        "hit_rate": round(mean(item["hit"] for item in decided), 6) if decided else None,
        "brier": round(mean(item["brier"] for item in decided), 6) if decided else None,
        "log_loss": round(mean(item["log_loss"] for item in decided), 6) if decided else None,
        "listed_price_roi": round(mean(item["roi"] for item in decided if item["roi"] is not None), 6)
        if any(item["roi"] is not None for item in decided) else None,
    }


def _cluster_primary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in rows:
        key = (int(row["game_id"]), int(row["player_id"]), str(row["cluster_family"]))
        current = selected.get(key)
        probability = _selected_probability(row, "active")[1]
        current_probability = _selected_probability(current, "active")[1] if current else -1.0
        if current is None or probability > current_probability:
            selected[key] = row
    return list(selected.values())


def _minutes_mae(rows: list[dict[str, Any]], prefix: str) -> float | None:
    errors: list[float] = []
    for row in rows:
        if not row.get("espn_game_id"):
            continue
        log = _find_player_log(int(row["player_id"]), int(row["espn_game_id"]))
        if not log or log.get("minutes") is None:
            continue
        projected = row.get("active_minutes")
        if prefix == "shadow":
            evidence = row.get("shadow_evidence") or {}
            projected = ((evidence.get("minutes_scenarios") or {}).get("expected_minutes")
                         or (evidence.get("minutes_projection") or {}).get("projected"))
        if projected is not None:
            errors.append(abs(float(projected) - float(log["minutes"])))
    return round(mean(errors), 6) if errors else None


def _bootstrap_interval(rows: list[dict[str, Any]], prefix: str, field: str, samples: int = 500) -> dict[str, Any] | None:
    dates = sorted({str(row.get("game_date")) for row in rows if row.get("game_date")})
    if len(dates) < 2:
        return None
    by_date = {date: [row for row in rows if str(row.get("game_date")) == date] for date in dates}
    rng = random.Random(9320)
    values: list[float] = []
    for _ in range(samples):
        sampled = [row for _date in (rng.choice(dates) for _ in dates) for row in by_date[_date]]
        value = _metric(sampled, prefix).get(field)
        if value is not None:
            values.append(float(value))
    if not values:
        return None
    values.sort()
    return {"low": round(values[int(len(values) * 0.025)], 6), "high": round(values[int(len(values) * 0.975)], 6)}


def v3_2_validation() -> dict[str, Any]:
    rows = _paired_rows()
    grouped = _cluster_primary(rows)
    prospective = [row for row in grouped if row["prospective_t60"]]
    active = _metric(prospective, "active")
    shadow = _metric(prospective, "shadow")
    active_all = _metric(grouped, "active")
    shadow_all = _metric(grouped, "shadow")
    active_minutes = _minutes_mae(prospective, "active")
    shadow_minutes = _minutes_mae(prospective, "shadow")
    family_rows = []
    family_gate = True
    for family in sorted({str(row["market_family"]) for row in prospective}):
        selected = [row for row in prospective if row["market_family"] == family]
        family_active = _metric(selected, "active")
        family_shadow = _metric(selected, "shadow")
        regression = None
        if family_active.get("mae"):
            regression = (float(family_shadow["mae"]) - float(family_active["mae"])) / float(family_active["mae"])
            family_gate = family_gate and regression <= 0.05
        family_rows.append({
            "market_family": family,
            "active_v3": family_active,
            "shadow_v3_2": family_shadow,
            "mae_regression": round(regression, 6) if regression is not None else None,
        })
    mae_improvement = None
    if active.get("mae"):
        mae_improvement = (float(active["mae"]) - float(shadow["mae"])) / float(active["mae"])
    brier_improvement = None
    if active.get("brier") is not None and shadow.get("brier") is not None:
        brier_improvement = float(active["brier"]) - float(shadow["brier"])
    gates = {
        "prospective_samples_200": len(prospective) >= 200,
        "t60_game_dates_20": len({row.get("game_date") for row in prospective}) >= 20,
        "aggregate_mae_improves_3pct": bool(mae_improvement is not None and mae_improvement >= 0.03),
        "brier_improves_0_005": bool(brier_improvement is not None and brier_improvement >= 0.005),
        "log_loss_non_regression": bool(active.get("log_loss") is not None and shadow.get("log_loss") is not None and shadow["log_loss"] <= active["log_loss"]),
        "minutes_mae_non_regression": bool(active_minutes is not None and shadow_minutes is not None and shadow_minutes <= active_minutes),
        "major_market_family_regression_within_5pct": family_gate and bool(family_rows),
        "no_pick_volume_threshold_change": True,
    }
    return {
        "model_version": SHADOW_VERSION,
        "status": "shadow_only",
        "paired_offer_count": len(rows),
        "cluster_primary_count": len(grouped),
        "prospective_t60_count": len(prospective),
        "prospective_t60_game_date_count": len({row.get("game_date") for row in prospective}),
        "prospective": {
            "active_v3": {**active, "minutes_mae": active_minutes},
            "shadow_v3_2": {**shadow, "minutes_mae": shadow_minutes},
            "mae_improvement": round(mae_improvement, 6) if mae_improvement is not None else None,
            "brier_improvement": round(brier_improvement, 6) if brier_improvement is not None else None,
            "mae_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "mae"),
            "brier_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "brier"),
        },
        "retrospective_observational": {"active_v3": active_all, "shadow_v3_2": shadow_all},
        "by_market_family": family_rows,
        "activation_gates": gates,
        "activation_eligible": all(gates.values()),
        "warnings": [
            "v3.2 is shadow-only and cannot affect production recommendations.",
            "Retrospective rows are diagnostic only; activation gates use prospective T-60 cluster-primary samples.",
        ],
    }


def _bucket(value: float, bounds: list[tuple[str, float]]) -> str:
    for label, upper in bounds:
        if value < upper:
            return label
    return bounds[-1][0]


def slate_review(game_date: str) -> dict[str, Any]:
    try:
        datetime.strptime(game_date, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("game_date must use YYYY-MM-DD") from exc
    offer_rows = _evaluation_rows(game_date)
    rows = _cluster_primary(offer_rows)
    paired_offer_rows = [row for row in offer_rows if _has_projection(row, "shadow")]
    paired_rows = [row for row in rows if _has_projection(row, "shadow")]
    enriched = []
    for row in rows:
        active = _row_metrics(row, "active")
        shadow = _row_metrics(row, "shadow") if _has_projection(row, "shadow") else None
        miss_kind = None
        if active["hit"] == 0:
            miss_kind = "rate_driven"
            if row.get("espn_game_id"):
                log = _find_player_log(int(row["player_id"]), int(row["espn_game_id"]))
                if log and row.get("active_minutes") is not None and log.get("minutes") is not None:
                    if abs(float(row["active_minutes"]) - float(log["minutes"])) >= 5:
                        miss_kind = "minutes_driven"
        market_more = None
        over_price, under_price = row.get("over_price"), row.get("under_price")
        if over_price and under_price:
            def implied(price: int) -> float:
                return abs(price) / (abs(price) + 100) if price < 0 else 100 / (price + 100)
            raw_more, raw_less = implied(int(over_price)), implied(int(under_price))
            market_more = raw_more / (raw_more + raw_less)
        model_probability = active["probability"]
        market_probability = (1 - market_more) if active["side"] == "LESS" and market_more is not None else market_more
        edge = model_probability - market_probability if market_probability is not None else None
        enriched.append({
            "prop_snapshot_id": row["prop_snapshot_id"],
            "player_name": row["player_name"],
            "matchup": f"{row['away_team']} @ {row['home_team']}",
            "prop_type": row["prop_type"],
            "market_family": row["market_family"],
            "bookmaker": row["bookmaker"],
            "line": row["line_value"],
            "actual": row["actual_value"],
            "active_v3": active,
            "shadow_v3_2": shadow,
            "model_market_edge": round(edge, 6) if edge is not None else None,
            "miss_attribution": miss_kind,
        })
    probability_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    edge_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item, row in zip(enriched, rows):
        probability_buckets[_bucket(item["active_v3"]["probability"], [("under_55", .55), ("55_60", .60), ("60_65", .65), ("65_plus", 2)])].append(row)
        if item["model_market_edge"] is not None:
            edge_buckets[_bucket(item["model_market_edge"], [("under_2", .02), ("2_5", .05), ("5_8", .08), ("8_plus", 2)])].append(row)
    return {
        "game_date": game_date,
        "selected_offer_count": len(offer_rows),
        "cluster_primary_count": len(rows),
        "correlated_offers_excluded": max(0, len(offer_rows) - len(rows)),
        "selected_offers": {"active_v3": _metric(offer_rows, "active"), "shadow_v3_2": _metric(paired_offer_rows, "shadow")},
        "active_v3": _metric(rows, "active"),
        "shadow_v3_2": _metric(paired_rows, "shadow"),
        "shadow_coverage": {
            "eligible_count": len(rows),
            "available_count": len(paired_rows),
            "missing_count": len(rows) - len(paired_rows),
            "rate": round(len(paired_rows) / len(rows), 6) if rows else 0.0,
        },
        "by_market_family": [
            {"market_family": family, "active_v3": _metric([row for row in rows if row["market_family"] == family], "active"),
             "shadow_v3_2": _metric([row for row in paired_rows if row["market_family"] == family], "shadow")}
            for family in sorted({str(row["market_family"]) for row in rows})
        ],
        "probability_buckets": [{"bucket": key, **_metric(value, "active")} for key, value in probability_buckets.items()],
        "edge_buckets": [{"bucket": key, **_metric(value, "active")} for key, value in edge_buckets.items()],
        "miss_attribution": {
            "minutes_driven": sum(item["miss_attribution"] == "minutes_driven" for item in enriched),
            "rate_driven": sum(item["miss_attribution"] == "rate_driven" for item in enriched),
        },
        "examples": sorted(enriched, key=lambda item: abs(float(item["active_v3"]["error"])), reverse=True)[:20],
        "warnings": (
            ["One offer per game/player/market and one cluster-primary market are reported to limit sportsbook and correlation inflation."]
            + ([f"{len(rows) - len(paired_rows)} active v3 row(s) do not have a v3.2 shadow; active metrics remain available."] if len(paired_rows) < len(rows) else [])
        ) if offer_rows else ["No graded active v3 rows are available for this date."],
    }
