from __future__ import annotations

import hashlib
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, pstdev
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .projections import no_vig_probabilities
from .stat_math import prop_type_to_stat_key, safe_float


MODEL_VERSION = "player_history_v4"
FEATURE_SET_VERSION = "learned_as_of_features_v1"
RANDOM_SEED = 42
MIN_PLAYER_HISTORY = 5
MIN_TRAIN_DATES = 10
SIMULATION_COUNT = 2000
COMPONENT_TARGETS = (
    "points",
    "rebounds",
    "assists",
    "turnovers",
    "steals",
    "blocks",
    "field_goals_attempted",
    "free_throws_attempted",
    "three_pointers_attempted",
)
FEATURE_COLUMNS = (
    "history_games",
    "rest_days",
    "is_home",
    "position_guard",
    "position_forward",
    "position_center",
    "minutes_avg_3",
    "minutes_avg_5",
    "minutes_avg_10",
    "minutes_avg_season",
    "minutes_std_10",
    "start_rate_3",
    "start_rate_5",
    "start_rate_10",
    "points_per_min_5",
    "points_per_min_10",
    "points_per_min_season",
    "rebounds_per_min_5",
    "rebounds_per_min_10",
    "rebounds_per_min_season",
    "assists_per_min_5",
    "assists_per_min_10",
    "assists_per_min_season",
    "turnovers_per_min_10",
    "steals_per_min_10",
    "blocks_per_min_10",
    "fga_per_min_10",
    "fta_per_min_10",
    "three_pa_per_min_10",
    "three_make_rate",
    "opponent_points_allowed",
    "opponent_rebounds_allowed",
    "opponent_assists_allowed",
    "opponent_pace",
    "spread",
    "total",
    "team_implied_total",
    "game_context_missing",
    "confirmed_out_teammates",
    "unresolved_teammates",
)
COMPONENT_FEATURE_COLUMNS = (*FEATURE_COLUMNS, "predicted_minutes")


def _avg(values: list[float]) -> float:
    return float(mean(values)) if values else 0.0


def _window(history: list[dict[str, Any]], size: int | None) -> list[dict[str, Any]]:
    return history[-size:] if size else history


def _per_minute(history: list[dict[str, Any]], key: str, size: int | None) -> float:
    selected = _window(history, size)
    minutes = sum(safe_float(row.get("minutes")) for row in selected)
    return sum(safe_float(row.get(key)) for row in selected) / minutes if minutes > 0 else 0.0


def _position_flags(position: str | None) -> tuple[float, float, float]:
    value = str(position or "").upper()
    return (
        1.0 if "G" in value else 0.0,
        1.0 if "F" in value else 0.0,
        1.0 if "C" in value else 0.0,
    )


def _feature_row(
    history: list[dict[str, Any]],
    *,
    game_date: str,
    position: str | None,
    is_home: bool,
    opponent_history: list[dict[str, Any]] | None = None,
    game_context: dict[str, Any] | None = None,
    teammate_context: dict[str, Any] | None = None,
) -> dict[str, float]:
    opponent_history = opponent_history or []
    game_context = game_context or {}
    teammate_context = teammate_context or {}
    minutes = [safe_float(row.get("minutes")) for row in _window(history, 10)]
    last_date = str(history[-1].get("game_date")) if history else None
    rest_days = 7.0
    if last_date:
        rest_days = max(0.0, min(14.0, float((datetime.fromisoformat(game_date) - datetime.fromisoformat(last_date)).days)))
    guard, forward, center = _position_flags(position)
    made = sum(safe_float(row.get("three_pointers_made")) for row in history)
    attempts = sum(safe_float(row.get("three_pointers_attempted")) for row in history)
    league_shrunk_make_rate = (made + 3.4) / (attempts + 10.0)
    opponent = _window(opponent_history, 10)
    features = {
        "history_games": float(len(history)),
        "rest_days": rest_days,
        "is_home": 1.0 if is_home else 0.0,
        "position_guard": guard,
        "position_forward": forward,
        "position_center": center,
        "minutes_avg_3": _avg([safe_float(row.get("minutes")) for row in _window(history, 3)]),
        "minutes_avg_5": _avg([safe_float(row.get("minutes")) for row in _window(history, 5)]),
        "minutes_avg_10": _avg(minutes),
        "minutes_avg_season": _avg([safe_float(row.get("minutes")) for row in history]),
        "minutes_std_10": float(pstdev(minutes)) if len(minutes) > 1 else 0.0,
        "start_rate_3": _avg([1.0 if row.get("started") else 0.0 for row in _window(history, 3)]),
        "start_rate_5": _avg([1.0 if row.get("started") else 0.0 for row in _window(history, 5)]),
        "start_rate_10": _avg([1.0 if row.get("started") else 0.0 for row in _window(history, 10)]),
        "three_make_rate": league_shrunk_make_rate,
        "opponent_points_allowed": _avg([safe_float(row.get("points")) for row in opponent]),
        "opponent_rebounds_allowed": _avg([safe_float(row.get("rebounds")) for row in opponent]),
        "opponent_assists_allowed": _avg([safe_float(row.get("assists")) for row in opponent]),
        "opponent_pace": _avg([safe_float(row.get("pace")) for row in opponent]),
        "spread": safe_float(game_context.get("spread")),
        "total": safe_float(game_context.get("total")),
        "team_implied_total": safe_float(game_context.get("team_implied_total")),
        "game_context_missing": 0.0 if game_context.get("spread") is not None and game_context.get("total") is not None else 1.0,
        "confirmed_out_teammates": float(len(teammate_context.get("out_teammates") or [])),
        "unresolved_teammates": float(len(teammate_context.get("questionable_teammates") or [])),
    }
    rate_keys = {
        "points": "points",
        "rebounds": "rebounds",
        "assists": "assists",
    }
    for prefix, key in rate_keys.items():
        features[f"{prefix}_per_min_5"] = _per_minute(history, key, 5)
        features[f"{prefix}_per_min_10"] = _per_minute(history, key, 10)
        features[f"{prefix}_per_min_season"] = _per_minute(history, key, None)
    for feature, key in (
        ("turnovers_per_min_10", "turnovers"),
        ("steals_per_min_10", "steals"),
        ("blocks_per_min_10", "blocks"),
        ("fga_per_min_10", "field_goals_attempted"),
        ("fta_per_min_10", "free_throws_attempted"),
        ("three_pa_per_min_10", "three_pointers_attempted"),
    ):
        features[feature] = _per_minute(history, key, 10)
    return {column: float(features.get(column, 0.0)) for column in FEATURE_COLUMNS}


def _baseline_predictions(history: list[dict[str, Any]]) -> dict[str, float]:
    def weighted(values: list[tuple[float, float]]) -> float:
        return sum(value * weight for value, weight in values) / sum(weight for _, weight in values)

    minutes = weighted(
        [
            (_avg([safe_float(row.get("minutes")) for row in history]), 0.25),
            (_avg([safe_float(row.get("minutes")) for row in _window(history, 10)]), 0.30),
            (_avg([safe_float(row.get("minutes")) for row in _window(history, 5)]), 0.25),
            (_avg([safe_float(row.get("minutes")) for row in _window(history, 3)]), 0.15),
            (safe_float(history[-1].get("minutes")), 0.05),
        ]
    )
    output = {"minutes": minutes}
    for target in COMPONENT_TARGETS:
        rate = weighted(
            [
                (_per_minute(history, target, None), 0.35),
                (_per_minute(history, target, 10), 0.35),
                (_per_minute(history, target, 5), 0.20),
                (_per_minute(history, target, 3), 0.10),
            ]
        )
        output[target] = max(0.0, minutes * rate)
    return output


def build_training_dataset() -> dict[str, Any]:
    with connect() as conn:
        logs = rows_to_dicts(
            conn.execute(
                """
                SELECT pgl.*, p.position_abbreviation, g.home_team_id, g.away_team_id
                FROM player_game_logs pgl
                JOIN players p ON p.id = pgl.player_id
                JOIN games g ON g.id = pgl.game_id
                WHERE pgl.game_date IS NOT NULL
                ORDER BY pgl.game_date, pgl.game_id, pgl.id
                """
            ).fetchall()
        )
    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in logs:
        by_date[str(row["game_date"])].append(row)
    player_history: dict[int, list[dict[str, Any]]] = defaultdict(list)
    opponent_allowed_history: dict[int, list[dict[str, Any]]] = defaultdict(list)
    examples: list[dict[str, Any]] = []
    for game_date in sorted(by_date):
        date_rows = by_date[game_date]
        for row in date_rows:
            history = player_history[int(row["player_id"])]
            if len(history) < MIN_PLAYER_HISTORY:
                continue
            features = _feature_row(
                history,
                game_date=game_date,
                position=row.get("position_abbreviation"),
                is_home=int(row.get("team_id") or 0) == int(row.get("home_team_id") or -1),
                opponent_history=opponent_allowed_history[int(row.get("opponent_team_id") or 0)],
            )
            targets = {"minutes": safe_float(row.get("minutes"))}
            targets.update({key: safe_float(row.get(key)) for key in COMPONENT_TARGETS})
            examples.append(
                {
                    "game_date": game_date,
                    "game_id": int(row["game_id"]),
                    "player_id": int(row["player_id"]),
                    "features": features,
                    "targets": targets,
                    "baseline": _baseline_predictions(history),
                }
            )
        grouped_games: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
        for row in date_rows:
            player_history[int(row["player_id"])].append(row)
            grouped_games[(int(row["game_id"]), int(row.get("team_id") or 0))].append(row)
        for (_, team_id), team_rows in grouped_games.items():
            opponent_id = int(team_rows[0].get("opponent_team_id") or 0)
            totals = {
                "points": sum(safe_float(row.get("points")) for row in team_rows),
                "rebounds": sum(safe_float(row.get("rebounds")) for row in team_rows),
                "assists": sum(safe_float(row.get("assists")) for row in team_rows),
                "pace": sum(safe_float(row.get("field_goals_attempted")) + safe_float(row.get("turnovers")) + 0.44 * safe_float(row.get("free_throws_attempted")) - safe_float(row.get("offensive_rebounds")) for row in team_rows),
            }
            if team_id and opponent_id:
                opponent_allowed_history[opponent_id].append(totals)
    return {
        "rows": examples,
        "row_count": len(examples),
        "game_dates": sorted({row["game_date"] for row in examples}),
        "feature_columns": list(FEATURE_COLUMNS),
        "component_feature_columns": list(COMPONENT_FEATURE_COLUMNS),
        "feature_schema_hash": hashlib.sha256("|".join((*FEATURE_COLUMNS, "components:", *COMPONENT_FEATURE_COLUMNS)).encode()).hexdigest(),
    }


def _matrix(rows: list[dict[str, Any]]) -> np.ndarray:
    return np.asarray([[row["features"][column] for column in FEATURE_COLUMNS] for row in rows], dtype=float)


def _component_matrix(features: np.ndarray, predicted_minutes: np.ndarray) -> np.ndarray:
    return np.column_stack((features, np.asarray(predicted_minutes, dtype=float)))


def _target(rows: list[dict[str, Any]], key: str) -> np.ndarray:
    return np.asarray([row["targets"][key] for row in rows], dtype=float)


def _point_model(loss: str = "squared_error") -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        loss=loss,
        learning_rate=0.06,
        max_iter=80,
        max_leaf_nodes=15,
        min_samples_leaf=20,
        l2_regularization=0.2,
        random_state=RANDOM_SEED,
    )


def _fit_models(rows: list[dict[str, Any]], include_quantiles: bool = False) -> dict[str, Any]:
    x = _matrix(rows)
    models: dict[str, Any] = {"minutes": _point_model().fit(x, _target(rows, "minutes"))}
    if include_quantiles:
        for label, quantile in (("minutes_q10", 0.1), ("minutes_q50", 0.5), ("minutes_q90", 0.9)):
            models[label] = HistGradientBoostingRegressor(
                loss="quantile",
                quantile=quantile,
                learning_rate=0.06,
                max_iter=80,
                max_leaf_nodes=15,
                min_samples_leaf=20,
                l2_regularization=0.2,
                random_state=RANDOM_SEED,
            ).fit(x, _target(rows, "minutes"))
    predicted_minutes = np.maximum(0.0, models["minutes"].predict(x))
    component_x = _component_matrix(x, predicted_minutes)
    for target in COMPONENT_TARGETS:
        models[target] = _point_model(loss="poisson").fit(component_x, _target(rows, target))
    return models


def _predict_models(models: dict[str, Any], features: np.ndarray) -> dict[str, np.ndarray]:
    minutes = np.maximum(0.0, models["minutes"].predict(features))
    component_features = _component_matrix(features, minutes)
    output = {"minutes": minutes}
    for target in COMPONENT_TARGETS:
        output[target] = np.maximum(0.0, models[target].predict(component_features))
    return output


def _mae(actual: list[float], predicted: list[float]) -> float | None:
    return round(float(np.mean(np.abs(np.asarray(actual) - np.asarray(predicted)))), 6) if actual else None


def _walk_forward(rows: list[dict[str, Any]]) -> dict[str, Any]:
    dates = sorted({row["game_date"] for row in rows})
    predictions: list[dict[str, Any]] = []
    for index, test_date in enumerate(dates):
        if index < MIN_TRAIN_DATES:
            continue
        training = [row for row in rows if row["game_date"] < test_date]
        testing = [row for row in rows if row["game_date"] == test_date]
        if len(training) < 100 or not testing:
            continue
        models = _fit_models(training)
        x = _matrix(testing)
        model_predictions = _predict_models(models, x)
        for row_index, row in enumerate(testing):
            predicted = {key: float(values[row_index]) for key, values in model_predictions.items()}
            predictions.append({"game_date": test_date, "actual": row["targets"], "predicted": predicted, "baseline": row["baseline"]})
    metrics: dict[str, Any] = {}
    for key in ("minutes", *COMPONENT_TARGETS):
        actual = [row["actual"][key] for row in predictions]
        learned = [row["predicted"][key] for row in predictions]
        baseline = [row["baseline"][key] for row in predictions]
        metrics[key] = {
            "v4_mae": _mae(actual, learned),
            "v3_baseline_mae": _mae(actual, baseline),
        }
    component_v4 = [metrics[key]["v4_mae"] for key in COMPONENT_TARGETS if metrics[key]["v4_mae"] is not None]
    component_v3 = [metrics[key]["v3_baseline_mae"] for key in COMPONENT_TARGETS if metrics[key]["v3_baseline_mae"] is not None]
    per_date = []
    for game_date in sorted({row["game_date"] for row in predictions}):
        selected = [row for row in predictions if row["game_date"] == game_date]
        learned_errors = [abs(row["actual"][key] - row["predicted"][key]) for row in selected for key in COMPONENT_TARGETS]
        baseline_errors = [abs(row["actual"][key] - row["baseline"][key]) for row in selected for key in COMPONENT_TARGETS]
        per_date.append(
            {
                "game_date": game_date,
                "count": len(selected),
                "v4_component_mae": round(mean(learned_errors), 6) if learned_errors else None,
                "v3_component_mae": round(mean(baseline_errors), 6) if baseline_errors else None,
            }
        )
    bootstrap: dict[str, Any] = {"iterations": 500, "v3_mae_95_interval": None, "v4_mae_95_interval": None}
    if len(per_date) >= 2:
        rng = np.random.default_rng(RANDOM_SEED)
        v3_samples: list[float] = []
        v4_samples: list[float] = []
        for _ in range(500):
            sampled = rng.choice(per_date, size=len(per_date), replace=True)
            v3_samples.append(mean(float(row["v3_component_mae"]) for row in sampled))
            v4_samples.append(mean(float(row["v4_component_mae"]) for row in sampled))
        bootstrap["v3_mae_95_interval"] = [round(float(np.quantile(v3_samples, 0.025)), 6), round(float(np.quantile(v3_samples, 0.975)), 6)]
        bootstrap["v4_mae_95_interval"] = [round(float(np.quantile(v4_samples, 0.025)), 6), round(float(np.quantile(v4_samples, 0.975)), 6)]
    return {
        "prediction_count": len(predictions),
        "heldout_game_dates": sorted({row["game_date"] for row in predictions}),
        "heldout_game_date_count": len({row["game_date"] for row in predictions}),
        "targets": metrics,
        "aggregate_component_mae": {
            "v4": round(mean(component_v4), 6) if component_v4 else None,
            "v3": round(mean(component_v3), 6) if component_v3 else None,
        },
        "per_date": per_date,
        "date_bootstrap": bootstrap,
    }


def _artifact_dir() -> Path:
    path = Path(os.getenv("MODEL_ARTIFACT_DIR", str(get_settings().db_path.parent / "models")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def rebuild_v4(*, dry_run: bool = True) -> dict[str, Any]:
    dataset = build_training_dataset()
    warnings: list[str] = []
    if dataset["row_count"] < 100:
        return {"status": "insufficient_data", "dry_run": dry_run, **{key: dataset[key] for key in ("row_count", "game_dates")}, "warnings": ["At least 100 as-of examples are required."]}
    validation = _walk_forward(dataset["rows"])
    if validation["heldout_game_date_count"] < 20:
        warnings.append("Fewer than 20 held-out game dates are available; v4 cannot activate.")
    aggregate = validation.get("aggregate_component_mae") or {}
    if aggregate.get("v3") is not None and aggregate.get("v4") is not None:
        if float(aggregate["v4"]) > float(aggregate["v3"]) * 0.97:
            warnings.append("v4 did not improve aggregate component MAE by the required 3%; it remains shadow-only.")
    minutes = (validation.get("targets") or {}).get("minutes") or {}
    if minutes.get("v3_baseline_mae") is not None and minutes.get("v4_mae") is not None:
        if float(minutes["v4_mae"]) > float(minutes["v3_baseline_mae"]):
            warnings.append("v4 minutes MAE regressed versus the v3 baseline; activation is blocked.")
    summary = {
        "status": "validated" if validation["prediction_count"] else "insufficient_data",
        "dry_run": dry_run,
        "model_version": MODEL_VERSION,
        "feature_set_version": FEATURE_SET_VERSION,
        "row_count": dataset["row_count"],
        "game_date_count": len(dataset["game_dates"]),
        "trained_through": dataset["game_dates"][-1] if dataset["game_dates"] else None,
        "feature_schema_hash": dataset["feature_schema_hash"],
        "validation": validation,
        "warnings": warnings,
    }
    if dry_run:
        return summary
    with connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO model_training_runs(
              model_version,feature_set_version,status,random_seed,trained_through,row_count,
              game_date_count,heldout_game_date_count,feature_schema_hash,metrics_json,warnings_json
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                MODEL_VERSION,
                FEATURE_SET_VERSION,
                "training",
                RANDOM_SEED,
                summary["trained_through"],
                dataset["row_count"],
                len(dataset["game_dates"]),
                validation["heldout_game_date_count"],
                dataset["feature_schema_hash"],
                json_dumps(validation),
                json_dumps(warnings),
            ),
        )
        run_id = int(cursor.lastrowid)
    models = _fit_models(dataset["rows"], include_quantiles=True)
    x = _matrix(dataset["rows"])
    fitted_predictions = _predict_models(models, x)
    residuals = []
    for index, row in enumerate(dataset["rows"]):
        residuals.append(
            {
                key: float(row["targets"][key]) - float(fitted_predictions[key][index])
                for key in ("minutes", *COMPONENT_TARGETS)
            }
        )
    artifact = {
        "model_version": MODEL_VERSION,
        "feature_set_version": FEATURE_SET_VERSION,
        "feature_columns": list(FEATURE_COLUMNS),
        "component_feature_columns": list(COMPONENT_FEATURE_COLUMNS),
        "feature_schema_hash": dataset["feature_schema_hash"],
        "trained_through": summary["trained_through"],
        "models": models,
        "residuals": residuals,
        "validation": validation,
        "random_seed": RANDOM_SEED,
    }
    artifact_path = _artifact_dir() / f"{MODEL_VERSION}-run-{run_id}.joblib"
    joblib.dump(artifact, artifact_path)
    digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
    with connect() as conn:
        conn.execute(
            """
            UPDATE model_training_runs
            SET status='success', artifact_path=?, artifact_sha256=?, finished_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (str(artifact_path), digest, run_id),
        )
    return {**summary, "training_run_id": run_id, "artifact_path": str(artifact_path), "artifact_sha256": digest}


def latest_training_run() -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(
            conn.execute(
                "SELECT * FROM model_training_runs WHERE model_version=? AND status='success' ORDER BY id DESC LIMIT 1",
                (MODEL_VERSION,),
            ).fetchone()
        )


def _load_artifact(run: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    run = run or latest_training_run()
    if not run or not run.get("artifact_path"):
        return None, run
    path = Path(str(run["artifact_path"]))
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != run.get("artifact_sha256"):
        return None, run
    return joblib.load(path), run


def _current_features(snapshot: dict[str, Any], context: dict[str, Any]) -> tuple[dict[str, float], list[dict[str, Any]]]:
    from .entity_matching import match_provenance
    from .player_splits import player_logs

    as_of = (context.get("projection_provenance") or {}).get("feature_cutoff")
    provenance = match_provenance(int(snapshot["player_id"]))
    stats_player_id = int(provenance.get("stats_player_id") or snapshot["player_id"])
    logs = list(reversed(player_logs(stats_player_id, limit=80, as_of=as_of)))
    if len(logs) < MIN_PLAYER_HISTORY:
        return {}, logs
    role = (context.get("role_matchup_context") or {}).get("player_role") or {}
    position = (role.get("position") or {}).get("abbreviation")
    game = context.get("game_context") or {}
    features = _feature_row(
        logs,
        game_date=str(as_of or datetime.now(timezone.utc).isoformat())[:10],
        position=position,
        is_home=(game.get("home_away") == "home"),
        opponent_history=[],
        game_context=game,
        teammate_context=context.get("teammate_context") or {},
    )
    opponent = context.get("opponent_context") or {}
    features["opponent_points_allowed"] = safe_float((opponent.get("points_allowed") or 0))
    features["opponent_rebounds_allowed"] = safe_float(opponent.get("rebounds_allowed"))
    features["opponent_assists_allowed"] = safe_float(opponent.get("assists_allowed"))
    features["opponent_pace"] = safe_float(opponent.get("pace_proxy"))
    features["stats_player_id"] = float(stats_player_id)
    return features, logs


def project_v4_shadow(snapshot: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    artifact, run = _load_artifact()
    if not artifact or not run:
        return None
    features, logs = _current_features(snapshot, context)
    if not features:
        return None
    x = np.asarray([[features[column] for column in FEATURE_COLUMNS]], dtype=float)
    models = artifact["models"]
    predicted_arrays = _predict_models(models, x)
    predictions = {key: float(values[0]) for key, values in predicted_arrays.items()}
    raw_minute_bounds = sorted(
        min(48.0, max(0.0, float(models[label].predict(x)[0])))
        for label in ("minutes_q10", "minutes_q50", "minutes_q90")
    )
    minute_bounds = dict(zip(("q10", "q50", "q90"), raw_minute_bounds, strict=True))
    seed = int(hashlib.sha256(f"{snapshot.get('id')}:{snapshot.get('line_value')}:{artifact['trained_through']}".encode()).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)
    residuals = artifact.get("residuals") or [{}]
    indices = rng.integers(0, len(residuals), size=SIMULATION_COUNT)
    made = sum(safe_float(row.get("three_pointers_made")) for row in logs)
    attempts = sum(safe_float(row.get("three_pointers_attempted")) for row in logs)
    make_alpha = made + 3.4
    make_beta = max(0.0, attempts - made) + 6.6
    samples: list[float] = []
    stat_key = prop_type_to_stat_key(str(snapshot.get("prop_type") or ""))
    line = float(snapshot["line_value"])
    for residual_index in indices:
        residual = residuals[int(residual_index)]
        sampled_minutes = min(48.0, max(0.0, predictions["minutes"] + float(residual.get("minutes", 0.0))))
        minute_scale = sampled_minutes / max(predictions["minutes"], 1.0)
        component = {
            key: float(max(0, int(round((predictions[key] + float(residual.get(key, 0.0))) * minute_scale))))
            for key in COMPONENT_TARGETS
        }
        sampled_three_pa = max(0, int(round(component["three_pointers_attempted"])))
        three_rate = float(rng.beta(make_alpha, make_beta))
        component["three_pointers_made"] = float(rng.binomial(sampled_three_pa, three_rate))
        component["pra"] = component["points"] + component["rebounds"] + component["assists"]
        component["pr"] = component["points"] + component["rebounds"]
        component["pa"] = component["points"] + component["assists"]
        component["ra"] = component["rebounds"] + component["assists"]
        component["stocks"] = component["steals"] + component["blocks"]
        component["fantasy_points"] = component["points"] + 1.2 * component["rebounds"] + 1.5 * component["assists"] + 3 * component["steals"] + 3 * component["blocks"] - component["turnovers"]
        samples.append(float(component.get(stat_key, 0.0)))
    values = np.asarray(samples)
    probability_more = float(np.mean(values > line))
    probability_less = float(np.mean(values < line))
    probability_push = float(np.mean(values == line))
    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    side = "MORE" if probability_more >= probability_less else "LESS"
    selected_model = probability_more if side == "MORE" else probability_less
    selected_market = market_more if side == "MORE" else market_less
    return {
        "model_version": MODEL_VERSION,
        "training_run_id": int(run["id"]),
        "projected_mean": round(float(np.mean(values)), 4),
        "projected_median": round(float(np.median(values)), 4),
        "lower_bound": round(float(np.quantile(values, 0.1)), 4),
        "upper_bound": round(float(np.quantile(values, 0.9)), 4),
        "probability_more": round(probability_more, 6),
        "probability_less": round(probability_less, 6),
        "probability_push": round(probability_push, 6),
        "market_probability_more": round(market_more, 6),
        "market_probability_less": round(market_less, 6),
        "model_market_edge": round(selected_model - selected_market, 6),
        "side": side,
        "confidence": None,
        "label": "SHADOW",
        "minutes": {"projected": predictions["minutes"], **minute_bounds},
        "component_predictions": predictions,
        "distribution": {"kind": "correlated_residual_simulation", "samples": SIMULATION_COUNT, "seed": seed},
        "feature_snapshot": features,
        "as_of_time": (context.get("projection_provenance") or {}).get("as_of"),
        "feature_set_version": FEATURE_SET_VERSION,
        "warnings": ["Shadow-only v4 prediction; it does not affect the active board."],
    }


def store_v4_shadow(prop_snapshot_id: int, result: dict[str, Any] | None, conn: Any | None = None) -> int | None:
    if not result:
        return None
    def insert(connection: Any) -> int:
        cursor = connection.execute(
            """
            INSERT INTO shadow_projection_snapshots(
              prop_snapshot_id,model_version,projected_mean,projected_median,probability_more,
              probability_less,probability_push,side,label,training_run_id,lower_bound,upper_bound,
              market_probability_more,market_probability_less,model_market_edge,distribution_json,
              feature_snapshot_json,evidence_json,as_of_time,feature_set_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                prop_snapshot_id,
                result["model_version"],
                result["projected_mean"],
                result["projected_median"],
                result["probability_more"],
                result["probability_less"],
                result["probability_push"],
                result["side"],
                result["label"],
                result["training_run_id"],
                result["lower_bound"],
                result["upper_bound"],
                result["market_probability_more"],
                result["market_probability_less"],
                result["model_market_edge"],
                json_dumps(result["distribution"]),
                json_dumps(result["feature_snapshot"]),
                json_dumps(result),
                result.get("as_of_time"),
                result["feature_set_version"],
            ),
        )
        return int(cursor.lastrowid)
    if conn is not None:
        return insert(conn)
    with connect() as connection:
        return insert(connection)
