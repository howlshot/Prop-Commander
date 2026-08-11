#!/usr/bin/env python3
"""Reproduce the central result of docs/model-evaluation-findings.md from the CSV.

    python docs/evidence/reproduce_findings.py

No database, no API key, no network. Needs numpy and scipy.

The claim being checked is not "the model's Brier is worse than the market's" -
that is easy to get by luck at this sample size. It is the sharper one: once the
market's price is already in the equation, the model's coefficient is
indistinguishable from zero, i.e. it carries no information the price does not.

Confidence intervals bootstrap by SLATE DATE rather than by row, because props
within a slate share an information environment and up to three props share a
single player-game and therefore a single minutes outcome. Row-level intervals
here would be far too narrow, which is the mistake this project made early and
had to correct.
"""

from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

CSV = Path(__file__).with_name("frozen_decisions.csv")
BOOTSTRAP_DRAWS = 2000
SEED = 11


def load() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    model, market, outcome, slate = [], [], [], []
    with CSV.open() as handle:
        for row in csv.DictReader(handle):
            actual, line = float(row["actual_value"]), float(row["line_value"])
            if actual == line:  # a push is not a resolved bet; none occur in this file
                continue
            model.append(float(row["model_probability_more"]))
            market.append(float(row["market_probability_more"]))
            outcome.append(1.0 if actual > line else 0.0)
            slate.append(row["slate_date"])
    return np.array(model), np.array(market), np.array(outcome), np.array(slate)


def logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def fit(features: np.ndarray, y: np.ndarray) -> np.ndarray:
    X = np.column_stack([np.ones(len(y)), features])

    def negative_log_likelihood(w: np.ndarray) -> float:
        p = np.clip(1 / (1 + np.exp(-(X @ w))), 1e-12, 1 - 1e-12)
        return -float(np.sum(y * np.log(p) + (1 - y) * np.log(1 - p)))

    return minimize(negative_log_likelihood, np.zeros(X.shape[1]), method="BFGS").x


def main() -> None:
    model, market, y, slate = load()
    dates = np.unique(slate)
    print(f"{len(y)} graded decisions across {len(dates)} slate dates\n")

    print(f"  model Brier   {np.mean((model - y) ** 2):.4f}")
    print(f"  market Brier  {np.mean((market - y) ** 2):.4f}")
    print(f"  coin flip     {np.mean((0.5 - y) ** 2):.4f}")
    print(f"  model hit     {np.mean((model > 0.5) == (y == 1)):.1%}\n")

    market_only = fit(logit(market), y)
    joint = fit(np.column_stack([logit(market), logit(model)]), y)
    print(f"  y ~ market          market {market_only[1]:+.3f}")
    print(f"  y ~ market + model  market {joint[1]:+.3f}   model {joint[2]:+.3f}")

    rng = np.random.default_rng(SEED)
    draws = []
    for _ in range(BOOTSTRAP_DRAWS):
        picked = np.concatenate([np.where(slate == d)[0] for d in rng.choice(dates, len(dates))])
        try:
            draws.append(fit(np.column_stack([logit(market[picked]), logit(model[picked])]), y[picked])[2])
        except Exception:
            continue
    draws = np.sort(draws)
    low, high = draws[int(0.025 * len(draws))], draws[int(0.975 * len(draws))]
    print(f"  model coefficient 95% date-bootstrap CI [{low:+.3f}, {high:+.3f}]")

    verdict = "contains zero" if low < 0 < high else "EXCLUDES zero"
    print(f"\n  The interval {verdict}.")
    if low < 0 < high:
        print("  Conditional on the market price, the model carries no measurable information.")


if __name__ == "__main__":
    main()
