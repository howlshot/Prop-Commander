"""Absence-aware minutes adjustment.

Minutes, not per-minute rate, are the binding constraint on this model. An oracle
given each player's true full-season rate but today's minutes forecast still
scores worse than the no-vig market; the edge only appears once minutes are also
known. Minutes in turn move most when a rotation player is unavailable.

Until availability ingestion started working this channel was invisible: every
projection ran on "assume available", so ``out_teammates`` was empty in all
stored projections and no absence ever reached a minutes forecast.

The adjustment redistributes the absent players' baseline minutes across the
available rotation in proportion to each player's own baseline share. That form
is self-limiting - it cannot invent minutes out of nothing, and it scales with
*who* is missing rather than merely how many - and it matches a flat per-count
bump on measured accuracy while behaving more sensibly when a single heavy-minute
starter is out.

``REDISTRIBUTION_LAMBDA`` is below 1.0 because most of an absent player's minutes
go to deep-bench players outside the tracked rotation rather than to the
regulars. It is fitted by :func:`minutes_absence_backtest`, which is walk-forward
and uses box scores only, so it can be re-derived without any market data.
"""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Any

from ..db import connect

# Fitted out-of-sample by minutes_absence_backtest on stored ESPN box scores.
# Re-derive with the backtest rather than hand-tuning it.
REDISTRIBUTION_LAMBDA = 0.35

# A player is treated as part of the tracked rotation once they have enough games
# and enough minutes for a baseline to mean anything.
MIN_BASELINE_GAMES = 3
ROTATION_MIN_AVERAGE_MINUTES = 15.0
ROTATION_APPEARANCE_SHARE = 0.6

# Absence cannot plausibly add more than this to one player's night; without a cap
# a thin rotation with several players out produces impossible minutes.
MAX_ABSENCE_MINUTES_GAIN = 8.0

UNAVAILABLE = {"out", "inactive"}

_STANDARD_CAVEATS = (
    "Absence is reconstructed from box scores; the live feed carries current state only and cannot be backfilled.",
    "Lambda is refitted from prior dates before each evaluation date, so the reported delta is out-of-sample.",
    "Better minutes are necessary for an edge but do not demonstrate one; that needs trusted odds this backtest never touches.",
)


def _baseline_minutes(rows: list[float]) -> float | None:
    return sum(rows) / len(rows) if len(rows) >= MIN_BASELINE_GAMES else None


def player_baseline_minutes(player_id: int, as_of: str | None = None) -> float | None:
    """Average minutes over the player's games strictly before ``as_of``."""
    clause = "AND game_date < ?" if as_of else ""
    params: list[Any] = [player_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT minutes FROM player_game_logs
            WHERE player_id=? AND minutes > 0 {clause}
            ORDER BY game_date DESC LIMIT 20
            """,
            params,
        ).fetchall()
    return _baseline_minutes([float(row["minutes"]) for row in rows])


def _team_roster_baselines(team_id: int, as_of: str | None) -> dict[int, float]:
    """Baseline minutes for the team's tracked rotation as of a cutoff."""
    clause = "AND game_date < ?" if as_of else ""
    params: list[Any] = [team_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT player_id, AVG(minutes) AS avg_minutes, COUNT(*) AS games
            FROM player_game_logs
            WHERE team_id=? AND minutes > 0 {clause}
            GROUP BY player_id
            """,
            params,
        ).fetchall()
    if not rows:
        return {}
    most_games = max(int(row["games"]) for row in rows)
    return {
        int(row["player_id"]): float(row["avg_minutes"])
        for row in rows
        if int(row["games"]) >= MIN_BASELINE_GAMES
        and float(row["avg_minutes"]) >= ROTATION_MIN_AVERAGE_MINUTES
        and int(row["games"]) >= ROTATION_APPEARANCE_SHARE * most_games
    }


def _player_team(player_id: int, as_of: str | None) -> int | None:
    clause = "AND game_date < ?" if as_of else ""
    params: list[Any] = [player_id]
    if as_of:
        params.append(str(as_of)[:10])
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT team_id FROM player_game_logs
            WHERE player_id=? AND team_id IS NOT NULL {clause}
            ORDER BY game_date DESC LIMIT 1
            """,
            params,
        ).fetchone()
    return int(row["team_id"]) if row and row["team_id"] is not None else None


def absence_minutes_delta(
    *,
    player_baseline: float,
    absent_baseline_total: float,
    available_baseline_total: float,
    lam: float = REDISTRIBUTION_LAMBDA,
) -> float:
    """Minutes this player gains from redistributing absent teammates' minutes."""
    if player_baseline <= 0 or absent_baseline_total <= 0 or available_baseline_total <= 0:
        return 0.0
    share = player_baseline / available_baseline_total
    return min(MAX_ABSENCE_MINUTES_GAIN, lam * absent_baseline_total * share)


def team_absence_context(
    player_id: int,
    game_id: int | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """Absence picture for one player's team, as known at ``as_of``.

    Availability is read through ``latest_availability`` so the same as-of gate
    that protects evaluation also protects this: an injury we had not fetched yet
    is invisible here.
    """
    from .injuries import latest_availability

    team_id = _player_team(player_id, as_of)
    if team_id is None:
        return {
            "active": False,
            "reason": "No team could be resolved from the player's game logs.",
            "absent": [],
            "absent_baseline_total": 0.0,
            "available_baseline_total": 0.0,
            "minutes_delta": 0.0,
        }
    baselines = _team_roster_baselines(team_id, as_of)
    player_baseline = baselines.get(player_id) or player_baseline_minutes(player_id, as_of) or 0.0
    absent: list[dict[str, Any]] = []
    available_total = 0.0
    absent_total = 0.0
    for other_id, baseline in baselines.items():
        if other_id == player_id:
            available_total += baseline
            continue
        availability = latest_availability(other_id, game_id, as_of=as_of)
        if str(availability.get("player_status") or "") in UNAVAILABLE and not availability.get("policy_default"):
            absent_total += baseline
            absent.append(
                {
                    "player_id": other_id,
                    "baseline_minutes": round(baseline, 3),
                    "status": availability.get("player_status"),
                    "source": availability.get("source"),
                }
            )
        else:
            available_total += baseline
    delta = absence_minutes_delta(
        player_baseline=player_baseline,
        absent_baseline_total=absent_total,
        available_baseline_total=available_total,
    )
    return {
        "active": bool(absent) and delta > 0,
        "team_id": team_id,
        "player_baseline_minutes": round(player_baseline, 3),
        "absent": absent,
        "absent_count": len(absent),
        "absent_baseline_total": round(absent_total, 3),
        "available_baseline_total": round(available_total, 3),
        "lambda": REDISTRIBUTION_LAMBDA,
        "minutes_delta": round(delta, 3),
        "capped": delta >= MAX_ABSENCE_MINUTES_GAIN,
        "method": "proportional_redistribution_of_absent_baseline_minutes",
    }


# --------------------------------------------------------------------------- #
# Walk-forward backtest (box scores only, no market data)
# --------------------------------------------------------------------------- #


def _observations() -> list[dict[str, Any]]:
    """Reconstruct absence from box scores.

    The live feed carries current state only and cannot be backfilled, so history
    is derived instead: a rotation player missing from a game their team played
    was unavailable for it. That gives a far larger sample than the odds-linked
    one and needs no external calls.
    """
    with connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT player_id, team_id, game_date, minutes
                FROM player_game_logs
                WHERE minutes > 0 AND team_id IS NOT NULL AND game_date IS NOT NULL
                ORDER BY team_id, game_date
                """
            ).fetchall()
        ]
    played: dict[tuple[int, str], set[int]] = defaultdict(set)
    minutes: dict[tuple[int, str], float] = {}
    team_dates: dict[int, list[str]] = defaultdict(list)
    appearances: dict[tuple[int, int], int] = defaultdict(int)
    totals: dict[int, float] = defaultdict(float)
    counts: dict[int, int] = defaultdict(int)
    team_of: dict[int, int] = {}
    for row in rows:
        key = (int(row["team_id"]), str(row["game_date"]))
        played[key].add(int(row["player_id"]))
        minutes[(int(row["player_id"]), str(row["game_date"]))] = float(row["minutes"])
        appearances[(int(row["team_id"]), int(row["player_id"]))] += 1
        totals[int(row["player_id"])] += float(row["minutes"])
        counts[int(row["player_id"])] += 1
        team_of[int(row["player_id"])] = int(row["team_id"])
    for team_id, date in played:
        team_dates[team_id].append(date)
    for team_id in team_dates:
        team_dates[team_id] = sorted(set(team_dates[team_id]))

    rotation = {
        player_id
        for (team_id, player_id), seen in appearances.items()
        if seen >= ROTATION_APPEARANCE_SHARE * len(team_dates[team_id])
        and counts[player_id]
        and totals[player_id] / counts[player_id] >= ROTATION_MIN_AVERAGE_MINUTES
    }

    observations: list[dict[str, Any]] = []
    for team_id, dates in team_dates.items():
        members = [player_id for player_id in rotation if team_of.get(player_id) == team_id]
        if len(members) < 6:
            continue
        for index, date in enumerate(dates):
            if index < MIN_BASELINE_GAMES:
                continue
            present = played[(team_id, date)]
            baselines: dict[int, float] = {}
            for player_id in members:
                prior = [
                    minutes[(player_id, prior_date)]
                    for prior_date in dates[:index]
                    if (player_id, prior_date) in minutes
                ]
                baseline = _baseline_minutes(prior)
                if baseline is not None:
                    baselines[player_id] = baseline
            if len(baselines) < 6:
                continue
            absent_total = sum(value for key, value in baselines.items() if key not in present)
            available_total = sum(value for key, value in baselines.items() if key in present)
            absent_count = sum(1 for key in baselines if key not in present)
            if available_total <= 0:
                continue
            for player_id, baseline in baselines.items():
                if player_id not in present:
                    continue
                observations.append(
                    {
                        "game_date": date,
                        "actual_minutes": minutes[(player_id, date)],
                        "baseline_minutes": baseline,
                        "absent_baseline_total": absent_total,
                        "available_baseline_total": available_total,
                        "absent_count": absent_count,
                    }
                )
    return observations


def _fit_lambda(train: list[dict[str, Any]]) -> float:
    best_lambda, best_error = 0.0, float("inf")
    for step in range(0, 21):
        candidate = step / 20
        error = sum(
            abs(
                item["baseline_minutes"]
                + absence_minutes_delta(
                    player_baseline=item["baseline_minutes"],
                    absent_baseline_total=item["absent_baseline_total"],
                    available_baseline_total=item["available_baseline_total"],
                    lam=candidate,
                )
                - item["actual_minutes"]
            )
            for item in train
        ) / len(train)
        if error < best_error:
            best_lambda, best_error = candidate, error
    return best_lambda


def minutes_absence_backtest(*, warmup_dates: int = 12, bootstrap_samples: int = 2000) -> dict[str, Any]:
    """Expanding-window validation of the absence adjustment.

    Lambda is refitted from prior dates only before each evaluation date, so the
    reported improvement is out-of-sample rather than the in-sample figure a
    single fit would produce.
    """
    observations = _observations()
    by_date: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in observations:
        by_date[item["game_date"]].append(item)
    dates = sorted(by_date)
    if len(dates) <= warmup_dates + 2:
        return {
            "evidence": {
                "category": "component_backtest",
                "activation_eligible": False,
                "note": "Walk-forward minutes backtest on stored box scores. No market data is involved.",
                "sample_count": len(observations),
            },
            "sample": {"rows": len(observations), "game_dates": len(dates), "evaluated_dates": 0},
            "baseline_mae": None,
            "adjusted_mae": None,
            "delta_percent": None,
            "confidence_interval": None,
            "fitted_lambda": None,
            "warnings": [
                "Not enough game dates for a walk-forward evaluation.",
                *_STANDARD_CAVEATS,
            ],
        }

    per_date: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"baseline": [], "adjusted": []})
    fitted: list[float] = []
    for index, date in enumerate(dates):
        if index < warmup_dates:
            continue
        train = [item for prior in dates[:index] for item in by_date[prior]]
        lam = _fit_lambda(train)
        fitted.append(lam)
        for item in by_date[date]:
            adjusted = item["baseline_minutes"] + absence_minutes_delta(
                player_baseline=item["baseline_minutes"],
                absent_baseline_total=item["absent_baseline_total"],
                available_baseline_total=item["available_baseline_total"],
                lam=lam,
            )
            per_date[date]["baseline"].append(abs(item["baseline_minutes"] - item["actual_minutes"]))
            per_date[date]["adjusted"].append(abs(adjusted - item["actual_minutes"]))

    evaluated = sorted(per_date)
    baseline_errors = [value for date in evaluated for value in per_date[date]["baseline"]]
    adjusted_errors = [value for date in evaluated for value in per_date[date]["adjusted"]]
    baseline_mae = sum(baseline_errors) / len(baseline_errors)
    adjusted_mae = sum(adjusted_errors) / len(adjusted_errors)
    delta = 100.0 * (adjusted_mae - baseline_mae) / baseline_mae if baseline_mae else None

    rng = random.Random(20260729)

    def resample(chosen: list[str]) -> float | None:
        base = [value for date in chosen for value in per_date[date]["baseline"]]
        adj = [value for date in chosen for value in per_date[date]["adjusted"]]
        if not base or not adj:
            return None
        base_mae = sum(base) / len(base)
        return 100.0 * ((sum(adj) / len(adj)) - base_mae) / base_mae if base_mae else None

    draws = sorted(
        value
        for _ in range(bootstrap_samples)
        if (value := resample([rng.choice(evaluated) for _ in evaluated])) is not None
    )
    interval = None
    if draws:
        low = draws[int(0.025 * len(draws))]
        high = draws[min(len(draws) - 1, int(0.975 * len(draws)))]
        interval = {"low": round(low, 4), "high": round(high, 4), "excludes_zero": bool(high < 0 or low > 0)}
    improved = sum(
        1
        for date in evaluated
        if sum(per_date[date]["adjusted"]) / len(per_date[date]["adjusted"])
        < sum(per_date[date]["baseline"]) / len(per_date[date]["baseline"])
    )
    return {
        "evidence": {
            "category": "component_backtest",
            "activation_eligible": False,
            "note": "Walk-forward minutes backtest on stored box scores. No market data is involved.",
            "sample_count": len(baseline_errors),
        },
        "sample": {
            "rows": len(baseline_errors),
            "game_dates": len(dates),
            "evaluated_dates": len(evaluated),
            "warmup_dates": warmup_dates,
            "rows_with_absences": sum(1 for item in observations if item["absent_count"] > 0),
        },
        "baseline_mae": round(baseline_mae, 6),
        "adjusted_mae": round(adjusted_mae, 6),
        "delta_percent": round(delta, 4) if delta is not None else None,
        "confidence_interval": interval,
        "dates_improved": improved,
        "fitted_lambda": round(sum(fitted) / len(fitted), 4) if fitted else None,
        "configured_lambda": REDISTRIBUTION_LAMBDA,
        "warnings": list(_STANDARD_CAVEATS),
    }
