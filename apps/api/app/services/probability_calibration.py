from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from ..db import connect, json_dumps, rows_to_dicts
from .calibration import cluster_family, market_family


MIN_OVERALL_PROFILE_SAMPLES = 200
MIN_NARROW_PROFILE_SAMPLES = 120
MIN_PROFILE_GAME_DATES = 20
MAX_FAMILY_BRIER_REGRESSION = 0.02


def _selected_probability(row: dict[str, Any]) -> float | None:
    side = str(row.get("side") or "").upper()
    if side == "MORE":
        value = row.get("empirical_probability_more")
        if value is None:
            value = row.get("probability_more")
    elif side == "LESS":
        value = row.get("empirical_probability_less")
        if value is None:
            value = row.get("probability_less")
    else:
        return None
    return float(value) if value is not None else None


def _training_rows(model_version: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_projection AS (
                  SELECT MAX(id) AS projection_id, prop_snapshot_id
                  FROM prop_projections
                  WHERE model_version = ?
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pps.id AS prop_snapshot_id,
                  pps.game_id,
                  pps.player_id,
                  pps.prop_type,
                  COALESCE(eg.game_date, g.game_date, SUBSTR(g.commence_time, 1, 10), SUBSTR(o.graded_at, 1, 10)) AS game_date,
                  pp.model_version,
                  pp.confidence,
                  pp.probability_more,
                  pp.probability_less,
                  pp.raw_probability_more,
                  pp.raw_probability_less,
                  pp.empirical_probability_more,
                  pp.empirical_probability_less,
                  r.label,
                  r.side,
                  gr.hit
                FROM latest_projection lp
                JOIN prop_projections pp ON pp.id = lp.projection_id
                JOIN player_prop_snapshots pps ON pps.id = pp.prop_snapshot_id
                JOIN games g ON g.id = pps.game_id
                JOIN outcomes o ON o.prop_snapshot_id = pps.id
                JOIN graded_results gr ON gr.outcome_id = o.id
                LEFT JOIN recommendations r ON r.projection_id = pp.id
                LEFT JOIN game_source_links gsl ON gsl.odds_game_id = pps.game_id AND gsl.deleted_at IS NULL
                LEFT JOIN games eg ON eg.id = gsl.espn_game_id
                WHERE gr.hit IN (0, 1)
                  AND datetime(COALESCE(pps.ingested_at, pps.source_updated_at)) <= datetime(g.commence_time)
                """,
                (model_version,),
            ).fetchall()
        )
    grouped: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in rows:
        probability = _selected_probability(row)
        if probability is None:
            continue
        row["probability"] = probability
        row["market_family"] = market_family(row.get("prop_type"))
        key = (int(row.get("game_id") or 0), int(row.get("player_id") or 0), cluster_family(row.get("prop_type")))
        score = (
            1 if str(row.get("label") or "") == "PLAY" else 0,
            float(row.get("confidence") or 0),
            probability,
            int(row.get("prop_snapshot_id") or 0),
        )
        if key not in grouped or score > grouped[key]["_score"]:
            grouped[key] = {**row, "_score": score}
    return sorted(grouped.values(), key=lambda row: (str(row.get("game_date") or ""), int(row.get("prop_snapshot_id") or 0)))


def fit_isotonic(samples: list[tuple[float, int]]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for probability, hit in sorted(samples, key=lambda item: item[0]):
        blocks.append(
            {
                "x_min": float(probability),
                "x_max": float(probability),
                "weight": 1.0,
                "target_sum": float(hit),
                "count": 1,
            }
        )
        while len(blocks) >= 2:
            left = blocks[-2]
            right = blocks[-1]
            left_mean = left["target_sum"] / left["weight"]
            right_mean = right["target_sum"] / right["weight"]
            if left_mean <= right_mean:
                break
            blocks[-2:] = [
                {
                    "x_min": left["x_min"],
                    "x_max": right["x_max"],
                    "weight": left["weight"] + right["weight"],
                    "target_sum": left["target_sum"] + right["target_sum"],
                    "count": left["count"] + right["count"],
                }
            ]
    return [
        {
            "x_min": round(block["x_min"], 6),
            "x_max": round(block["x_max"], 6),
            "y": round(block["target_sum"] / block["weight"], 6),
            "count": int(block["count"]),
        }
        for block in blocks
    ]


def apply_isotonic(probability: float, knots: list[dict[str, Any]]) -> float:
    if not knots:
        return probability
    for knot in knots:
        if float(knot["x_min"]) <= probability <= float(knot["x_max"]):
            return float(knot["y"])
    nearest = min(knots, key=lambda knot: min(abs(probability - float(knot["x_min"])), abs(probability - float(knot["x_max"]))))
    return float(nearest["y"])


def _scope_rows(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    scopes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        family = str(row.get("market_family") or "unknown")
        side = str(row.get("side") or "NONE").upper()
        scopes["overall"].append(row)
        scopes[f"side:{side}"].append(row)
        scopes[f"family:{family}"].append(row)
        scopes[f"family:{family}:side:{side}"].append(row)
    return scopes


def _scope_fields(scope_key: str) -> tuple[str | None, str | None]:
    parts = scope_key.split(":")
    family = parts[1] if parts and parts[0] == "family" and len(parts) > 1 else None
    side = parts[-1] if "side" in parts else None
    return family, side


def _walk_forward_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    dates = sorted({str(row.get("game_date")) for row in rows if row.get("game_date")})
    predictions: list[tuple[float, float, int]] = []
    evaluated_dates: list[str] = []
    for game_date in dates:
        training = [row for row in rows if str(row.get("game_date") or "") < game_date]
        testing = [row for row in rows if str(row.get("game_date") or "") == game_date]
        training_dates = {str(row.get("game_date")) for row in training if row.get("game_date")}
        if len(training) < MIN_NARROW_PROFILE_SAMPLES or len(training_dates) < MIN_PROFILE_GAME_DATES:
            continue
        knots = fit_isotonic([(float(row["probability"]), int(row["hit"])) for row in training])
        for row in testing:
            raw = float(row["probability"])
            predictions.append((raw, apply_isotonic(raw, knots), int(row["hit"])))
        evaluated_dates.append(game_date)
    if not predictions:
        return {
            "evaluated_rows": 0,
            "evaluated_game_dates": 0,
            "raw_brier": None,
            "calibrated_brier": None,
            "warning": "Not enough prior game dates for walk-forward calibration evaluation.",
        }
    return {
        "evaluated_rows": len(predictions),
        "evaluated_game_dates": len(evaluated_dates),
        "raw_brier": round(sum((raw - hit) ** 2 for raw, _, hit in predictions) / len(predictions), 6),
        "calibrated_brier": round(sum((calibrated - hit) ** 2 for _, calibrated, hit in predictions) / len(predictions), 6),
        "warning": None,
    }


def rebuild_probability_calibration(model_version: str = "player_history_v3", dry_run: bool = False) -> dict[str, Any]:
    rows = _training_rows(model_version)
    family_walk_forward = {
        key: _walk_forward_metrics(selected)
        for key, selected in _scope_rows(rows).items()
        if key.startswith("family:") and ":side:" not in key
    }
    family_regressions = {
        key: round(float(metric["calibrated_brier"]) - float(metric["raw_brier"]), 6)
        for key, metric in family_walk_forward.items()
        if metric.get("raw_brier") is not None and metric.get("calibrated_brier") is not None
    }
    family_guard_passed = all(value <= MAX_FAMILY_BRIER_REGRESSION for value in family_regressions.values())
    profiles: list[dict[str, Any]] = []
    for scope_key, selected in sorted(_scope_rows(rows).items()):
        game_dates = sorted({str(row.get("game_date")) for row in selected if row.get("game_date")})
        samples = [(float(row["probability"]), int(row["hit"])) for row in selected]
        knots = fit_isotonic(samples)
        walk_forward = _walk_forward_metrics(selected)
        minimum_samples = MIN_OVERALL_PROFILE_SAMPLES if scope_key == "overall" else MIN_NARROW_PROFILE_SAMPLES
        walk_forward_improves = (
            walk_forward.get("raw_brier") is not None
            and walk_forward.get("calibrated_brier") is not None
            and float(walk_forward["calibrated_brier"]) < float(walk_forward["raw_brier"])
        )
        active = (
            len(samples) >= minimum_samples
            and len(game_dates) >= MIN_PROFILE_GAME_DATES
            and walk_forward_improves
            and family_guard_passed
        )
        raw_brier = sum((probability - hit) ** 2 for probability, hit in samples) / len(samples) if samples else None
        calibrated_brier = (
            sum((apply_isotonic(probability, knots) - hit) ** 2 for probability, hit in samples) / len(samples)
            if samples
            else None
        )
        family, side = _scope_fields(scope_key)
        profiles.append(
            {
                "scope_key": scope_key,
                "market_family": family,
                "side": side,
                "sample_count": len(samples),
                "game_date_count": len(game_dates),
                "knots": knots,
                "trained_through": game_dates[-1] if game_dates else None,
                "active": active,
                "summary": {
                    "raw_brier": round(raw_brier, 6) if raw_brier is not None else None,
                    "calibrated_brier_in_sample": round(calibrated_brier, 6) if calibrated_brier is not None else None,
                    "activation_min_samples": minimum_samples,
                    "activation_min_game_dates": MIN_PROFILE_GAME_DATES,
                    "walk_forward": walk_forward,
                    "family_guard_passed": family_guard_passed,
                    "family_regressions": family_regressions,
                },
            }
        )
    if not dry_run:
        with connect() as conn:
            conn.execute("UPDATE probability_calibration_profiles SET active = 0 WHERE model_version = ?", (model_version,))
            for profile in profiles:
                conn.execute(
                    """
                    INSERT INTO probability_calibration_profiles(
                      model_version, scope_key, market_family, side, sample_count,
                      game_date_count, knots_json, summary_json, trained_through, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        model_version,
                        profile["scope_key"],
                        profile["market_family"],
                        profile["side"],
                        profile["sample_count"],
                        profile["game_date_count"],
                        json_dumps(profile["knots"]),
                        json_dumps(profile["summary"]),
                        profile["trained_through"],
                        1 if profile["active"] else 0,
                    ),
                )
    return {
        "model_version": model_version,
        "dry_run": dry_run,
        "training_rows": len(rows),
        "game_date_count": len({str(row.get("game_date")) for row in rows if row.get("game_date")}),
        "profiles": profiles,
        "active_profiles": sum(1 for profile in profiles if profile["active"]),
        "walk_forward": _walk_forward_metrics(rows),
        "family_walk_forward": family_walk_forward,
        "family_guard_passed": family_guard_passed,
        "warnings": ["Profiles remain shadow-only unless walk-forward Brier improves and family regression guards pass."],
    }


def _profile_candidates(model_version: str, prop_type: str, side: str, as_of: str | None = None) -> list[dict[str, Any]]:
    family = market_family(prop_type)
    keys = [f"family:{family}:side:{side}", f"family:{family}", f"side:{side}", "overall"]
    placeholders = ",".join("?" for _ in keys)
    cutoff_clause = "AND (trained_through IS NULL OR trained_through < ?)" if as_of else ""
    params: list[Any] = [model_version, *keys]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT *
                FROM probability_calibration_profiles
                WHERE model_version = ? AND active = 1 AND scope_key IN ({placeholders})
                  {cutoff_clause}
                ORDER BY id DESC
                """,
                params,
            ).fetchall()
        )
    latest = {str(row["scope_key"]): row for row in rows}
    return [latest[key] for key in keys if key in latest]


def calibrated_probability(model_version: str, prop_type: str, side: str, probability: float, as_of: str | None = None) -> dict[str, Any]:
    profiles = _profile_candidates(model_version, prop_type, side, as_of=as_of)
    if not profiles:
        return {
            "probability": probability,
            "profile_id": None,
            "scope_key": None,
            "sample_count": 0,
            "active": False,
            "warning": "No active empirical calibration profile; raw hybrid probability is used.",
        }
    profile = profiles[0]
    try:
        knots = json.loads(str(profile.get("knots_json") or "[]"))
    except json.JSONDecodeError:
        knots = []
    return {
        "probability": max(0.01, min(0.99, apply_isotonic(probability, knots))),
        "profile_id": profile.get("id"),
        "scope_key": profile.get("scope_key"),
        "sample_count": profile.get("sample_count"),
        "game_date_count": profile.get("game_date_count"),
        "trained_through": profile.get("trained_through"),
        "active": True,
        "warning": None,
    }


def probability_calibration_status(model_version: str | None = None) -> dict[str, Any]:
    clauses = []
    params: list[Any] = []
    if model_version:
        clauses.append("model_version = ?")
        params.append(model_version)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"SELECT * FROM probability_calibration_profiles {where} ORDER BY created_at DESC, id DESC",
                params,
            ).fetchall()
        )
    profiles = []
    for row in rows:
        try:
            summary = json.loads(str(row.get("summary_json") or "{}"))
        except json.JSONDecodeError:
            summary = {}
        profiles.append(
            {
                "id": row.get("id"),
                "model_version": row.get("model_version"),
                "scope_key": row.get("scope_key"),
                "sample_count": row.get("sample_count"),
                "game_date_count": row.get("game_date_count"),
                "trained_through": row.get("trained_through"),
                "active": bool(row.get("active")),
                "summary": summary,
            }
        )
    return {
        "profiles": profiles,
        "active_count": sum(1 for profile in profiles if profile["active"]),
        "warnings": [] if profiles else ["No probability calibration profiles have been built."],
    }


def model_comparison() -> dict[str, Any]:
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH latest_shadow AS (
                  SELECT MAX(id) AS id, prop_snapshot_id, model_version
                  FROM shadow_projection_snapshots
                  GROUP BY prop_snapshot_id, model_version
                ),
                latest_active AS (
                  SELECT MAX(id) AS id, prop_snapshot_id, model_version
                  FROM prop_projections
                  GROUP BY prop_snapshot_id, model_version
                )
                SELECT 'shadow' AS projection_kind, sp.model_version, sp.prop_snapshot_id,
                  sp.projected_mean, sp.probability_more, sp.probability_less, sp.side,
                  pps.line_value, o.actual_value
                FROM latest_shadow ls
                JOIN shadow_projection_snapshots sp ON sp.id = ls.id
                JOIN player_prop_snapshots pps ON pps.id = sp.prop_snapshot_id
                JOIN outcomes o ON o.prop_snapshot_id = sp.prop_snapshot_id
                WHERE o.actual_value IS NOT NULL
                UNION ALL
                SELECT 'active' AS projection_kind, pp.model_version, pp.prop_snapshot_id,
                  pp.projected_mean, pp.probability_more, pp.probability_less, r.side,
                  pps.line_value, o.actual_value
                FROM latest_active la
                JOIN prop_projections pp ON pp.id = la.id
                JOIN recommendations r ON r.projection_id = pp.id
                JOIN player_prop_snapshots pps ON pps.id = pp.prop_snapshot_id
                JOIN outcomes o ON o.prop_snapshot_id = pp.prop_snapshot_id
                WHERE o.actual_value IS NOT NULL
                  AND EXISTS (
                    SELECT 1 FROM shadow_projection_snapshots sp
                    WHERE sp.prop_snapshot_id = pp.prop_snapshot_id
                  )
                """
            ).fetchall()
        )
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, int]] = set()
    for row in rows:
        key = (str(row.get("model_version")), int(row.get("prop_snapshot_id") or 0))
        if key in seen:
            continue
        seen.add(key)
        by_model[key[0]].append(row)
    segments = []
    for version, selected in sorted(by_model.items()):
        errors = [float(row["actual_value"]) - float(row["projected_mean"]) for row in selected]
        graded: list[tuple[float, int]] = []
        for row in selected:
            side = str(row.get("side") or "").upper()
            if side not in {"MORE", "LESS"}:
                continue
            probability = row.get("probability_more") if side == "MORE" else row.get("probability_less")
            if probability is None:
                continue
            actual = float(row["actual_value"])
            line = float(row["line_value"])
            hit = int(actual > line) if side == "MORE" else int(actual < line)
            graded.append((float(probability), hit))
        segments.append(
            {
                "model_version": version,
                "count": len(selected),
                "mae": round(sum(abs(error) for error in errors) / len(errors), 4) if errors else None,
                "bias": round(sum(errors) / len(errors), 4) if errors else None,
                "hit_rate": round(sum(hit for _, hit in graded) / len(graded), 4) if graded else None,
                "brier": round(sum((probability - hit) ** 2 for probability, hit in graded) / len(graded), 4) if graded else None,
            }
        )
    return {
        "models": segments,
        "warnings": ["Shadow comparisons begin with v0.8.9 and do not backfill historical counterfactual projections."],
    }
