"""Odds API credit budgeting.

The free allowance is a fixed number of credits per month. The last one was spent
on exploratory refreshes - repeated board pulls, several of which failed and were
charged anyway - and ran out before a single T-60 capture produced learning
evidence. The allowance was never the problem; how it was spent was.

Twenty independent T-60 dates is the activation requirement. At six credits a game
that is comfortably inside a 500-credit month, and at four (with game context
taken free from ESPN) there is room to spare. This module makes that arithmetic
visible before a spend rather than after it, and marks refreshes that are not
evidence-gathering as discretionary so they can be declined while the budget is
tight.

It deliberately warns and requires confirmation rather than hard-blocking: the
owner may have a good reason to pull a board, and a tool that silently refuses is
worse than one that states the cost.
"""

from __future__ import annotations

from typing import Any

from ..config import get_settings

# Player markets a T-60 capture buys. Game context is excluded because ESPN
# publishes spread and total for free.
T60_PLAYER_MARKET_CREDITS = 4
T60_GAME_CONTEXT_CREDITS = 2

# The activation requirement this budget exists to reach.
TARGET_T60_GAME_DATES = 20
TYPICAL_GAMES_PER_SLATE = 4

# Refresh modes that gather learning evidence. Everything else is discretionary.
EVIDENCE_SYNC_TYPES = {"game"}


# Caps on unattended spending. The allowance is not the constraint - the last one
# went on untargeted whole-slate refreshes - but an automated spender needs a
# worst case that can be stated in advance rather than discovered afterwards.
AUTO_MONTHLY_CEILING = 400
AUTO_DAILY_CEILING = 40
AUTO_RESERVE = 100
# Once the activation sample is collected there is nothing left to buy.
AUTO_STOP_AT_GAME_DATES = TARGET_T60_GAME_DATES


def monthly_allowance() -> int:
    """Credits available per month. Defaults to the free tier."""
    configured = get_settings().odds_daily_credit_budget
    return int(configured) if configured else 500


def _credits_spent_today() -> int:
    from ..db import connect

    with connect() as conn:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(COALESCE(actual_credits, requests_last, 0)), 0)
            FROM source_sync_runs
            WHERE source='the_odds_api' AND date(COALESCE(finished_at, started_at)) = date('now')
            """
        ).fetchone()
    return int(row[0] or 0)


def auto_capture_allowance(*, estimated_credits: int) -> dict[str, Any]:
    """Decide whether an unattended capture may spend.

    Every limit is a hard stop, and each one names itself in the refusal so a
    silent no-op cannot be mistaken for "nothing was on".
    """
    from .evaluation_integrity import capture_readiness_status
    from .queries import odds_quota_state

    quota = odds_quota_state()
    readiness = capture_readiness_status()
    remaining = quota.get("remaining")
    used_this_month = quota.get("used")
    spent_today = _credits_spent_today()
    dates_collected = int(readiness.get("learning_eligible_game_dates") or 0)

    blocks: list[str] = []
    if remaining is None:
        blocks.append("Credit balance is unknown; refusing to spend blind.")
    else:
        if estimated_credits > remaining:
            blocks.append(f"Needs {estimated_credits} credits, only {remaining} remain.")
        if remaining - estimated_credits < AUTO_RESERVE:
            blocks.append(
                f"Would leave under the {AUTO_RESERVE}-credit manual reserve "
                f"({remaining} remaining before this spend)."
            )
    if used_this_month is not None and used_this_month + estimated_credits > AUTO_MONTHLY_CEILING:
        blocks.append(
            f"Monthly automated ceiling of {AUTO_MONTHLY_CEILING} would be exceeded "
            f"({used_this_month} used so far this month)."
        )
    if spent_today + estimated_credits > AUTO_DAILY_CEILING:
        blocks.append(
            f"Daily ceiling of {AUTO_DAILY_CEILING} would be exceeded ({spent_today} spent today)."
        )
    if dates_collected >= AUTO_STOP_AT_GAME_DATES:
        blocks.append(
            f"{dates_collected} independent game dates already collected; the activation "
            "sample is complete and there is nothing further to buy."
        )
    return {
        "allowed": not blocks,
        "blocked_by": blocks,
        "estimated_credits": estimated_credits,
        "remaining": remaining,
        "used_this_month": used_this_month,
        "spent_today": spent_today,
        "game_dates_collected": dates_collected,
        "limits": {
            "monthly_ceiling": AUTO_MONTHLY_CEILING,
            "daily_ceiling": AUTO_DAILY_CEILING,
            "reserve": AUTO_RESERVE,
            "stop_at_game_dates": AUTO_STOP_AT_GAME_DATES,
        },
    }


def capture_cost_per_game(*, include_game_context: bool = False) -> int:
    return T60_PLAYER_MARKET_CREDITS + (T60_GAME_CONTEXT_CREDITS if include_game_context else 0)


def credit_budget_status(*, include_game_context: bool = False) -> dict[str, Any]:
    """What the remaining credits actually buy, in slates rather than requests."""
    from .queries import odds_quota_state

    quota = odds_quota_state()
    remaining = quota.get("remaining")
    per_game = capture_cost_per_game(include_game_context=include_game_context)
    per_slate = per_game * TYPICAL_GAMES_PER_SLATE
    games_affordable = int(remaining // per_game) if isinstance(remaining, int) and per_game else None
    slates_affordable = int(remaining // per_slate) if isinstance(remaining, int) and per_slate else None

    warnings: list[str] = list(quota.get("warnings") or [])
    if remaining is None:
        posture = "unknown"
        warnings.append("Credit budget is unknown until a sync run reports a remaining count.")
    elif remaining <= 0:
        posture = "exhausted"
        warnings.append(
            "The monthly credit allowance is spent. It resets at the start of the next billing month; "
            "no payment is required to continue."
        )
    elif slates_affordable is not None and slates_affordable <= 1:
        posture = "critical"
        warnings.append(
            f"Only {remaining} credits remain, about {slates_affordable} slate. "
            "Reserve them for T-60 captures and decline discretionary board refreshes."
        )
    elif slates_affordable is not None and slates_affordable <= 5:
        posture = "tight"
        warnings.append(
            f"{remaining} credits remain, about {slates_affordable} slates. Spend them on T-60 captures only."
        )
    else:
        posture = "healthy"
    return {
        "posture": posture,
        "remaining": remaining,
        "monthly_allowance": monthly_allowance(),
        "credits_per_game": per_game,
        "credits_per_slate": per_slate,
        "games_affordable": games_affordable,
        "slates_affordable": slates_affordable,
        "target_game_dates": TARGET_T60_GAME_DATES,
        "game_context_from_espn": not include_game_context,
        "game_context_saving_per_game": T60_GAME_CONTEXT_CREDITS,
        "quota": quota,
        "warnings": list(dict.fromkeys(warnings)),
    }


def assess_spend(
    *,
    estimated_credits: int,
    sync_type: str | None = None,
    is_capture: bool = False,
    include_game_context: bool = False,
) -> dict[str, Any]:
    """Judge a proposed spend against what the month still needs.

    ``allowed`` false means the caller should require an explicit override rather
    than proceed silently. It never hard-blocks on its own.
    """
    status = credit_budget_status(include_game_context=include_game_context)
    remaining = status["remaining"]
    evidence = bool(is_capture or (sync_type or "") in EVIDENCE_SYNC_TYPES)
    warnings: list[str] = []
    allowed = True

    if isinstance(remaining, int):
        if estimated_credits > remaining:
            allowed = False
            warnings.append(
                f"This refresh needs {estimated_credits} credits but only {remaining} remain."
            )
        elif not evidence and status["posture"] in {"critical", "tight"}:
            allowed = False
            warnings.append(
                f"This is a discretionary refresh costing {estimated_credits} credits while only "
                f"{remaining} remain. Those credits buy about {status['slates_affordable']} more T-60 slates, "
                "which is the only spend that produces learning evidence."
            )
        elif not evidence:
            warnings.append(
                f"Discretionary refresh: {estimated_credits} credits that will not produce learning evidence."
            )
    if include_game_context and evidence:
        warnings.append(
            f"Game context is included, costing {T60_GAME_CONTEXT_CREDITS} extra credits per game. "
            "ESPN publishes spread and total for free; capture without game context to save them."
        )
    return {
        "allowed": allowed,
        "is_evidence_spend": evidence,
        "estimated_credits": estimated_credits,
        "budget": status,
        "warnings": warnings,
    }
