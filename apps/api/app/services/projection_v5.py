from __future__ import annotations

import hashlib
import math
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, pstdev
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .decision_policy import market_edge_decision, reliability_from_uncertainty
from .entity_matching import match_provenance
from .player_splits import player_logs
from .projections import no_vig_probabilities
from .stat_math import prop_type_to_stat_key, safe_float, stat_value


MODEL_VERSION = "player_history_v5"
FEATURE_SET_VERSION = "crossfit_residual_components_v2"
RANDOM_SEED = 20260722
MIN_PLAYER_HISTORY = 5
MIN_TRAIN_DATES = 10
MIN_TRAIN_ROWS = 120
SIMULATION_DRAWS = 4_000
LEARNED_COMPONENT_WEIGHT = 0.35

COUNT_TARGETS = ("field_goals_attempted", "three_pointers_attempted", "free_throws_attempted", "turnovers", "steals", "blocks")
SHARE_TARGETS = ("offensive_rebound_share", "defensive_rebound_share", "assist_share")
MODEL_TARGETS = (*COUNT_TARGETS, *SHARE_TARGETS)

FEATURE_COLUMNS = (
    "history_games", "rest_days", "is_home",
    "position_guard", "position_forward", "position_center",
    "minutes_avg_3", "minutes_avg_5", "minutes_avg_10", "minutes_avg_season", "minutes_std_10",
    "start_rate_3", "start_rate_5", "start_rate_10",
    "fga_per_min_5", "fga_per_min_10", "fga_per_min_season",
    "three_pa_per_min_5", "three_pa_per_min_10", "three_pa_per_min_season",
    "fta_per_min_5", "fta_per_min_10", "fta_per_min_season",
    "oreb_per_min_10", "dreb_per_min_10", "assists_per_min_10",
    "turnovers_per_min_10", "steals_per_min_10", "blocks_per_min_10",
    "two_point_rate", "three_point_rate", "free_throw_rate",
    "two_point_attempts_history", "three_point_attempts_history", "free_throw_attempts_history",
    "team_fgm_avg_10", "team_own_misses_avg_10", "team_pace_avg_10",
    "opponent_fgm_allowed_avg_10", "opponent_misses_avg_10", "opponent_pace_allowed_avg_10",
    "minutes_regime", "fga_regime", "three_pa_regime", "fta_regime",
)
COMPONENT_FEATURE_COLUMNS = (*FEATURE_COLUMNS, "crossfit_predicted_minutes")


def _avg(values: list[float]) -> float:
    return float(mean(values)) if values else 0.0


def _window(rows: list[dict[str, Any]], size: int | None) -> list[dict[str, Any]]:
    return rows[-size:] if size else rows


def _per_minute(rows: list[dict[str, Any]], key: str, size: int | None) -> float:
    selected = _window(rows, size)
    minutes = sum(safe_float(row.get("minutes")) for row in selected)
    return sum(safe_float(row.get(key)) for row in selected) / minutes if minutes > 0 else 0.0


def _position_flags(position: str | None) -> tuple[float, float, float]:
    value = str(position or "").upper()
    return (float("G" in value), float("F" in value), float("C" in value))


def _shrunk_rate(made: float, attempts: float, league_rate: float, prior_attempts: float) -> float:
    return (made + league_rate * prior_attempts) / (attempts + prior_attempts) if attempts + prior_attempts else league_rate


def _regime(rows: list[dict[str, Any]], key: str) -> float:
    if len(rows) < 8:
        return 0.0
    recent = _avg([safe_float(row.get(key)) for row in rows[-3:]])
    prior = _avg([safe_float(row.get(key)) for row in rows[-8:-3]])
    if prior <= 0:
        return 0.0
    change = (recent - prior) / prior
    supporting = sum(
        (safe_float(row.get(key)) >= prior if change > 0 else safe_float(row.get(key)) <= prior)
        for row in rows[-3:]
    )
    return max(-0.2, min(0.2, change * 0.3)) if abs(change) >= 0.2 and supporting >= 2 else 0.0


def _missed_shots(row: dict[str, Any]) -> float:
    return max(0.0, safe_float(row.get("field_goals_attempted")) - safe_float(row.get("field_goals_made"))) + 0.44 * max(
        0.0, safe_float(row.get("free_throws_attempted")) - safe_float(row.get("free_throws_made"))
    )


def _pace(row: dict[str, Any]) -> float:
    return safe_float(row.get("field_goals_attempted")) + safe_float(row.get("turnovers")) + 0.44 * safe_float(
        row.get("free_throws_attempted")
    ) - safe_float(row.get("offensive_rebounds"))


def _team_totals(rows: list[dict[str, Any]]) -> dict[tuple[int, int], dict[str, float]]:
    output: dict[tuple[int, int], dict[str, float]] = {}
    for row in rows:
        if row.get("game_id") is None or row.get("team_id") is None:
            continue
        key = (int(row["game_id"]), int(row["team_id"]))
        total = output.setdefault(key, {name: 0.0 for name in (
            "field_goals_made", "field_goals_attempted", "free_throws_made", "free_throws_attempted",
            "offensive_rebounds", "turnovers", "points", "assists",
        )})
        for name in total:
            total[name] += safe_float(row.get(name))
    for total in output.values():
        total["missed_shots"] = _missed_shots(total)
        total["pace"] = _pace(total)
    return output


def _team_feature(history: list[dict[str, Any]], key: str) -> float:
    return _avg([safe_float(row.get(key)) for row in _window(history, 10)])


def _feature_row(
    history: list[dict[str, Any]],
    *,
    game_date: str,
    position: str | None,
    is_home: bool,
    team_history: list[dict[str, Any]],
    opponent_allowed_history: list[dict[str, Any]],
) -> dict[str, float]:
    minutes = [safe_float(row.get("minutes")) for row in _window(history, 10)]
    last_date = str(history[-1].get("game_date") or "")[:10] if history else ""
    rest_days = 7.0
    if last_date:
        rest_days = float(max(0, min(14, (datetime.fromisoformat(game_date) - datetime.fromisoformat(last_date)).days)))
    guard, forward, center = _position_flags(position)
    three_made = sum(safe_float(row.get("three_pointers_made")) for row in history)
    three_attempts = sum(safe_float(row.get("three_pointers_attempted")) for row in history)
    fg_made = sum(safe_float(row.get("field_goals_made")) for row in history)
    fg_attempts = sum(safe_float(row.get("field_goals_attempted")) for row in history)
    ft_made = sum(safe_float(row.get("free_throws_made")) for row in history)
    ft_attempts = sum(safe_float(row.get("free_throws_attempted")) for row in history)
    two_made = max(0.0, fg_made - three_made)
    two_attempts = max(0.0, fg_attempts - three_attempts)
    values: dict[str, float] = {
        "history_games": float(len(history)), "rest_days": rest_days, "is_home": float(is_home),
        "position_guard": guard, "position_forward": forward, "position_center": center,
        "minutes_avg_3": _avg([safe_float(row.get("minutes")) for row in _window(history, 3)]),
        "minutes_avg_5": _avg([safe_float(row.get("minutes")) for row in _window(history, 5)]),
        "minutes_avg_10": _avg(minutes),
        "minutes_avg_season": _avg([safe_float(row.get("minutes")) for row in history]),
        "minutes_std_10": float(pstdev(minutes)) if len(minutes) > 1 else 0.0,
        "start_rate_3": _avg([float(bool(row.get("started"))) for row in _window(history, 3)]),
        "start_rate_5": _avg([float(bool(row.get("started"))) for row in _window(history, 5)]),
        "start_rate_10": _avg([float(bool(row.get("started"))) for row in _window(history, 10)]),
        "two_point_rate": _shrunk_rate(two_made, two_attempts, 0.49, 20.0),
        "three_point_rate": _shrunk_rate(three_made, three_attempts, 0.34, 25.0),
        "free_throw_rate": _shrunk_rate(ft_made, ft_attempts, 0.80, 15.0),
        "two_point_attempts_history": two_attempts,
        "three_point_attempts_history": three_attempts,
        "free_throw_attempts_history": ft_attempts,
        "team_fgm_avg_10": _team_feature(team_history, "field_goals_made"),
        "team_own_misses_avg_10": _team_feature(team_history, "missed_shots"),
        "team_pace_avg_10": _team_feature(team_history, "pace"),
        "opponent_fgm_allowed_avg_10": _team_feature(opponent_allowed_history, "field_goals_made"),
        "opponent_misses_avg_10": _team_feature(opponent_allowed_history, "missed_shots"),
        "opponent_pace_allowed_avg_10": _team_feature(opponent_allowed_history, "pace"),
        "minutes_regime": _regime(history, "minutes"),
        "fga_regime": _regime(history, "field_goals_attempted"),
        "three_pa_regime": _regime(history, "three_pointers_attempted"),
        "fta_regime": _regime(history, "free_throws_attempted"),
    }
    for prefix, key in (("fga", "field_goals_attempted"), ("three_pa", "three_pointers_attempted"), ("fta", "free_throws_attempted")):
        values[f"{prefix}_per_min_5"] = _per_minute(history, key, 5)
        values[f"{prefix}_per_min_10"] = _per_minute(history, key, 10)
        values[f"{prefix}_per_min_season"] = _per_minute(history, key, None)
    for prefix, key in (
        ("oreb", "offensive_rebounds"), ("dreb", "defensive_rebounds"), ("assists", "assists"),
        ("turnovers", "turnovers"), ("steals", "steals"), ("blocks", "blocks"),
    ):
        values[f"{prefix}_per_min_10"] = _per_minute(history, key, 10)
    return {column: float(values.get(column, 0.0)) for column in FEATURE_COLUMNS}


def _baseline(history: list[dict[str, Any]]) -> dict[str, float]:
    weights = ((None, 0.4), (10, 0.3), (5, 0.2), (3, 0.1))
    output: dict[str, float] = {}
    for key in (
        "minutes", "points", "rebounds", "assists", "three_pointers_made",
        *COUNT_TARGETS,
    ):
        output[key] = sum(_avg([safe_float(row.get(key)) for row in _window(history, size)]) * weight for size, weight in weights)
    for key in SHARE_TARGETS:
        history_key = f"_{key}"
        output[key] = sum(
            _avg([safe_float(row.get(history_key)) for row in _window(history, size)]) * weight
            for size, weight in weights
        )
    return output


def build_training_dataset() -> dict[str, Any]:
    with connect() as conn:
        logs = rows_to_dicts(
            conn.execute(
                """
                SELECT pgl.*,p.position_abbreviation,g.home_team_id,g.away_team_id
                FROM player_game_logs pgl
                JOIN players p ON p.id=pgl.player_id
                JOIN games g ON g.id=pgl.game_id
                WHERE pgl.game_date IS NOT NULL
                ORDER BY pgl.game_date,pgl.game_id,pgl.id
                """
            ).fetchall()
        )
    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in logs:
        by_date[str(row["game_date"])[:10]].append(row)
    player_history: dict[int, list[dict[str, Any]]] = defaultdict(list)
    team_history: dict[int, list[dict[str, Any]]] = defaultdict(list)
    allowed_history: dict[int, list[dict[str, Any]]] = defaultdict(list)
    examples: list[dict[str, Any]] = []
    for game_date in sorted(by_date):
        date_rows = by_date[game_date]
        totals = _team_totals(date_rows)
        for row in date_rows:
            if row.get("team_id") is None or row.get("opponent_team_id") is None:
                continue
            team_total = totals.get((int(row["game_id"]), int(row["team_id"])), {})
            opponent_total = totals.get((int(row["game_id"]), int(row["opponent_team_id"])), {})
            row["_offensive_rebound_share"] = min(
                1.0,
                safe_float(row.get("offensive_rebounds")) / max(1.0, safe_float(team_total.get("missed_shots"))),
            )
            row["_defensive_rebound_share"] = min(
                1.0,
                safe_float(row.get("defensive_rebounds")) / max(1.0, safe_float(opponent_total.get("missed_shots"))),
            )
            row["_assist_share"] = min(
                1.0,
                safe_float(row.get("assists")) / max(1.0, safe_float(team_total.get("field_goals_made"))),
            )
        for row in date_rows:
            history = player_history[int(row["player_id"])]
            if len(history) < MIN_PLAYER_HISTORY or row.get("team_id") is None or row.get("opponent_team_id") is None:
                continue
            team_id = int(row["team_id"])
            opponent_id = int(row["opponent_team_id"])
            team_total = totals.get((int(row["game_id"]), team_id), {})
            opponent_total = totals.get((int(row["game_id"]), opponent_id), {})
            own_misses = max(1.0, safe_float(team_total.get("missed_shots")))
            opponent_misses = max(1.0, safe_float(opponent_total.get("missed_shots")))
            team_fgm = max(1.0, safe_float(team_total.get("field_goals_made")))
            features = _feature_row(
                history,
                game_date=game_date,
                position=row.get("position_abbreviation"),
                is_home=team_id == int(row.get("home_team_id") or -1),
                team_history=team_history[team_id],
                opponent_allowed_history=allowed_history[opponent_id],
            )
            targets = {key: safe_float(row.get(key)) for key in COUNT_TARGETS}
            targets.update(
                {
                    "minutes": safe_float(row.get("minutes")),
                    "offensive_rebound_share": min(1.0, safe_float(row.get("offensive_rebounds")) / own_misses),
                    "defensive_rebound_share": min(1.0, safe_float(row.get("defensive_rebounds")) / opponent_misses),
                    "assist_share": min(1.0, safe_float(row.get("assists")) / team_fgm),
                    "points": safe_float(row.get("points")),
                    "rebounds": safe_float(row.get("rebounds")),
                    "assists": safe_float(row.get("assists")),
                    "three_pointers_made": safe_float(row.get("three_pointers_made")),
                }
            )
            examples.append(
                {
                    "game_date": game_date,
                    "game_id": int(row["game_id"]),
                    "player_id": int(row["player_id"]),
                    "features": features,
                    "targets": targets,
                    "baseline": _baseline(history),
                }
            )
        for row in date_rows:
            player_history[int(row["player_id"])].append(row)
        for (game_id, team_id), total in totals.items():
            team_rows = [row for row in date_rows if int(row.get("game_id") or -1) == game_id and int(row.get("team_id") or -1) == team_id]
            opponent_id = int(team_rows[0].get("opponent_team_id") or 0) if team_rows else 0
            team_history[team_id].append(total)
            if opponent_id:
                allowed_history[opponent_id].append(total)
    return {
        "rows": examples,
        "row_count": len(examples),
        "game_dates": sorted({row["game_date"] for row in examples}),
        "feature_columns": list(FEATURE_COLUMNS),
        "component_feature_columns": list(COMPONENT_FEATURE_COLUMNS),
        "feature_schema_hash": hashlib.sha256("|".join((*FEATURE_COLUMNS, "components", *COMPONENT_FEATURE_COLUMNS)).encode()).hexdigest(),
    }


def _matrix(rows: list[dict[str, Any]]) -> np.ndarray:
    return np.asarray([[row["features"][column] for column in FEATURE_COLUMNS] for row in rows], dtype=float)


def _target(rows: list[dict[str, Any]], key: str) -> np.ndarray:
    return np.asarray([row["targets"][key] for row in rows], dtype=float)


def _model(*, loss: str = "squared_error", quantile: float | None = None) -> HistGradientBoostingRegressor:
    kwargs: dict[str, Any] = {"loss": loss, "learning_rate": 0.055, "max_iter": 100, "max_leaf_nodes": 15, "min_samples_leaf": 18, "l2_regularization": 0.35, "random_state": RANDOM_SEED}
    if quantile is not None:
        kwargs["quantile"] = quantile
    return HistGradientBoostingRegressor(**kwargs)


def _residual_model() -> Any:
    return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), Ridge(alpha=25.0))


def _residual_target(rows: list[dict[str, Any]], key: str) -> np.ndarray:
    return np.asarray([row["targets"][key] - row["baseline"].get(key, 0.0) for row in rows], dtype=float)


def _baseline_values(rows: list[dict[str, Any]], key: str) -> np.ndarray:
    return np.asarray([row["baseline"].get(key, 0.0) for row in rows], dtype=float)


def _folds(rows: list[dict[str, Any]], blocks: int = 6) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    dates = sorted({row["game_date"] for row in rows})
    remaining = dates[MIN_TRAIN_DATES:]
    if not remaining:
        return []
    chunks = [list(chunk) for chunk in np.array_split(np.asarray(remaining, dtype=object), min(blocks, len(remaining))) if len(chunk)]
    output = []
    for chunk in chunks:
        start = str(chunk[0])
        training = [row for row in rows if row["game_date"] < start]
        testing = [row for row in rows if row["game_date"] in {str(value) for value in chunk}]
        if len(training) >= MIN_TRAIN_ROWS and testing:
            output.append((training, testing))
    return output


def _crossfit_minutes(rows: list[dict[str, Any]]) -> tuple[dict[tuple[int, int], float], list[dict[str, Any]]]:
    predictions: dict[tuple[int, int], float] = {}
    records: list[dict[str, Any]] = []
    for training, testing in _folds(rows):
        model = _residual_model().fit(_matrix(training), _residual_target(training, "minutes"))
        corrections = np.clip(model.predict(_matrix(testing)), -4.0, 4.0)
        values = np.maximum(0.0, _baseline_values(testing, "minutes") + LEARNED_COMPONENT_WEIGHT * corrections)
        for row, value in zip(testing, values, strict=True):
            key = (int(row["game_id"]), int(row["player_id"]))
            predictions[key] = float(value)
            records.append({"game_date": row["game_date"], "game_id": row["game_id"], "player_id": row["player_id"], "actual": row["targets"]["minutes"], "predicted": float(value), "baseline": row["baseline"]["minutes"]})
    return predictions, records


def _component_rows(rows: list[dict[str, Any]], minute_predictions: dict[tuple[int, int], float]) -> list[dict[str, Any]]:
    output = []
    for row in rows:
        key = (int(row["game_id"]), int(row["player_id"]))
        if key in minute_predictions:
            output.append({**row, "crossfit_predicted_minutes": minute_predictions[key]})
    return output


def _component_matrix(rows: list[dict[str, Any]], predicted_minutes: np.ndarray | None = None) -> np.ndarray:
    base = _matrix(rows)
    values = predicted_minutes if predicted_minutes is not None else np.asarray([row["crossfit_predicted_minutes"] for row in rows], dtype=float)
    return np.column_stack((base, values))


def _fit_components(rows: list[dict[str, Any]]) -> dict[str, Any]:
    x = _component_matrix(rows)
    models: dict[str, Any] = {}
    for target in MODEL_TARGETS:
        models[target] = _residual_model().fit(x, _residual_target(rows, target))
    return models


def _predict_components(models: dict[str, Any], rows: list[dict[str, Any]], minutes: np.ndarray) -> dict[str, np.ndarray]:
    x = _component_matrix(rows, minutes)
    output = {
        target: np.maximum(
            0.0,
            _baseline_values(rows, target) + LEARNED_COMPONENT_WEIGHT * np.clip(models[target].predict(x), -6.0, 6.0),
        )
        for target in COUNT_TARGETS
    }
    output.update(
        {
            target: np.clip(
                _baseline_values(rows, target) + LEARNED_COMPONENT_WEIGHT * np.clip(models[target].predict(x), -0.2, 0.2),
                0.0,
                1.0,
            )
            for target in SHARE_TARGETS
        }
    )
    return output


def _derived_means(row: dict[str, Any], components: dict[str, float]) -> dict[str, float]:
    features = row["features"]
    fga = max(0.0, components["field_goals_attempted"])
    three_pa = min(fga, max(0.0, components["three_pointers_attempted"]))
    two_pa = max(0.0, fga - three_pa)
    fta = max(0.0, components["free_throws_attempted"])
    threes = three_pa * features["three_point_rate"]
    points = 2.0 * two_pa * features["two_point_rate"] + 3.0 * threes + fta * features["free_throw_rate"]
    offensive_rebounds = features["team_own_misses_avg_10"] * components["offensive_rebound_share"]
    defensive_rebounds = features["opponent_misses_avg_10"] * components["defensive_rebound_share"]
    rebounds = max(0.0, offensive_rebounds + defensive_rebounds)
    assists = max(0.0, features["team_fgm_avg_10"] * components["assist_share"])
    return {
        "points": points, "rebounds": rebounds, "assists": assists, "three_pointers_made": threes,
        "turnovers": components["turnovers"], "steals": components["steals"], "blocks": components["blocks"],
        "field_goals_attempted": fga, "three_pointers_attempted": three_pa, "free_throws_attempted": fta,
        "offensive_rebounds": offensive_rebounds, "defensive_rebounds": defensive_rebounds,
    }


def _mae(rows: list[dict[str, Any]], actual_key: str, predicted_key: str) -> float | None:
    values = [abs(float(row[actual_key]) - float(row[predicted_key])) for row in rows if row.get(actual_key) is not None and row.get(predicted_key) is not None]
    return round(mean(values), 6) if values else None


def _walk_forward(rows: list[dict[str, Any]], minute_oof: dict[tuple[int, int], float]) -> dict[str, Any]:
    component_training = _component_rows(rows, minute_oof)
    predictions: list[dict[str, Any]] = []
    for training, testing in _folds(rows):
        train_components = [row for row in component_training if row["game_date"] < testing[0]["game_date"]]
        if len(train_components) < MIN_TRAIN_ROWS:
            continue
        minutes_model = _residual_model().fit(_matrix(training), _residual_target(training, "minutes"))
        minute_corrections = np.clip(minutes_model.predict(_matrix(testing)), -4.0, 4.0)
        test_minutes = np.maximum(0.0, _baseline_values(testing, "minutes") + LEARNED_COMPONENT_WEIGHT * minute_corrections)
        components = _predict_components(_fit_components(train_components), testing, test_minutes)
        for index, row in enumerate(testing):
            component_values = {key: float(value[index]) for key, value in components.items()}
            learned = _derived_means(row, component_values)
            derived = {
                target: row["baseline"][target] + LEARNED_COMPONENT_WEIGHT * (learned[target] - row["baseline"][target])
                for target in ("points", "rebounds", "assists", "three_pointers_made")
            }
            predictions.append(
                {
                    "game_date": row["game_date"], "game_id": row["game_id"], "player_id": row["player_id"],
                    "actual_minutes": row["targets"]["minutes"], "predicted_minutes": float(test_minutes[index]),
                    "baseline_minutes": row["baseline"]["minutes"], "actual": row["targets"],
                    "predicted": derived, "baseline": row["baseline"], "components": component_values,
                }
            )
    targets = ("points", "rebounds", "assists", "three_pointers_made")
    metrics = {
        target: {
            "v5_mae": _mae(
                [{"actual": row["actual"][target], "predicted": row["predicted"][target]} for row in predictions],
                "actual", "predicted",
            ),
            "rolling_baseline_mae": _mae(
                [{"actual": row["actual"][target], "predicted": row["baseline"][target]} for row in predictions],
                "actual", "predicted",
            ),
        }
        for target in targets
    }
    minute_rows = [{"actual": row["actual_minutes"], "predicted": row["predicted_minutes"], "baseline": row["baseline_minutes"]} for row in predictions]
    metrics["minutes"] = {"v5_mae": _mae(minute_rows, "actual", "predicted"), "rolling_baseline_mae": _mae(minute_rows, "actual", "baseline")}
    residuals = []
    for row in predictions:
        residuals.append(
            {
                "game_date": row["game_date"], "game_id": row["game_id"],
                "minutes": row["actual_minutes"] - row["predicted_minutes"],
                **{target: row["actual"][target] - row["predicted"][target] for target in targets},
            }
        )
    by_game: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in residuals:
        by_game[int(row["game_id"])].append(row)
    game_factors = []
    for game_id, selected in by_game.items():
        game_factors.append(
            {
                "game_id": game_id,
                "minutes_shift": max(-0.15, min(0.15, mean(row["minutes"] for row in selected) / 30.0)),
                "opportunity_shift": max(-0.12, min(0.12, mean((row["points"] + row["rebounds"] + row["assists"]) for row in selected) / 40.0)),
            }
        )
    return {
        "prediction_count": len(predictions),
        "heldout_game_dates": sorted({row["game_date"] for row in predictions}),
        "heldout_game_date_count": len({row["game_date"] for row in predictions}),
        "metrics": metrics,
        "residuals": residuals,
        "game_factors": game_factors,
    }


def _artifact_dir() -> Path:
    path = Path(os.getenv("MODEL_ARTIFACT_DIR", str(get_settings().db_path.parent / "models")))
    path.mkdir(parents=True, exist_ok=True)
    return path


def rebuild_v5(*, dry_run: bool = True) -> dict[str, Any]:
    dataset = build_training_dataset()
    if dataset["row_count"] < MIN_TRAIN_ROWS:
        return {"status": "insufficient_data", "dry_run": dry_run, "model_version": MODEL_VERSION, "row_count": dataset["row_count"], "game_dates": dataset["game_dates"], "warnings": [f"At least {MIN_TRAIN_ROWS} as-of player-game rows are required."]}
    minute_oof, minute_records = _crossfit_minutes(dataset["rows"])
    validation = _walk_forward(dataset["rows"], minute_oof)
    validation["crossfit_minutes"] = {
        "count": len(minute_records),
        "mae": _mae(minute_records, "actual", "predicted"),
        "rolling_baseline_mae": _mae(minute_records, "actual", "baseline"),
    }
    warnings = []
    if validation["heldout_game_date_count"] < 20:
        warnings.append("Fewer than 20 held-out game dates are available; v5 remains shadow-only.")
    summary = {
        "status": "validated" if validation["prediction_count"] else "insufficient_data",
        "dry_run": dry_run, "model_version": MODEL_VERSION, "feature_set_version": FEATURE_SET_VERSION,
        "row_count": dataset["row_count"], "game_date_count": len(dataset["game_dates"]),
        "trained_through": dataset["game_dates"][-1] if dataset["game_dates"] else None,
        "feature_schema_hash": dataset["feature_schema_hash"], "validation": validation, "warnings": warnings,
    }
    if dry_run or not validation["prediction_count"]:
        return summary
    component_rows = _component_rows(dataset["rows"], minute_oof)
    minutes_model = _residual_model().fit(_matrix(dataset["rows"]), _residual_target(dataset["rows"], "minutes"))
    quantiles = {
        label: _model(loss="quantile", quantile=value).fit(_matrix(dataset["rows"]), _residual_target(dataset["rows"], "minutes"))
        for label, value in (("q10", 0.1), ("q50", 0.5), ("q90", 0.9))
    }
    components = _fit_components(component_rows)
    with connect() as conn:
        run_id = int(
            conn.execute(
                """
                INSERT INTO model_training_runs(
                  model_version,feature_set_version,status,random_seed,trained_through,row_count,
                  game_date_count,heldout_game_date_count,feature_schema_hash,metrics_json,warnings_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (MODEL_VERSION, FEATURE_SET_VERSION, "training", RANDOM_SEED, summary["trained_through"],
                 dataset["row_count"], len(dataset["game_dates"]), validation["heldout_game_date_count"],
                 dataset["feature_schema_hash"], json_dumps(validation), json_dumps(warnings)),
            ).lastrowid
        )
    artifact = {
        "model_version": MODEL_VERSION, "feature_set_version": FEATURE_SET_VERSION,
        "feature_columns": list(FEATURE_COLUMNS), "component_feature_columns": list(COMPONENT_FEATURE_COLUMNS),
        "feature_schema_hash": dataset["feature_schema_hash"], "trained_through": summary["trained_through"],
        "minutes_model": minutes_model, "minutes_quantiles": quantiles, "component_models": components,
        "residuals": validation["residuals"], "game_factors": validation["game_factors"],
        "validation": validation, "random_seed": RANDOM_SEED,
        "learned_component_weight": LEARNED_COMPONENT_WEIGHT,
    }
    artifact_path = _artifact_dir() / f"{MODEL_VERSION}-run-{run_id}.joblib"
    joblib.dump(artifact, artifact_path)
    digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
    with connect() as conn:
        conn.execute("UPDATE model_training_runs SET status='success',artifact_path=?,artifact_sha256=?,finished_at=CURRENT_TIMESTAMP WHERE id=?", (str(artifact_path), digest, run_id))
    return {**summary, "training_run_id": run_id, "artifact_path": str(artifact_path), "artifact_sha256": digest}


def latest_training_run() -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM model_training_runs WHERE model_version=? AND status='success' ORDER BY id DESC LIMIT 1", (MODEL_VERSION,)).fetchone())


def _load_artifact() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    run = latest_training_run()
    if not run or not run.get("artifact_path"):
        return None, run
    path = Path(str(run["artifact_path"]))
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != run.get("artifact_sha256"):
        return None, run
    return joblib.load(path), run


def _team_history(team_id: int | None, *, allowed: bool, as_of: str | None) -> list[dict[str, Any]]:
    if not team_id:
        return []
    column = "opponent_team_id" if allowed else "team_id"
    params: list[Any] = [team_id]
    cutoff = "AND game_date < ?" if as_of else ""
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT game_id,SUM(field_goals_made) AS field_goals_made,
                  SUM(field_goals_attempted) AS field_goals_attempted,
                  SUM(free_throws_made) AS free_throws_made,SUM(free_throws_attempted) AS free_throws_attempted,
                  SUM(offensive_rebounds) AS offensive_rebounds,SUM(turnovers) AS turnovers
                FROM player_game_logs WHERE {column}=? {cutoff}
                GROUP BY game_id ORDER BY MAX(game_date) DESC LIMIT 20
                """,
                params,
            ).fetchall()
        )
    for row in rows:
        row["missed_shots"] = _missed_shots(row)
        row["pace"] = _pace(row)
    return list(reversed(rows))


def _current_feature_row(snapshot: dict[str, Any], context: dict[str, Any]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    cutoff = (context.get("projection_provenance") or {}).get("feature_cutoff")
    provenance = match_provenance(int(snapshot["player_id"]))
    stats_player_id = int(provenance.get("stats_player_id") or snapshot["player_id"])
    history = list(reversed(player_logs(stats_player_id, limit=80, as_of=cutoff)))
    if len(history) < MIN_PLAYER_HISTORY:
        return None, history
    latest = history[-1]
    role = (context.get("role_matchup_context") or {}).get("player_role") or {}
    position = ((role.get("position") or {}).get("abbreviation") if isinstance(role, dict) else None)
    opponent = (context.get("role_matchup_context") or {}).get("opponent") or {}
    features = _feature_row(
        history,
        game_date=str(cutoff or datetime.now(timezone.utc).isoformat())[:10],
        position=position,
        is_home=(context.get("game_context") or {}).get("home_away") == "home",
        team_history=_team_history(int(latest.get("team_id") or 0), allowed=False, as_of=cutoff),
        opponent_allowed_history=_team_history(int(opponent.get("id") or 0), allowed=True, as_of=cutoff),
    )
    return {"features": features, "stats_player_id": stats_player_id, "history": history}, history


def _draw_stat(prop_type: str, draws: dict[str, np.ndarray]) -> np.ndarray:
    key = prop_type_to_stat_key(prop_type)
    if key == "pra":
        return draws["points"] + draws["rebounds"] + draws["assists"]
    if key == "pr":
        return draws["points"] + draws["rebounds"]
    if key == "pa":
        return draws["points"] + draws["assists"]
    if key == "ra":
        return draws["rebounds"] + draws["assists"]
    if key == "stocks":
        return draws["steals"] + draws["blocks"]
    if key == "fantasy_points":
        return draws["points"] + 1.2 * draws["rebounds"] + 1.5 * draws["assists"] + 3 * (draws["steals"] + draws["blocks"]) - draws["turnovers"]
    mapping = {"three_pointers_made": "three_pointers_made"}
    return draws.get(mapping.get(key, key), np.zeros(SIMULATION_DRAWS))


def project_v5_shadow(snapshot: dict[str, Any], context: dict[str, Any]) -> dict[str, Any] | None:
    artifact, run = _load_artifact()
    if not artifact or not run:
        return None
    current, history = _current_feature_row(snapshot, context)
    if not current:
        return None
    baseline = _baseline(history)
    row = {"features": current["features"], "baseline": baseline}
    x = _matrix([row])
    learned_weight = float(artifact.get("learned_component_weight") or LEARNED_COMPONENT_WEIGHT)
    minutes_correction = max(-4.0, min(4.0, float(artifact["minutes_model"].predict(x)[0])))
    minutes_mean = max(0.0, baseline["minutes"] + learned_weight * minutes_correction)
    minute_bounds = sorted(
        max(0.0, min(48.0, baseline["minutes"] + learned_weight * float(model.predict(x)[0])))
        for model in artifact["minutes_quantiles"].values()
    )
    component_arrays = _predict_components(artifact["component_models"], [row], np.asarray([minutes_mean]))
    components = {key: float(value[0]) for key, value in component_arrays.items()}
    learned_means = _derived_means(row, components)
    derived = {
        target: baseline[target] + learned_weight * (learned_means[target] - baseline[target])
        for target in ("points", "rebounds", "assists", "three_pointers_made")
    }
    cutoff = str((context.get("projection_provenance") or {}).get("feature_cutoff") or "")
    game_seed = int(hashlib.sha256(f"{snapshot.get('game_id')}:{cutoff}:{run['id']}".encode()).hexdigest()[:16], 16)
    player_seed = int(hashlib.sha256(f"{snapshot.get('game_id')}:{snapshot.get('player_id')}:{cutoff}:{run['id']}".encode()).hexdigest()[:16], 16)
    game_rng = np.random.default_rng(game_seed)
    player_rng = np.random.default_rng(player_seed)
    game_factors = artifact.get("game_factors") or [{"minutes_shift": 0.0, "opportunity_shift": 0.0}]
    residuals = artifact.get("residuals") or [{"minutes": 0.0, "points": 0.0, "rebounds": 0.0, "assists": 0.0, "three_pointers_made": 0.0}]
    game_indexes = game_rng.integers(0, len(game_factors), size=SIMULATION_DRAWS)
    residual_indexes = player_rng.integers(0, len(residuals), size=SIMULATION_DRAWS)
    game_minutes = np.asarray([safe_float(game_factors[index].get("minutes_shift")) for index in game_indexes])
    game_opportunity = np.asarray([safe_float(game_factors[index].get("opportunity_shift")) for index in game_indexes])
    minute_residual = np.asarray([safe_float(residuals[index].get("minutes")) for index in residual_indexes])
    minutes = np.clip(minutes_mean * (1.0 + game_minutes) + 0.5 * minute_residual, 0.0, 48.0)
    minutes_ratio = np.clip(minutes / max(minutes_mean, 1.0), 0.45, 1.45)
    opportunity_factor = np.clip((1.0 + game_opportunity) * minutes_ratio, 0.55, 1.5)
    fga = np.maximum(0, player_rng.poisson(np.maximum(0.05, components["field_goals_attempted"] * opportunity_factor)))
    three_pa = np.minimum(fga, player_rng.poisson(np.maximum(0.02, components["three_pointers_attempted"] * opportunity_factor)))
    fta = np.maximum(0, player_rng.poisson(np.maximum(0.02, components["free_throws_attempted"] * opportunity_factor)))
    two_pa = np.maximum(0, fga - three_pa)
    features = current["features"]
    two_rate = player_rng.beta(features["two_point_rate"] * 20 + 1, (1 - features["two_point_rate"]) * 20 + 1, SIMULATION_DRAWS)
    three_rate = player_rng.beta(features["three_point_rate"] * 25 + 1, (1 - features["three_point_rate"]) * 25 + 1, SIMULATION_DRAWS)
    ft_rate = player_rng.beta(features["free_throw_rate"] * 15 + 1, (1 - features["free_throw_rate"]) * 15 + 1, SIMULATION_DRAWS)
    two_made = player_rng.binomial(two_pa.astype(int), two_rate)
    threes = player_rng.binomial(three_pa.astype(int), three_rate)
    free_throws = player_rng.binomial(fta.astype(int), ft_rate)
    points = 2 * two_made + 3 * threes + free_throws
    rebound_residual = np.asarray([safe_float(residuals[index].get("rebounds")) for index in residual_indexes])
    assist_residual = np.asarray([safe_float(residuals[index].get("assists")) for index in residual_indexes])
    rebounds = np.maximum(0.0, derived["rebounds"] * opportunity_factor + 0.5 * rebound_residual)
    assists = np.maximum(0.0, derived["assists"] * opportunity_factor + 0.5 * assist_residual)
    turnovers = np.maximum(0, player_rng.poisson(np.maximum(0.01, components["turnovers"] * opportunity_factor)))
    steals = np.maximum(0, player_rng.poisson(np.maximum(0.01, components["steals"] * opportunity_factor)))
    blocks = np.maximum(0, player_rng.poisson(np.maximum(0.01, components["blocks"] * opportunity_factor)))
    draws = {"points": points.astype(float), "rebounds": rebounds, "assists": assists, "three_pointers_made": threes.astype(float), "turnovers": turnovers.astype(float), "steals": steals.astype(float), "blocks": blocks.astype(float)}
    selected = _draw_stat(str(snapshot["prop_type"]), draws)
    line = float(snapshot["line_value"])
    push = float(np.mean(np.isclose(selected, line))) if float(line).is_integer() else 0.0
    non_push = max(1, int(np.sum(~np.isclose(selected, line))))
    conditional_more = (float(np.sum(selected > line)) + 5.0) / (non_push + 10.0)
    probability_more = (1.0 - push) * conditional_more
    probability_less = max(0.0, 1.0 - push - probability_more)
    market_more, market_less = no_vig_probabilities(snapshot.get("over_price"), snapshot.get("under_price"))
    availability = context.get("availability") or {}
    role = context.get("role_matchup_context") or {}
    game = context.get("game_context") or {}
    reliability = reliability_from_uncertainty(
        sample_count=len(history), minutes_confidence=max(0.0, 100.0 - (minute_bounds[2] - minute_bounds[0]) * 7.0),
        uncertainty_scale=max(1.0, float(np.std(selected)) / max(math.sqrt(max(float(np.mean(selected)), 1.0)), 1.0)),
        availability_freshness=availability.get("freshness_status"),
        context_complete=game.get("spread") is not None and game.get("total") is not None,
        role_matchup_available=role.get("rating") in {"favorable", "neutral", "tough"},
        identity_verified=bool(match_provenance(int(snapshot["player_id"])).get("verified")),
    )
    decision = market_edge_decision(
        probability_more=probability_more, probability_less=probability_less,
        market_probability_more=market_more, market_probability_less=market_less,
        reliability=reliability, noisy_market=prop_type_to_stat_key(str(snapshot["prop_type"])) in {"three_pointers_made", "pra", "pr", "pa", "ra", "fantasy_points"},
    )
    return {
        "model_version": MODEL_VERSION, "training_run_id": int(run["id"]), "shadow_only": True,
        "projected_mean": round(float(np.mean(selected)), 6), "projected_median": round(float(np.median(selected)), 6),
        "lower_bound": round(float(np.quantile(selected, 0.1)), 6), "upper_bound": round(float(np.quantile(selected, 0.9)), 6),
        "probability_more": round(probability_more, 6), "probability_less": round(probability_less, 6), "probability_push": round(push, 6),
        "market_probability_more": market_more, "market_probability_less": market_less,
        "model_market_edge": decision.model_market_edge, "side": decision.side, "label": decision.label,
        "confidence": reliability.score, "reliability": {"score": reliability.score, "label": reliability.label, "factors": reliability.factors, "warnings": reliability.warnings},
        "market_decision": decision.as_dict(),
        "minutes_projection": {"mean": round(minutes_mean, 6), "q10": round(minute_bounds[0], 6), "q50": round(minute_bounds[1], 6), "q90": round(minute_bounds[2], 6), "cross_fitted_training": True},
        "opportunity_components": {key: round(value, 6) for key, value in {**components, **derived}.items()},
        "distribution": {"draws": SIMULATION_DRAWS, "mean": round(float(np.mean(selected)), 6), "stdev": round(float(np.std(selected)), 6), "game_seed": game_seed, "player_seed": player_seed, "shared_game_factors": True, "oof_residual_source": True},
        "feature_snapshot": {"stats_player_id": current["stats_player_id"], "features": features},
        "as_of_time": cutoff or None, "feature_set_version": FEATURE_SET_VERSION,
        "warnings": ["v5 is shadow-only and cannot affect production picks."],
    }


def store_v5_shadow(prop_snapshot_id: int, result: dict[str, Any] | None, *, conn: Any | None = None) -> None:
    if result is None:
        return
    owns = conn is None
    db = conn or connect()
    try:
        db.execute(
            """
            INSERT INTO shadow_projection_snapshots(
              prop_snapshot_id,model_version,training_run_id,projected_mean,projected_median,
              lower_bound,upper_bound,probability_more,probability_less,probability_push,
              market_probability_more,market_probability_less,model_market_edge,confidence,label,side,
              distribution_json,feature_snapshot_json,evidence_json,as_of_time,feature_set_version
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                prop_snapshot_id,MODEL_VERSION,result.get("training_run_id"),result["projected_mean"],result["projected_median"],
                result["lower_bound"],result["upper_bound"],result["probability_more"],result["probability_less"],result["probability_push"],
                result.get("market_probability_more"),result.get("market_probability_less"),result.get("model_market_edge"),result.get("confidence"),result.get("label"),result.get("side"),
                json_dumps(result.get("distribution") or {}),json_dumps(result.get("feature_snapshot") or {}),json_dumps(result),result.get("as_of_time"),FEATURE_SET_VERSION,
            ),
        )
        if owns:
            db.commit()
    finally:
        if owns:
            db.close()
