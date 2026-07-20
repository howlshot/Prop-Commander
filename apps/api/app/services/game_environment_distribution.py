from __future__ import annotations

import hashlib
import json
import math
import os
import random
from functools import lru_cache
from statistics import mean
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts
from .entity_matching import normalize_name


GAME_ENVIRONMENT_VERSION = "game_environment_v1"
GAME_ENVIRONMENT_V2_VERSION = "game_environment_v2"
MIN_TEAM_GAMES = 3
MIN_MARKET_RESIDUAL_GAMES = 5


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _pace(row: dict[str, Any]) -> float:
    return (
        float(row.get("field_goals_attempted") or 0)
        + float(row.get("turnovers") or 0)
        + 0.44 * float(row.get("free_throws_attempted") or 0)
        - float(row.get("offensive_rebounds") or 0)
    )


def _team_id(name: str | None) -> int | None:
    if not name:
        return None
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                "SELECT id FROM teams WHERE normalized_name=? OR name=? ORDER BY id LIMIT 1",
                (normalize_name(name), name),
            ).fetchone()
        )
    return int(row["id"]) if row else None


def _team_games(team_id: int, *, allowed: bool, cutoff: str | None) -> list[dict[str, Any]]:
    column = "opponent_team_id" if allowed else "team_id"
    cutoff_clause = "AND game_date < ?" if cutoff else ""
    params: list[Any] = [team_id]
    if cutoff:
        params.append(str(cutoff)[:10])
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT game_id, MAX(game_date) AS game_date,
                  SUM(points) AS points,
                  SUM(field_goals_attempted) AS field_goals_attempted,
                  SUM(free_throws_attempted) AS free_throws_attempted,
                  SUM(offensive_rebounds) AS offensive_rebounds,
                  SUM(turnovers) AS turnovers
                FROM player_game_logs
                WHERE {column}=? {cutoff_clause}
                GROUP BY game_id
                ORDER BY game_date DESC, game_id DESC
                LIMIT 20
                """,
                params,
            ).fetchall()
        )
    for row in rows:
        row["pace_proxy"] = _pace(row)
    return rows


def _average(rows: list[dict[str, Any]], key: str) -> float:
    values = [float(row.get(key) or 0) for row in rows]
    return mean(values) if values else 0.0


def _ratio(value: float, baseline: float) -> float:
    return value / baseline if baseline > 0 else 1.0


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 1.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * fraction))))
    return ordered[index]


def _neutral_draws(draw_count: int) -> list[dict[str, float]]:
    return [
        {
            "pace_multiplier": 1.0,
            "home_opportunity_multiplier": 1.0,
            "away_opportunity_multiplier": 1.0,
            "home_conversion_multiplier": 1.0,
            "away_conversion_multiplier": 1.0,
            "blowout_state": 0.0,
            "close_game_state": 0.0,
        }
        for _ in range(draw_count)
    ]


def _build_game_environment_distribution(
    game_id: int,
    *,
    cutoff: str | None,
    game_context: dict[str, Any] | None,
    draw_count: int,
) -> dict[str, Any]:
    context = game_context or {}
    with connect() as conn:
        game = row_to_dict(conn.execute("SELECT * FROM games WHERE id=?", (game_id,)).fetchone()) or {}
    home_name = str(game.get("home_team") or "")
    away_name = str(game.get("away_team") or "")
    home_id = int(game.get("home_team_id") or 0) or _team_id(home_name)
    away_id = int(game.get("away_team_id") or 0) or _team_id(away_name)
    input_payload: dict[str, Any] = {
        "version": GAME_ENVIRONMENT_VERSION,
        "game_id": game_id,
        "cutoff": cutoff,
        "home_team": home_name,
        "away_team": away_name,
        "spread": context.get("spread"),
        "total": context.get("total"),
        "home_implied_total": context.get("home_implied_total"),
        "away_implied_total": context.get("away_implied_total"),
        "source_updated_at": context.get("source_updated_at"),
    }
    warnings: list[str] = []
    if context.get("spread") is None or context.get("total") is None:
        warnings.append("Game spread/total is missing; the shared game environment is neutral.")
    if not home_id or not away_id:
        warnings.append("Game teams could not be linked to ESPN history; the shared game environment is neutral.")

    histories: dict[str, list[dict[str, Any]]] = {}
    if home_id and away_id:
        histories = {
            "home_own": _team_games(home_id, allowed=False, cutoff=cutoff),
            "away_own": _team_games(away_id, allowed=False, cutoff=cutoff),
            "home_allowed": _team_games(home_id, allowed=True, cutoff=cutoff),
            "away_allowed": _team_games(away_id, allowed=True, cutoff=cutoff),
        }
        limited = [key for key, rows in histories.items() if len(rows) < MIN_TEAM_GAMES]
        if limited:
            warnings.append(f"Team environment sample is too small for {', '.join(limited)}; neutral factors are used.")
    input_payload["team_history"] = {
        key: [
            {
                "game_id": row.get("game_id"),
                "game_date": row.get("game_date"),
                "points": row.get("points"),
                "pace_proxy": round(float(row.get("pace_proxy") or 0.0), 6),
            }
            for row in rows
        ]
        for key, rows in histories.items()
    }
    input_hash = hashlib.sha256(json.dumps(input_payload, sort_keys=True, default=str).encode()).hexdigest()
    seed = int(input_hash[:16], 16)
    usable = not warnings and histories
    if not usable:
        draws = _neutral_draws(draw_count)
    else:
        baselines = {
            key: {"points": _average(rows, "points"), "pace": _average(rows, "pace_proxy")}
            for key, rows in histories.items()
        }
        expected_home = mean([baselines["home_own"]["points"], baselines["away_allowed"]["points"]])
        expected_away = mean([baselines["away_own"]["points"], baselines["home_allowed"]["points"]])
        home_market = _clamp(_ratio(float(context.get("home_implied_total") or expected_home), expected_home), 0.92, 1.08)
        away_market = _clamp(_ratio(float(context.get("away_implied_total") or expected_away), expected_away), 0.92, 1.08)
        rng = random.Random(seed)
        spread_size = abs(float(context.get("spread") or 0.0))
        blowout_weight = 0.25 if spread_size >= 16 else 0.18 if spread_size >= 12 else 0.10 if spread_size >= 8 else 0.0
        close_game_weight = 0.35 if spread_size <= 4 else 0.15 if spread_size < 8 else 0.0
        draws = []
        for _ in range(draw_count):
            sampled = {key: rows[rng.randrange(len(rows))] for key, rows in histories.items()}
            pace_ratios = [
                _ratio(float(sampled[key]["pace_proxy"]), baselines[key]["pace"])
                for key in histories
            ]
            pace_multiplier = _clamp(mean(pace_ratios), 0.90, 1.10)
            home_scoring = mean([
                _ratio(float(sampled["home_own"].get("points") or 0), baselines["home_own"]["points"]),
                _ratio(float(sampled["away_allowed"].get("points") or 0), baselines["away_allowed"]["points"]),
            ])
            away_scoring = mean([
                _ratio(float(sampled["away_own"].get("points") or 0), baselines["away_own"]["points"]),
                _ratio(float(sampled["home_allowed"].get("points") or 0), baselines["home_allowed"]["points"]),
            ])
            home_residual = _clamp(1.0 + 0.5 * (home_scoring - 1.0), 0.92, 1.08)
            away_residual = _clamp(1.0 + 0.5 * (away_scoring - 1.0), 0.92, 1.08)
            blowout_state = rng.random() < blowout_weight
            close_game_state = not blowout_state and rng.random() < close_game_weight
            draws.append(
                {
                    "pace_multiplier": pace_multiplier,
                    "home_opportunity_multiplier": _clamp(0.70 * pace_multiplier + 0.30 * home_market, 0.90, 1.10),
                    "away_opportunity_multiplier": _clamp(0.70 * pace_multiplier + 0.30 * away_market, 0.90, 1.10),
                    "home_conversion_multiplier": _clamp(0.50 * home_residual + 0.50 * home_market, 0.92, 1.08),
                    "away_conversion_multiplier": _clamp(0.50 * away_residual + 0.50 * away_market, 0.92, 1.08),
                    "blowout_state": 1.0 if blowout_state else 0.0,
                    "close_game_state": 1.0 if close_game_state else 0.0,
                }
            )

    def factor_summary(key: str) -> dict[str, float]:
        values = [float(row[key]) for row in draws]
        return {
            "mean": round(mean(values), 6),
            "p10": round(_percentile(values, 0.10), 6),
            "p90": round(_percentile(values, 0.90), 6),
        }

    summary = {
        "version": GAME_ENVIRONMENT_VERSION,
        "status": "neutral" if warnings else "active",
        "game_id": game_id,
        "cutoff": cutoff,
        "input_hash": input_hash,
        "seed": seed,
        "draw_count": draw_count,
        "home_team": home_name,
        "away_team": away_name,
        "market_anchors": {
            "spread": context.get("spread"),
            "total": context.get("total"),
            "home_implied_total": context.get("home_implied_total"),
            "away_implied_total": context.get("away_implied_total"),
            "source_updated_at": context.get("source_updated_at"),
        },
        "sample_sizes": {key: len(rows) for key, rows in histories.items()},
        "factors": {
            key: factor_summary(key)
            for key in (
                "pace_multiplier",
                "home_opportunity_multiplier",
                "away_opportunity_multiplier",
                "home_conversion_multiplier",
                "away_conversion_multiplier",
                "blowout_state",
                "close_game_state",
            )
        },
        "warnings": warnings,
    }
    return {"draws": draws, "summary": summary}


@lru_cache(maxsize=256)
def _cached_game_environment(
    db_key: str,
    log_revision: tuple[int, int],
    game_id: int,
    cutoff: str | None,
    context_json: str,
    draw_count: int,
) -> dict[str, Any]:
    del db_key, log_revision
    return _build_game_environment_distribution(
        game_id,
        cutoff=cutoff,
        game_context=json.loads(context_json),
        draw_count=draw_count,
    )


def game_environment_distribution(
    game_id: int,
    *,
    cutoff: str | None,
    game_context: dict[str, Any] | None,
    draw_count: int,
) -> dict[str, Any]:
    context = game_context or {}
    cache_context = {
        key: context.get(key)
        for key in (
            "spread",
            "total",
            "home_implied_total",
            "away_implied_total",
            "source_updated_at",
        )
    }
    with connect() as conn:
        revision = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM player_game_logs").fetchone()
    return _cached_game_environment(
        os.getenv("PROP_COMMANDER_DB", "data/app.db"),
        (int(revision[0]), int(revision[1])),
        game_id,
        cutoff,
        json.dumps(cache_context, sort_keys=True, default=str),
        draw_count,
    )


def _historical_market_residuals(cutoff: str | None) -> list[dict[str, Any]]:
    if not cutoff:
        return []
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                """
                WITH prior_games AS (
                  SELECT
                    g.id AS game_id,
                    g.commence_time,
                    eg.home_score,
                    eg.away_score,
                    pp.evidence_json,
                    ROW_NUMBER() OVER (PARTITION BY g.id ORDER BY pp.id DESC) AS row_rank
                  FROM games g
                  JOIN game_source_links gsl
                    ON gsl.odds_game_id=g.id AND gsl.deleted_at IS NULL
                  JOIN games eg ON eg.id=gsl.espn_game_id
                  JOIN player_prop_snapshots pps ON pps.game_id=g.id
                  JOIN prop_projections pp
                    ON pp.prop_snapshot_id=pps.id AND pp.model_version='player_history_v3'
                  WHERE LOWER(COALESCE(eg.status,''))='final'
                    AND eg.home_score IS NOT NULL
                    AND eg.away_score IS NOT NULL
                    AND datetime(g.commence_time) < datetime(?)
                    AND datetime(COALESCE(pps.ingested_at,pps.source_updated_at)) <= datetime(g.commence_time)
                )
                SELECT * FROM prior_games
                WHERE row_rank=1
                ORDER BY datetime(commence_time) DESC, game_id DESC
                LIMIT 80
                """,
                (cutoff,),
            ).fetchall()
        )
    residuals: list[dict[str, Any]] = []
    for row in rows:
        try:
            evidence = json.loads(str(row.get("evidence_json") or "{}"))
        except json.JSONDecodeError:
            continue
        context = evidence.get("game_context") or {}
        total = context.get("total")
        if total is None or float(total) <= 0:
            continue
        actual_total = float(row["home_score"]) + float(row["away_score"])
        spread = context.get("spread")
        actual_margin = float(row["home_score"]) - float(row["away_score"])
        expected_margin = -float(spread) if spread is not None else None
        residuals.append(
            {
                "game_id": int(row["game_id"]),
                "commence_time": row.get("commence_time"),
                "total_ratio": round(actual_total / float(total), 6),
                "total_error": round(actual_total - float(total), 3),
                "margin_error": round(actual_margin - expected_margin, 3) if expected_margin is not None else None,
            }
        )
    return residuals


def _build_game_environment_distribution_v2(
    game_id: int,
    *,
    cutoff: str | None,
    game_context: dict[str, Any] | None,
    draw_count: int,
) -> dict[str, Any]:
    base = game_environment_distribution(
        game_id,
        cutoff=cutoff,
        game_context=game_context,
        draw_count=draw_count,
    )
    residuals = _historical_market_residuals(cutoff)
    payload = {
        "version": GAME_ENVIRONMENT_V2_VERSION,
        "base_input_hash": base["summary"].get("input_hash"),
        "residuals": residuals,
    }
    input_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    seed = int(input_hash[:16], 16)
    rng = random.Random(seed)
    warnings = list(base["summary"].get("warnings") or [])
    if len(residuals) < MIN_MARKET_RESIDUAL_GAMES:
        warnings.append(
            f"Only {len(residuals)} prior game(s) have frozen pregame totals; empirical game shocks remain neutral."
        )

    draws: list[dict[str, float]] = []
    for base_draw in base["draws"]:
        residual = residuals[rng.randrange(len(residuals))] if len(residuals) >= MIN_MARKET_RESIDUAL_GAMES else None
        raw_ratio = float(residual.get("total_ratio") or 1.0) if residual else 1.0
        shock = _clamp(1.0 + 0.75 * (raw_ratio - 1.0), 0.78, 1.22)
        split_shock = math.sqrt(shock)
        surprise_blowout = bool(
            residual
            and residual.get("margin_error") is not None
            and abs(float(residual["margin_error"])) >= 16.0
        )
        draw = dict(base_draw)
        draw.update(
            {
                "pace_multiplier": _clamp(float(base_draw["pace_multiplier"]) * split_shock, 0.80, 1.20),
                "home_opportunity_multiplier": _clamp(
                    float(base_draw["home_opportunity_multiplier"]) * split_shock, 0.80, 1.20
                ),
                "away_opportunity_multiplier": _clamp(
                    float(base_draw["away_opportunity_multiplier"]) * split_shock, 0.80, 1.20
                ),
                "home_conversion_multiplier": _clamp(
                    float(base_draw["home_conversion_multiplier"]) * split_shock, 0.82, 1.18
                ),
                "away_conversion_multiplier": _clamp(
                    float(base_draw["away_conversion_multiplier"]) * split_shock, 0.82, 1.18
                ),
                "game_shock_multiplier": shock,
                "surprise_blowout_state": 1.0 if surprise_blowout else 0.0,
                "blowout_state": 1.0 if bool(base_draw.get("blowout_state")) or surprise_blowout else 0.0,
            }
        )
        draws.append(draw)

    def factor_summary(key: str) -> dict[str, float]:
        values = [float(row[key]) for row in draws]
        return {
            "mean": round(mean(values), 6),
            "p10": round(_percentile(values, 0.10), 6),
            "p90": round(_percentile(values, 0.90), 6),
        }

    summary = {
        **base["summary"],
        "version": GAME_ENVIRONMENT_V2_VERSION,
        "status": (
            "active"
            if base["summary"].get("status") == "active" and len(residuals) >= MIN_MARKET_RESIDUAL_GAMES
            else "limited"
            if base["summary"].get("status") == "active"
            else "neutral"
        ),
        "input_hash": input_hash,
        "seed": seed,
        "base_input_hash": base["summary"].get("input_hash"),
        "market_residual_sample_size": len(residuals),
        "market_residuals": residuals,
        "factors": {
            key: factor_summary(key)
            for key in (
                "pace_multiplier",
                "home_opportunity_multiplier",
                "away_opportunity_multiplier",
                "home_conversion_multiplier",
                "away_conversion_multiplier",
                "game_shock_multiplier",
                "blowout_state",
                "surprise_blowout_state",
            )
        },
        "warnings": warnings,
    }
    return {"draws": draws, "summary": summary}


@lru_cache(maxsize=256)
def _cached_game_environment_v2(
    db_key: str,
    log_revision: tuple[int, int],
    projection_revision: tuple[int, int],
    game_id: int,
    cutoff: str | None,
    context_json: str,
    draw_count: int,
) -> dict[str, Any]:
    del db_key, log_revision, projection_revision
    return _build_game_environment_distribution_v2(
        game_id,
        cutoff=cutoff,
        game_context=json.loads(context_json),
        draw_count=draw_count,
    )


def game_environment_distribution_v2(
    game_id: int,
    *,
    cutoff: str | None,
    game_context: dict[str, Any] | None,
    draw_count: int,
) -> dict[str, Any]:
    context = game_context or {}
    cache_context = {
        key: context.get(key)
        for key in (
            "spread",
            "total",
            "home_implied_total",
            "away_implied_total",
            "source_updated_at",
        )
    }
    with connect() as conn:
        log_revision = conn.execute("SELECT COUNT(*), COALESCE(MAX(id),0) FROM player_game_logs").fetchone()
        projection_revision = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(id),0) FROM prop_projections WHERE model_version='player_history_v3'"
        ).fetchone()
    return _cached_game_environment_v2(
        os.getenv("PROP_COMMANDER_DB", "data/app.db"),
        (int(log_revision[0]), int(log_revision[1])),
        (int(projection_revision[0]), int(projection_revision[1])),
        game_id,
        cutoff,
        json.dumps(cache_context, sort_keys=True, default=str),
        draw_count,
    )
