#!/usr/bin/env python
"""One-command T-60 capture.

Collecting prospective evidence means being at a keyboard in a sixty-minute
window before tip, several times a week. Anything that makes that harder than a
single command is the real reason the evidence never gets collected, so this
wraps the whole routine: check the window, take the free data, and spend credits
only on the four player markets that produce learning evidence.

Nothing here spends credits without --confirm.

    python scripts/capture.py status      what is happening and when
    python scripts/capture.py free        availability + game context, no credits
    python scripts/capture.py capture     dry run; add --confirm to spend
    python scripts/capture.py coverage    did we flag the players who sat out?

Run it from the repo root. It talks to the services directly, so the dev server
does not need to be running.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))
os.environ.setdefault("PROP_COMMANDER_DB", str(ROOT / "data" / "app.db"))

from app.db import connect, init_db  # noqa: E402
from app.services.credit_budget import credit_budget_status  # noqa: E402
from app.services.espn_game_odds import refresh_espn_game_context  # noqa: E402
from app.services.evaluation_integrity import (  # noqa: E402
    capture_readiness_status,
    capture_self_check,
    t60_capture_plan,
)
from app.services.injuries import refresh_injuries  # noqa: E402
from app.services.operator import run_operator_step  # noqa: E402

LOCAL = ZoneInfo(os.environ.get("PROP_COMMANDER_TZ", "America/Chicago"))
WINDOW_OPENS_MINUTES = 90
WINDOW_CLOSES_MINUTES = 30


def _local(value: str | None) -> str:
    if not value:
        return "-"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(LOCAL).strftime("%a %I:%M %p")


def _rule(title: str) -> None:
    print(f"\n{title}\n{'-' * len(title)}")


def cmd_status(_args: argparse.Namespace) -> int:
    budget = credit_budget_status()
    readiness = capture_readiness_status()
    plan = t60_capture_plan()

    _rule("Credits")
    remaining = budget["remaining"]
    print(f"  remaining        {remaining if remaining is not None else 'unknown'}")
    print(f"  cost per game    {budget['credits_per_game']} (game context comes free from ESPN)")
    print(f"  buys about       {budget['slates_affordable'] if budget['slates_affordable'] is not None else '?'} more slates")
    for warning in budget["warnings"]:
        print(f"  ! {warning}")

    _rule("Evidence collected so far")
    print(f"  learning-eligible samples   {readiness['learning_eligible_cluster_primary']} / {readiness['required_samples']}")
    print(f"  independent game dates      {readiness['learning_eligible_game_dates']} / {readiness['required_game_dates']}")
    if not readiness["chain_proven"]:
        print("  ! No capture has produced learning evidence yet.")

    _rule("Capture windows on the current board")
    games = plan.get("games") or []
    if not games:
        print("  No board games found. Refresh the board first, or the board is stale.")
    for game in games:
        start = game.get("commence_time")
        marker = {"window_open": ">>", "too_early": "  ", "captured": "ok", "missed": "xx"}.get(game["status"], "  ")
        print(
            f"  {marker} {game['matchup'][:38]:38s} tip {_local(start):16s} "
            f"window {_local(game.get('window_start'))} - {_local(game.get('window_end'))}  [{game['status']}]"
        )
    eligible = plan.get("eligible_game_ids") or []
    print(f"\n  capturable right now: {len(eligible)} game(s), about {len(eligible) * budget['credits_per_game']} credits")
    if eligible:
        print("  -> run:  python scripts/capture.py capture --confirm")
    return 0


def cmd_free(_args: argparse.Namespace) -> int:
    """Everything that costs nothing. Safe to run as often as you like."""
    _rule("Availability (ESPN)")
    availability = asyncio.run(refresh_injuries())
    print(f"  status {availability['status']}  parsed {availability.get('entries_parsed')}  matched {availability.get('matched')}")
    for warning in availability.get("warnings") or []:
        print(f"  ! {warning}")

    _rule("Game context: spread and total (ESPN)")
    context = asyncio.run(refresh_espn_game_context(days_ahead=1))
    print(
        f"  status {context['status']}  games updated {context['games_updated']}  "
        f"credits saved {context['estimated_credits_saved']}"
    )
    for warning in context.get("warnings") or []:
        print(f"  ! {warning}")
    print("\n  Run this before the paid capture so game context is already in place.")
    return 0


def cmd_capture(args: argparse.Namespace) -> int:
    budget = credit_budget_status()
    plan = t60_capture_plan()
    eligible = plan.get("eligible_game_ids") or []

    _rule("Plan")
    for game in plan.get("games") or []:
        if game["status"] != "window_open":
            continue
        print(f"  {game['matchup'][:44]:44s} tip {_local(game.get('commence_time'))}")
    cost = len(eligible) * budget["credits_per_game"]
    print(f"\n  games in window   {len(eligible)}")
    print(f"  estimated cost    {cost} credits ({budget['credits_per_game']} per game, player markets only)")
    print(f"  credits remaining {budget['remaining'] if budget['remaining'] is not None else 'unknown'}")
    for warning in plan.get("warnings") or []:
        print(f"  ! {warning}")

    if not eligible:
        print("\n  Nothing is inside a capture window. Run 'status' to see when the next one opens.")
        return 1
    if isinstance(budget["remaining"], int) and cost > budget["remaining"]:
        print("\n  Not enough credits. The allowance resets at the start of the next billing month.")
        return 1
    if not args.confirm:
        print("\n  Dry run. Nothing was spent. Add --confirm to capture for real.")
        return 0

    _rule("Capturing")
    result = asyncio.run(
        run_operator_step(
            {
                "step": "capture_t60_core",
                "dry_run": False,
                "confirm_spend_quota": True,
                "selected_game_ids": eligible,
                # Spreads and totals already came free from ESPN.
                "include_game_context": False,
            }
        )
    )
    summary = result.get("summary") or {}
    print(f"  status {result.get('status')}  credits used {summary.get('actual_credits')}")
    print(f"  learning-eligible rows captured: {summary.get('learning_eligible_captured', 0)}")
    for check in summary.get("self_checks") or []:
        failed = check.get("failed_checks") or []
        print(f"  self-check on sync {check.get('sync_run_id')}: {check.get('status')}" + (f" - {', '.join(failed)}" if failed else ""))
    for warning in result.get("warnings") or []:
        print(f"  ! {warning}")
    print("\n  After the games finish, run: python scripts/capture.py coverage")
    return 0


def cmd_coverage(_args: argparse.Namespace) -> int:
    """Did the availability feed flag the players who actually sat out?

    This is the open question about whether ESPN carries game-day designations or
    only long-term injuries. It compares what we knew before tip against who
    actually appeared in the box score.
    """
    with connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                """
                WITH team_games AS (
                  SELECT DISTINCT team_id, game_date FROM player_game_logs WHERE minutes > 0
                ), regulars AS (
                  SELECT player_id, team_id, COUNT(*) AS games, AVG(minutes) AS avg_minutes
                  FROM player_game_logs WHERE minutes > 0 GROUP BY player_id, team_id
                  HAVING games >= 5 AND avg_minutes >= 15
                )
                SELECT r.player_id, r.team_id, tg.game_date,
                  (SELECT COUNT(*) FROM player_game_logs pgl
                    WHERE pgl.player_id = r.player_id AND pgl.game_date = tg.game_date AND pgl.minutes > 0) AS played,
                  (SELECT COUNT(*) FROM player_status_snapshots pss
                    WHERE pss.player_id = r.player_id
                      AND pss.status IN ('out','inactive','doubtful','questionable')
                      AND date(pss.fetched_at) <= tg.game_date) AS flagged
                FROM regulars r
                JOIN team_games tg ON tg.team_id = r.team_id
                WHERE tg.game_date >= (SELECT MIN(date(fetched_at)) FROM player_status_snapshots WHERE source='espn')
                """
            ).fetchall()
        ]
    if not rows:
        print("No overlap yet between stored availability and played games.")
        print("Capture availability on a game day, then run this after the box scores land.")
        return 1
    sat_out = [row for row in rows if not row["played"]]
    flagged_sat_out = [row for row in sat_out if row["flagged"]]
    _rule("Did we know before tip?")
    print(f"  rotation player-games examined   {len(rows)}")
    print(f"  players who did not appear       {len(sat_out)}")
    if sat_out:
        print(f"  of those, flagged beforehand     {len(flagged_sat_out)} ({100 * len(flagged_sat_out) / len(sat_out):.0f}%)")
        print("\n  A low percentage means the feed carries long-term injuries but misses")
        print("  game-day scratches, which is the gap worth knowing about.")
    else:
        print("  No rotation player has missed a game in the covered window yet.")
    print("\n  This needs several game days of captured availability to mean anything.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("status", help="credits, evidence so far, and capture windows")
    subparsers.add_parser("free", help="availability and game context; spends nothing")
    capture = subparsers.add_parser("capture", help="T-60 capture (dry run unless --confirm)")
    capture.add_argument("--confirm", action="store_true", help="actually spend credits")
    subparsers.add_parser("coverage", help="did we flag the players who sat out?")
    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 0
    init_db()
    return {
        "status": cmd_status,
        "free": cmd_free,
        "capture": cmd_capture,
        "coverage": cmd_coverage,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
