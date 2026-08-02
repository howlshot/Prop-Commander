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

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..config import ROOT, get_settings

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

# Every limit above is a budget test or a stop-on-success. None of them notices
# that spending is producing nothing. Ten consecutive captures once paid in full
# and died before writing a row, and no cap objected because none of them was
# watching for failure - only the daily ceiling stopped it, forty credits later.
AUTO_MAX_CONSECUTIVE_FAILURES = 2

# Deliberately a file rather than a row. The failure this guards against was
# resource exhaustion, where the database is precisely what cannot be opened -
# a breaker that needs a connection to trip is no breaker at all.
BREAKER_PATH = ROOT / "logs" / "auto-capture-breaker.json"


def breaker_state() -> dict[str, Any]:
    try:
        return json.loads(BREAKER_PATH.read_text())
    except (OSError, ValueError):
        return {"consecutive_failures": 0, "in_flight": None}


def _write_breaker(state: dict[str, Any]) -> None:
    try:
        BREAKER_PATH.parent.mkdir(parents=True, exist_ok=True)
        BREAKER_PATH.write_text(json.dumps(state, indent=2, sort_keys=True))
    except OSError:
        # Never let bookkeeping stop a capture that is otherwise allowed.
        pass


def breaker_begin_attempt(label: str) -> dict[str, Any]:
    """Record that a capture is about to spend, and settle the previous one.

    The marker is written before the money goes out and cleared only on success,
    so a process that dies outright - with no chance to run a handler - still
    leaves evidence behind. Finding a marker still in place on the next tick is
    what counts as a failure; nothing has to survive the crash to report it.
    """
    state = breaker_state()
    if state.get("in_flight"):
        state["consecutive_failures"] = int(state.get("consecutive_failures") or 0) + 1
        state["last_failure"] = state.get("in_flight")
    state["in_flight"] = {"label": label, "started_at": datetime.now(timezone.utc).isoformat()}
    _write_breaker(state)
    return state


def breaker_record_success() -> None:
    _write_breaker({"consecutive_failures": 0, "in_flight": None, "last_success": datetime.now(timezone.utc).isoformat()})


def breaker_reset() -> None:
    _write_breaker({"consecutive_failures": 0, "in_flight": None})


def monthly_allowance() -> int:
    """Credits available per month. Defaults to the free tier."""
    configured = get_settings().odds_daily_credit_budget
    return int(configured) if configured else 500


# The owner's day, not the machine's. SQLite's date('now') is UTC, which in
# America/Chicago rolls over at 19:00 - so a "daily" ceiling reset in the middle
# of the evening slate and allowed two full allowances per real day.
BUDGET_TIMEZONE = "America/Chicago"


def _local_day_bounds_utc(now: datetime | None = None) -> tuple[str, str]:
    """The current local day, expressed as UTC timestamps SQLite can compare."""
    zone = ZoneInfo(BUDGET_TIMEZONE)
    local_now = (now or datetime.now(timezone.utc)).astimezone(zone)
    start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    fmt = "%Y-%m-%d %H:%M:%S"
    return (
        start_local.astimezone(timezone.utc).strftime(fmt),
        end_local.astimezone(timezone.utc).strftime(fmt),
    )


def _credits_spent_today() -> int:
    from ..db import connect

    start_utc, end_utc = _local_day_bounds_utc()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(
                COALESCE(NULLIF(actual_credits, 0), requests_last, estimated_credits, 0)
            ), 0)
            FROM source_sync_runs
            WHERE source='the_odds_api'
              AND datetime(COALESCE(finished_at, started_at)) >= datetime(?)
              AND datetime(COALESCE(finished_at, started_at)) <  datetime(?)
            """,
            (start_utc, end_utc),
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
    if used_this_month is None:
        # Previously this check was skipped when the vendor omitted the header,
        # which removed the monthly ceiling silently - the opposite of how an
        # unknown balance is treated two lines up.
        blocks.append("Month-to-date usage is unknown; refusing to spend against an unmeasured ceiling.")
    elif used_this_month + estimated_credits > AUTO_MONTHLY_CEILING:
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
    breaker = breaker_state()
    failures = int(breaker.get("consecutive_failures") or 0)
    if failures >= AUTO_MAX_CONSECUTIVE_FAILURES:
        blocks.append(
            f"{failures} consecutive captures died without finishing; refusing to keep paying "
            f"until someone looks. Clear it with: python scripts/capture.py reset-breaker"
        )
    return {
        "allowed": not blocks,
        "blocked_by": blocks,
        "estimated_credits": estimated_credits,
        "remaining": remaining,
        "used_this_month": used_this_month,
        "spent_today": spent_today,
        "game_dates_collected": dates_collected,
        "consecutive_failures": failures,
        "limits": {
            "monthly_ceiling": AUTO_MONTHLY_CEILING,
            "daily_ceiling": AUTO_DAILY_CEILING,
            "reserve": AUTO_RESERVE,
            "stop_at_game_dates": AUTO_STOP_AT_GAME_DATES,
            "max_consecutive_failures": AUTO_MAX_CONSECUTIVE_FAILURES,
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
