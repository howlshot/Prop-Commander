"""Odds-free walk-forward backtest for the per-minute rate projection.

Error in a single-stat projection decomposes exactly into two terms::

    projected - actual = (proj_minutes - actual_minutes) * proj_rate
                       + actual_minutes * (proj_rate - actual_rate)

On the graded sample the second term carries roughly three quarters of the total,
so the per-minute rate is where projection error concentrates. Crucially, rate
accuracy can be measured from ESPN box scores alone: it needs no sportsbook line,
no price, and no API credits. That makes this the one part of the model that stays
testable while the odds source is unavailable, and on a far larger sample than the
odds-linked one (thousands of rows across dozens of game dates rather than a few
hundred across a handful).

Every method sees only games strictly before the target game's date. The harness
also reports an oracle that is given the player's true full-season rate, which
bounds how much of the error is estimable at all rather than irreducible
game-to-game randomness.
"""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Any, Callable

from ..db import connect

# Per-minute rates are strongly player-specific, so windows are expressed over the
# player's own history rather than pooled across the league.
BACKTEST_STATS: dict[str, str] = {
    "points": "points",
    "rebounds": "rebounds",
    "assists": "assists",
    "threes": "three_pointers_made",
}

# The estimator production v3 uses. season/last10/last5/last3 overlap, so a recent
# game is counted in all four windows; see `window_weight_profile` for the effect.
V3_STACKED_WINDOWS: tuple[tuple[int | None, float], ...] = (
    (None, 0.35),
    (10, 0.35),
    (5, 0.20),
    (3, 0.10),
)

BASELINE_METHOD = "v3_stacked_windows"
DEFAULT_MIN_PRIOR_GAMES = 8
DEFAULT_BOOTSTRAP_SAMPLES = 2000
BOOTSTRAP_SEED = 20260729

RateMethod = Callable[[list[dict[str, Any]], str, float], float | None]


def _minutes(rows: list[dict[str, Any]]) -> float:
    return sum(float(row["minutes"] or 0) for row in rows)


def _total(rows: list[dict[str, Any]], column: str) -> float:
    return sum(float(row[column] or 0) for row in rows)


def _simple_rate(rows: list[dict[str, Any]], column: str) -> float | None:
    minutes = _minutes(rows)
    return _total(rows, column) / minutes if minutes > 0 else None


def stacked_window_rate(history: list[dict[str, Any]], column: str, _prior: float) -> float | None:
    """Production v3: minute-weighted rates over four overlapping windows."""
    numerator = denominator = 0.0
    for size, weight in V3_STACKED_WINDOWS:
        window = history[:size] if size else history
        rate = _simple_rate(window, column)
        if rate is None:
            continue
        numerator += weight * rate
        denominator += weight
    return numerator / denominator if denominator > 0 else None


def season_to_date_rate(history: list[dict[str, Any]], column: str, _prior: float) -> float | None:
    """Every prior game, weighted by the minutes actually played in it."""
    return _simple_rate(history, column)


def _ewma_rate(history: list[dict[str, Any]], column: str, half_life: float) -> float | None:
    numerator = denominator = 0.0
    for index, row in enumerate(history):
        weight = 0.5 ** (index / half_life)
        numerator += weight * float(row[column] or 0)
        denominator += weight * float(row["minutes"] or 0)
    return numerator / denominator if denominator > 0 else None


def ewma_rate_8(history: list[dict[str, Any]], column: str, _prior: float) -> float | None:
    return _ewma_rate(history, column, 8.0)


def ewma_rate_15(history: list[dict[str, Any]], column: str, _prior: float) -> float | None:
    return _ewma_rate(history, column, 15.0)


def _shrink_to_prior(history: list[dict[str, Any]], column: str, prior: float, k_minutes: float) -> float | None:
    minutes = _minutes(history)
    if minutes <= 0:
        return prior
    own = _total(history, column) / minutes
    weight = minutes / (minutes + k_minutes)
    return weight * own + (1.0 - weight) * prior


def eb_shrink_200(history: list[dict[str, Any]], column: str, prior: float) -> float | None:
    """Empirical-Bayes shrinkage toward the league rate. Included because it is the
    obvious thing to try for noisy small samples, and because it measurably hurts:
    per-minute production is player-specific enough that pulling a high-usage
    player toward the league mean costs more than the variance it saves."""
    return _shrink_to_prior(history, column, prior, 200.0)


def eb_shrink_400(history: list[dict[str, Any]], column: str, prior: float) -> float | None:
    return _shrink_to_prior(history, column, prior, 400.0)


RATE_METHODS: dict[str, RateMethod] = {
    BASELINE_METHOD: stacked_window_rate,
    "season_to_date": season_to_date_rate,
    "ewma_half_life_8": ewma_rate_8,
    "ewma_half_life_15": ewma_rate_15,
    "eb_shrink_league_k200": eb_shrink_200,
    "eb_shrink_league_k400": eb_shrink_400,
}

METHOD_LABELS: dict[str, str] = {
    BASELINE_METHOD: "v3 stacked windows (production)",
    "season_to_date": "Season to date, minute weighted",
    "ewma_half_life_8": "Exponential decay, 8-game half life",
    "ewma_half_life_15": "Exponential decay, 15-game half life",
    "eb_shrink_league_k200": "Shrink to league rate (k=200 min)",
    "eb_shrink_league_k400": "Shrink to league rate (k=400 min)",
}


def window_weight_profile(game_count: int) -> dict[str, Any]:
    """Effective per-game weighting of the stacked-window estimator.

    Because the windows nest, a 40-game history does not behave like 40 games of
    evidence. This reports the share of weight landing on the most recent games and
    the Kish effective sample size, which is the concrete reason the estimator is
    noisier than the data it is given.
    """
    if game_count <= 0:
        return {"game_count": 0, "effective_sample_size": 0.0}
    weights: list[float] = []
    for position in range(1, game_count + 1):
        weight = V3_STACKED_WINDOWS[0][1] / game_count
        for size, share in V3_STACKED_WINDOWS[1:]:
            if size is not None and position <= size:
                weight += share / min(size, game_count)
        weights.append(weight)
    total = sum(weights)
    squared = sum(weight * weight for weight in weights)
    return {
        "game_count": game_count,
        "last_3_weight_share": round(sum(weights[:3]) / total, 6) if total else 0.0,
        "last_5_weight_share": round(sum(weights[:5]) / total, 6) if total else 0.0,
        "last_10_weight_share": round(sum(weights[:10]) / total, 6) if total else 0.0,
        "effective_sample_size": round(total * total / squared, 4) if squared else 0.0,
    }


def _player_histories() -> dict[int, list[dict[str, Any]]]:
    columns = ",".join(sorted(set(BACKTEST_STATS.values())))
    histories: dict[int, list[dict[str, Any]]] = defaultdict(list)
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT player_id, game_date, minutes, {columns}
            FROM player_game_logs
            WHERE minutes > 0 AND game_date IS NOT NULL
            ORDER BY player_id, game_date, id
            """
        ).fetchall()
    for row in rows:
        histories[int(row["player_id"])].append({key: row[key] for key in row.keys()})
    return histories


def _league_priors(histories: dict[int, list[dict[str, Any]]]) -> dict[str, dict[str, float]]:
    """League per-minute rate as of each date, using only strictly earlier games."""
    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rows in histories.values():
        for row in rows:
            by_date[str(row["game_date"])].append(row)
    running: dict[str, list[float]] = {column: [0.0, 0.0] for column in BACKTEST_STATS.values()}
    priors: dict[str, dict[str, float]] = {}
    for date in sorted(by_date):
        priors[date] = {
            column: (totals[0] / totals[1] if totals[1] > 0 else 0.0)
            for column, totals in running.items()
        }
        for row in by_date[date]:
            for column in BACKTEST_STATS.values():
                running[column][0] += float(row[column] or 0)
                running[column][1] += float(row["minutes"] or 0)
    return priors


def _oracle_rate(rows: list[dict[str, Any]], column: str, exclude_index: int) -> float | None:
    """The player's own full-season rate, leaving out the target game.

    This uses future games and is therefore unattainable by any real model. It
    exists purely to bound how much of the error is estimable.
    """
    sample = [row for index, row in enumerate(rows) if index != exclude_index]
    return _simple_rate(sample, column)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _bootstrap_delta_ci(
    per_date: dict[str, dict[str, list[float]]],
    method: str,
    samples: int,
    seed: int,
) -> dict[str, Any]:
    """Resample whole game dates, not rows.

    Props from one slate share injuries, blowouts, and pace, so treating rows as
    independent would understate the interval badly.
    """
    dates = sorted(per_date)
    if len(dates) < 3:
        return {"low": None, "high": None, "excludes_zero": False, "samples": 0}
    rng = random.Random(seed)

    def delta(chosen: list[str]) -> float | None:
        base = [error for date in chosen for error in per_date[date][BASELINE_METHOD]]
        candidate = [error for date in chosen for error in per_date[date][method]]
        if not base or not candidate:
            return None
        base_mae = sum(base) / len(base)
        if base_mae <= 0:
            return None
        return 100.0 * ((sum(candidate) / len(candidate)) - base_mae) / base_mae

    draws = [
        value
        for _ in range(samples)
        if (value := delta([rng.choice(dates) for _ in dates])) is not None
    ]
    if not draws:
        return {"low": None, "high": None, "excludes_zero": False, "samples": 0}
    draws.sort()
    low = draws[int(0.025 * len(draws))]
    high = draws[min(len(draws) - 1, int(0.975 * len(draws)))]
    return {
        "low": round(low, 4),
        "high": round(high, 4),
        "excludes_zero": bool(high < 0 or low > 0),
        "samples": len(draws),
    }


def rate_backtest(
    *,
    min_prior_games: int = DEFAULT_MIN_PRIOR_GAMES,
    bootstrap_samples: int = DEFAULT_BOOTSTRAP_SAMPLES,
    methods: list[str] | None = None,
) -> dict[str, Any]:
    """Walk-forward comparison of per-minute rate estimators on stored ESPN logs."""
    histories = _player_histories()
    priors = _league_priors(histories)
    selected = [name for name in (methods or list(RATE_METHODS)) if name in RATE_METHODS]
    if BASELINE_METHOD not in selected:
        selected.insert(0, BASELINE_METHOD)

    errors: dict[str, dict[str, list[float]]] = {
        name: {stat: [] for stat in BACKTEST_STATS} for name in selected
    }
    oracle_errors: dict[str, list[float]] = {stat: [] for stat in BACKTEST_STATS}
    per_date: dict[str, dict[str, list[float]]] = defaultdict(lambda: {name: [] for name in selected})
    row_count = 0
    players: set[int] = set()
    dates: set[str] = set()

    for player_id, rows in histories.items():
        for index, target in enumerate(rows):
            if index < min_prior_games:
                continue
            history = list(reversed(rows[:index]))  # most recent first
            actual_minutes = float(target["minutes"] or 0)
            if actual_minutes <= 0:
                continue
            date = str(target["game_date"])
            prior = priors.get(date, {})
            row_count += 1
            players.add(player_id)
            dates.add(date)
            for stat, column in BACKTEST_STATS.items():
                actual = float(target[column] or 0)
                for name in selected:
                    rate = RATE_METHODS[name](history, column, float(prior.get(column, 0.0)))
                    if rate is None:
                        continue
                    error = abs(rate * actual_minutes - actual)
                    errors[name][stat].append(error)
                    per_date[date][name].append(error)
                oracle = _oracle_rate(rows, column, index)
                if oracle is not None:
                    oracle_errors[stat].append(abs(oracle * actual_minutes - actual))

    def summarise(name: str) -> dict[str, Any]:
        by_stat = {stat: _mean(values) for stat, values in errors[name].items()}
        pooled = [error for values in errors[name].values() for error in values]
        return {
            "method": name,
            "label": METHOD_LABELS.get(name, name),
            "is_baseline": name == BASELINE_METHOD,
            "by_stat": {stat: round(value, 6) if value is not None else None for stat, value in by_stat.items()},
            "mae": round(_mean(pooled), 6) if pooled else None,
            "sample": len(pooled),
        }

    summaries = {name: summarise(name) for name in selected}
    baseline_mae = summaries[BASELINE_METHOD]["mae"]

    results = []
    for name in selected:
        summary = dict(summaries[name])
        if name != BASELINE_METHOD and baseline_mae and summary["mae"] is not None:
            summary["delta_percent"] = round(100.0 * (summary["mae"] - baseline_mae) / baseline_mae, 4)
            summary["confidence_interval"] = _bootstrap_delta_ci(
                per_date, name, bootstrap_samples, BOOTSTRAP_SEED
            )
            summary["dates_improved"] = sum(
                1
                for date, blocks in per_date.items()
                if blocks[name]
                and blocks[BASELINE_METHOD]
                and (sum(blocks[name]) / len(blocks[name])) < (sum(blocks[BASELINE_METHOD]) / len(blocks[BASELINE_METHOD]))
            )
        else:
            summary["delta_percent"] = 0.0 if name == BASELINE_METHOD else None
            summary["confidence_interval"] = None
            summary["dates_improved"] = None
        results.append(summary)
    results.sort(key=lambda row: (row["mae"] if row["mae"] is not None else float("inf")))

    oracle_pooled = [error for values in oracle_errors.values() for error in values]
    oracle_mae = _mean(oracle_pooled)
    estimable_share = (
        round((baseline_mae - oracle_mae) / baseline_mae, 6)
        if baseline_mae and oracle_mae is not None and baseline_mae > 0
        else None
    )
    ceiling = {
        "oracle_mae": round(oracle_mae, 6) if oracle_mae is not None else None,
        "baseline_mae": baseline_mae,
        "by_stat": {
            stat: {
                "baseline_mae": summaries[BASELINE_METHOD]["by_stat"][stat],
                "oracle_mae": round(value, 6) if (value := _mean(oracle_errors[stat])) is not None else None,
            }
            for stat in BACKTEST_STATS
        },
        "estimable_share": estimable_share,
        "irreducible_share": round(1.0 - estimable_share, 6) if estimable_share is not None else None,
        "note": (
            "The oracle is given each player's true full-season rate, including games that had "
            "not happened yet. It is unattainable, so the gap between it and the baseline is the "
            "most any rate estimator could ever recover. The remainder is within-game randomness."
        ),
    }

    best = next((row for row in results if not row["is_baseline"]), None)
    warnings = [
        "Rate accuracy is measured against actual minutes played, isolating the rate term from the minutes term.",
        "Every estimator sees only games strictly before the target game date.",
        "A better rate estimate is necessary for an edge but does not demonstrate one. "
        "Beating the market requires trusted odds this backtest deliberately never touches.",
    ]
    if ceiling["estimable_share"] is not None and ceiling["estimable_share"] < 0.05:
        warnings.append(
            f"Only {ceiling['estimable_share']:.1%} of rate error is estimable at all, so no rate "
            "estimator can deliver a large aggregate MAE improvement."
        )
    return {
        "evidence": {
            "category": "component_backtest",
            "activation_eligible": False,
            "note": (
                "Walk-forward component backtest on stored ESPN player logs. It involves no market "
                "data and cannot on its own justify activating a model."
            ),
            "sample_count": row_count,
        },
        "sample": {
            "rows": row_count,
            "players": len(players),
            "game_dates": len(dates),
            "min_prior_games": min_prior_games,
        },
        "baseline_method": BASELINE_METHOD,
        "methods": results,
        "best_candidate": best,
        "ceiling": ceiling,
        "window_weight_profiles": [window_weight_profile(count) for count in (12, 25, 40)],
        "warnings": warnings,
    }
