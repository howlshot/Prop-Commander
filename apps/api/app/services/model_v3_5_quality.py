from __future__ import annotations

from collections import defaultdict
from statistics import mean
from typing import Any

from .model_v3_2_quality import (
    _bootstrap_interval,
    _cluster_primary,
    _metric,
    _paired_rows,
    _selected_probability,
)
from .projection_v3_5 import PLAYER_MODEL_V3_5_VERSION


def _rebound_rows() -> list[dict[str, Any]]:
    return [
        row
        for row in _cluster_primary(_paired_rows(shadow_version=PLAYER_MODEL_V3_5_VERSION))
        if row.get("prop_type") == "player_rebounds"
    ]


def _relative_improvement(active: Any, shadow: Any) -> float | None:
    if active is None or shadow is None or float(active) == 0:
        return None
    return (float(active) - float(shadow)) / float(active)


def _consensus_metrics(rows: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
    samples: list[dict[str, float]] = []
    for row in rows:
        line = row.get("consensus_median_line")
        actual = row.get("actual_value")
        market_more = row.get("consensus_probability_more")
        market_less = row.get("consensus_probability_less")
        if line is None or actual is None or market_more is None or market_less is None:
            continue
        side, probability = _selected_probability(row, prefix)
        hit = None if float(actual) == float(line) else int(float(actual) < float(line)) if side == "LESS" else int(float(actual) > float(line))
        market_probability = float(market_less if side == "LESS" else market_more)
        samples.append(
            {
                "hit": float(hit) if hit is not None else float("nan"),
                "brier": (probability - hit) ** 2 if hit is not None else float("nan"),
                "model_market_edge": probability - market_probability,
                "line_difference": abs(float(row["line_value"]) - float(line)),
            }
        )
    decided = [row for row in samples if row["hit"] == row["hit"]]
    return {
        "count": len(samples),
        "hit_rate": round(mean(row["hit"] for row in decided), 6) if decided else None,
        "brier": round(mean(row["brier"] for row in decided), 6) if decided else None,
        "average_model_market_edge": round(mean(row["model_market_edge"] for row in samples), 6) if samples else None,
        "average_selected_consensus_line_difference": round(mean(row["line_difference"] for row in samples), 6) if samples else None,
    }


def _sample_bucket(row: dict[str, Any]) -> str:
    sample = int((((row.get("shadow_evidence") or {}).get("rebound_opportunity") or {}).get("history_sample_size") or 0))
    if sample < 8:
        return "5-7"
    if sample < 15:
        return "8-14"
    return "15+"


def _line_bucket(row: dict[str, Any]) -> str:
    median_line = row.get("consensus_median_line")
    if median_line is None:
        return "consensus_missing"
    difference = abs(float(row["line_value"]) - float(median_line))
    if difference < 0.01:
        return "same_line"
    if difference <= 0.5:
        return "half_point"
    return "one_plus_point"


def v3_5_validation() -> dict[str, Any]:
    rows = _rebound_rows()
    prospective = [row for row in rows if row.get("prospective_t60")]
    active = _metric(prospective, "active")
    shadow = _metric(prospective, "shadow")
    retrospective_active = _metric(rows, "active")
    retrospective_shadow = _metric(rows, "shadow")
    mae_improvement = _relative_improvement(active.get("mae"), shadow.get("mae"))
    brier_improvement = (
        float(active["brier"]) - float(shadow["brier"])
        if active.get("brier") is not None and shadow.get("brier") is not None
        else None
    )
    side_rows = []
    side_gate = True
    for side in ("MORE", "LESS"):
        selected = [row for row in prospective if str(row.get("active_side") or "").upper() == side]
        active_side = _metric(selected, "active")
        shadow_side = _metric(selected, "shadow")
        regression = None
        if active_side.get("mae") and shadow_side.get("mae") is not None:
            regression = (float(shadow_side["mae"]) - float(active_side["mae"])) / float(active_side["mae"])
            side_gate = side_gate and regression <= 0.05
        side_rows.append(
            {
                "side": side,
                "active_v3": active_side,
                "shadow_v3_5": shadow_side,
                "mae_regression": round(regression, 6) if regression is not None else None,
            }
        )
    dates = {row.get("game_date") for row in prospective if row.get("game_date")}
    gates = {
        "prospective_rebound_samples_200": len(prospective) >= 200,
        "t60_game_dates_20": len(dates) >= 20,
        "rebound_mae_improves_3pct": bool(mae_improvement is not None and mae_improvement >= 0.03),
        "rebound_brier_improves_0_005": bool(brier_improvement is not None and brier_improvement >= 0.005),
        "log_loss_non_regression": bool(
            active.get("log_loss") is not None
            and shadow.get("log_loss") is not None
            and shadow["log_loss"] <= active["log_loss"]
        ),
        "more_less_mae_regression_within_5pct": side_gate and any(row["active_v3"].get("count") for row in side_rows),
        "no_pick_volume_threshold_change": True,
    }
    return {
        "model_version": PLAYER_MODEL_V3_5_VERSION,
        "scope": "player_rebounds_only",
        "status": "shadow_only",
        "paired_rebound_count": len(rows),
        "prospective_t60_count": len(prospective),
        "prospective_t60_game_date_count": len(dates),
        "prospective": {
            "active_v3": active,
            "shadow_v3_5": shadow,
            "mae_improvement": round(mae_improvement, 6) if mae_improvement is not None else None,
            "brier_improvement": round(brier_improvement, 6) if brier_improvement is not None else None,
            "mae_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "mae"),
            "brier_bootstrap_interval": _bootstrap_interval(prospective, "shadow", "brier"),
        },
        "retrospective_observational": {
            "active_v3": retrospective_active,
            "shadow_v3_5": retrospective_shadow,
        },
        "by_side": side_rows,
        "by_history_sample": [
            {
                "sample_bucket": bucket,
                "active_v3": _metric([row for row in rows if _sample_bucket(row) == bucket], "active"),
                "shadow_v3_5": _metric([row for row in rows if _sample_bucket(row) == bucket], "shadow"),
            }
            for bucket in ("5-7", "8-14", "15+")
            if any(_sample_bucket(row) == bucket for row in rows)
        ],
        "activation_gates": gates,
        "activation_eligible": all(gates.values()),
        "warnings": [
            "v3.5 is rebound-only and shadow-only; it cannot affect production recommendations, readiness, conviction, or pick volume.",
            "Retrospective rows are diagnostic only. Activation gates require prospective T-60 rebound samples across 20 game dates.",
        ],
    }


def rebound_price_reliability() -> dict[str, Any]:
    rows = _rebound_rows()
    consensus_rows = [row for row in rows if row.get("consensus_median_line") is not None]
    line_segments: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        line_segments[_line_bucket(row)].append(row)
    return {
        "summary": {
            "paired_rebound_count": len(rows),
            "consensus_covered_count": len(consensus_rows),
            "consensus_coverage_rate": round(len(consensus_rows) / len(rows), 6) if rows else 0.0,
            "multiple_same_line_books": sum(int(row.get("consensus_same_line_book_count") or 0) >= 2 for row in rows),
            "average_bookmakers": round(mean(float(row.get("consensus_bookmaker_count") or 0) for row in rows), 3) if rows else 0.0,
            "average_line_dispersion": round(mean(float(row.get("consensus_line_dispersion") or 0) for row in consensus_rows), 6) if consensus_rows else None,
        },
        "selected_offer": {
            "active_v3": _metric(rows, "active"),
            "shadow_v3_5": _metric(rows, "shadow"),
        },
        "consensus_line": {
            "active_v3": _consensus_metrics(consensus_rows, "active"),
            "shadow_v3_5": _consensus_metrics(consensus_rows, "shadow"),
        },
        "by_selected_consensus_line_gap": [
            {
                "line_gap": bucket,
                "count": len(selected),
                "active_v3": _metric(selected, "active"),
                "shadow_v3_5": _metric(selected, "shadow"),
                "consensus_active": _consensus_metrics(selected, "active"),
                "consensus_shadow": _consensus_metrics(selected, "shadow"),
            }
            for bucket, selected in sorted(line_segments.items())
        ],
        "recommendation": (
            "Evaluate rebound reliability at the stored main/median consensus line when at least two books agree; keep exact offers for execution and CLV."
        ),
        "warnings": [
            "Consensus prices and lines are evaluation benchmarks only and never alter projected means.",
            "BetRivers and configured excluded bookmakers remain outside the benchmark.",
            "MORE and LESS are reported separately in v3.5 validation; no directional bias is hard-coded.",
        ],
    }
