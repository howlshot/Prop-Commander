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
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))
os.environ.setdefault("PROP_COMMANDER_DB", str(ROOT / "data" / "app.db"))

from app.db import connect, init_db  # noqa: E402
from app.services.credit_budget import (  # noqa: E402
    auto_capture_allowance,
    breaker_begin_attempt,
    breaker_record_success,
    breaker_reset,
    breaker_state,
    capture_cost_per_game,
    credit_budget_status,
)
from app.services.espn_game_odds import refresh_espn_game_context  # noqa: E402
from app.services.grading import grade_final_games  # noqa: E402
from app.services.evaluation_integrity import (  # noqa: E402
    PREGAME_MAX_MINUTES_TO_TIP,
    PREGAME_MIN_MINUTES_TO_TIP,
)
from app.services.evaluation_integrity import (  # noqa: E402
    capture_readiness_status,
    capture_self_check,
    t60_capture_plan,
)
from app.services.espn import refresh_recent  # noqa: E402
from app.services.injuries import refresh_injuries  # noqa: E402
from app.services.odds_api import (  # noqa: E402
    refresh_event_index,
    refresh_quota_snapshot,
    refresh_today,
)
from app.services.operator import run_operator_step  # noqa: E402

LOCAL = ZoneInfo(os.environ.get("PROP_COMMANDER_TZ", "America/Chicago"))
WINDOW_OPENS_MINUTES = 90
WINDOW_CLOSES_MINUTES = 30
# A game is only scoreable if availability was refreshed this recently before it.
RECENCY_HOURS = 48
# Enough to cover a missed day or two without refetching the whole season.
STATS_REFRESH_DAYS = 5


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
    # Free: without it the stored balance only moves when a paid refresh runs, so a
    # new month's allowance stays invisible and the guard blocks on stale data.
    quota = asyncio.run(refresh_quota_snapshot())
    if quota.get("status") == "success":
        print(f"(refreshed credit balance for free; {quota.get('credits_spent', 0)} credits used doing so)")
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


def _step(title: str, run) -> tuple[bool, Any]:
    """Run one free step, reporting failure without aborting the rest.

    These steps are independent, and one of them - grading - needs no network at
    all. When they were chained bare, a single unreachable host took down
    everything after it: a DNS failure at 10:00, before the machine's network was
    up, skipped grading entirely even though it only reads the local database.
    A step that cannot run should cost its own output, not the whole routine.
    """
    _rule(title)
    try:
        return True, run()
    except Exception as exc:
        print(f"  FAILED: {exc}")
        return False, None


def cmd_free(_args: argparse.Namespace) -> int:
    """Everything that costs nothing. Safe to run as often as you like."""
    failures: list[str] = []

    ok, availability = _step("Availability (ESPN)", lambda: asyncio.run(refresh_injuries()))
    if ok:
        print(f"  status {availability['status']}  parsed {availability.get('entries_parsed')}  matched {availability.get('matched')}")
        for warning in availability.get("warnings") or []:
            print(f"  ! {warning}")
    else:
        failures.append("availability")

    # Without this the logs fall behind, grading stalls, and coverage has no games
    # to score. It costs nothing, so it belongs in the free routine.
    ok, stats = _step("Box scores (ESPN)", lambda: asyncio.run(refresh_recent(days=STATS_REFRESH_DAYS)))
    if ok:
        print(f"  games seen {stats.get('games_seen')}  player logs upserted {stats.get('logs_upserted')}")
    else:
        failures.append("box scores")

    # Must run before the context step below, which can only attach spread and
    # total to games the board already knows about. Without this the board does
    # not learn about a game until a paid capture buys it, so the free context
    # job ran a slate too early every morning and matched nothing.
    ok, index = _step("Upcoming slate (free event index)", lambda: asyncio.run(refresh_event_index()))
    if ok:
        print(f"  status {index['status']}  games on the board {index.get('games_upserted', 0)}  credits {index.get('credits_spent', 0)}")
        if index.get("reason"):
            print(f"  ! {index['reason']}")
    else:
        failures.append("event index")

    ok, context = _step(
        "Game context: spread and total (ESPN)", lambda: asyncio.run(refresh_espn_game_context(days_ahead=1))
    )
    if ok:
        print(
            f"  status {context['status']}  games updated {context['games_updated']}  "
            f"credits saved {context['estimated_credits_saved']}"
        )
        for warning in context.get("warnings") or []:
            print(f"  ! {warning}")
    else:
        failures.append("game context")

    # Grading only ever ran from the API scheduler, which needs the dev server up,
    # so nothing scored the captures for nine days. It is pure local computation
    # over data already fetched above, which is also why it must not be skipped
    # when a network step fails.
    ok, graded = _step("Grading finished games", grade_final_games)
    if ok:
        print(f"  newly graded props: {graded.get('graded')}   skipped: {graded.get('skipped')}")
        print(f"  evidence: {capture_readiness_status()['message']}")
    else:
        failures.append("grading")

    if failures:
        print(f"\n  {len(failures)} step(s) failed: {', '.join(failures)}. The rest completed.")
        return 1
    return 0
    return 0


def cmd_capture(args: argparse.Namespace) -> int:
    asyncio.run(refresh_quota_snapshot())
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
    only long-term injuries.

    Two things decide whether a number here is honest. Only games that tipped
    after we already held a snapshot can be scored, otherwise every game before
    the first capture counts as a miss. And "did we know" means known by the time
    the capture window closed, not known by tip: comparing dates instead would
    credit a snapshot taken after the final buzzer.
    """

    def parse(value: Any) -> datetime | None:
        if not value:
            return None
        text = str(value).strip().replace("Z", "+00:00")
        if len(text) > 10 and text[10] == " ":
            text = text[:10] + "T" + text[11:]
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    with connect() as conn:
        regulars = [
            dict(row)
            for row in conn.execute(
                """
                SELECT player_id, team_id, AVG(minutes) AS avg_minutes
                FROM player_game_logs WHERE minutes > 0
                GROUP BY player_id, team_id HAVING COUNT(*) >= 5 AND avg_minutes >= 15
                """
            ).fetchall()
        ]
        team_games = [
            dict(row)
            for row in conn.execute(
                """
                SELECT DISTINCT pgl.team_id, pgl.game_date, g.commence_time
                FROM player_game_logs pgl JOIN games g ON g.id = pgl.game_id
                WHERE pgl.minutes > 0 AND g.commence_time IS NOT NULL
                """
            ).fetchall()
        ]
        appeared = {
            (int(row["player_id"]), str(row["game_date"]))
            for row in conn.execute(
                "SELECT player_id, game_date FROM player_game_logs WHERE minutes > 0"
            ).fetchall()
        }
        flags: dict[int, list[datetime]] = {}
        for row in conn.execute(
            """
            SELECT player_id, fetched_at FROM player_status_snapshots
            WHERE status IN ('out','inactive','doubtful','questionable')
            """
        ).fetchall():
            stamp = parse(row["fetched_at"])
            if stamp:
                flags.setdefault(int(row["player_id"]), []).append(stamp)
        refresh_times = sorted(
            stamp
            for stamp in (
                parse(row[0])
                for row in conn.execute(
                    "SELECT DISTINCT fetched_at FROM player_status_snapshots WHERE source='espn'"
                ).fetchall()
            )
            if stamp is not None
        )

    if not flags or not refresh_times:
        print("No availability snapshots exist yet, so there is nothing to score.")
        print("Run 'free' on a game day, then run this once the next box scores land.")
        return 1

    by_team: dict[int, list[dict[str, Any]]] = {}
    for regular in regulars:
        by_team.setdefault(int(regular["team_id"]), []).append(regular)

    examined = 0
    sat_out: list[tuple[int, str, bool]] = []
    scored_games = 0
    for game in team_games:
        tip = parse(game.get("commence_time"))
        if tip is None:
            continue
        capture_closed = tip - timedelta(minutes=WINDOW_CLOSES_MINUTES)
        # Only score a game if we actually refreshed availability shortly before it.
        # Without this, every game predating the first capture counts as a miss and
        # the percentage measures nothing but when we started looking.
        if not any(
            capture_closed - timedelta(hours=RECENCY_HOURS) <= stamp <= capture_closed
            for stamp in refresh_times
        ):
            continue
        scored_games += 1
        date = str(game["game_date"])
        for regular in by_team.get(int(game["team_id"]), []):
            player_id = int(regular["player_id"])
            examined += 1
            if (player_id, date) in appeared:
                continue
            known = any(stamp <= capture_closed for stamp in flags.get(player_id, []))
            sat_out.append((player_id, date, known))

    _rule("Did we know before the capture window closed?")
    if not scored_games:
        print("  No game has tipped yet with a fresh availability snapshot behind it.")
        print(f"  A game counts once 'free' has run within {RECENCY_HOURS}h before its window closes.")
        print("  Run 'free' today, then check back after tomorrow's box scores land.")
        return 1
    print(f"  team-games scored                {scored_games}")
    print(f"  rotation player-games examined   {examined}")
    print(f"  players who did not appear       {len(sat_out)}")
    if not sat_out:
        print("  No rotation player has missed one of those games yet.")
        return 0
    known = [row for row in sat_out if row[2]]
    print(f"  known before capture closed      {len(known)} ({100 * len(known) / len(sat_out):.0f}%)")
    print("\n  A low percentage means the feed carries long-term injuries but misses")
    print("  game-day scratches, which is the gap worth knowing about.")
    print("\n  Only games tipping after a snapshot are scored, so this needs several")
    print("  game days of captures before the number means anything.")
    return 0


def cmd_auto(args: argparse.Namespace) -> int:
    """Unattended capture of whatever is inside the pregame band right now.

    Designed to be run on a short interval. Each game is captured once - the
    capture plan marks it captured afterwards - and every hard limit refuses by
    name, so a run that spends nothing says why rather than looking like an idle
    tick.

    Free work runs first regardless of whether anything is capturable: the
    availability history is the input the coverage question needs, and it costs
    nothing to keep current.
    """
    import httpx

    asyncio.run(refresh_quota_snapshot())
    if not args.skip_free:
        try:
            cmd_free(args)
        except Exception as exc:  # a broken free step must not block the paid one
            print(f"  ! free step failed: {exc}")

    key = os.environ.get("ODDS_API_KEY", "")
    if not key:
        print("\nNo ODDS_API_KEY configured; nothing to capture.")
        return 1
    response = httpx.get(
        "https://api.the-odds-api.com/v4/sports/basketball_wnba/events",
        params={"apiKey": key, "dateFormat": "iso"},
        timeout=25,
    )
    if response.status_code != 200:
        print(f"\nEvents lookup failed: HTTP {response.status_code}")
        return 1
    now = datetime.now(timezone.utc)
    in_band = []
    for event in response.json():
        tip = datetime.fromisoformat(str(event["commence_time"]).replace("Z", "+00:00"))
        minutes = (tip - now).total_seconds() / 60
        if PREGAME_MIN_MINUTES_TO_TIP <= minutes <= PREGAME_MAX_MINUTES_TO_TIP:
            in_band.append((event, minutes))

    _rule("Pregame band")
    print(f"  band            T-{PREGAME_MAX_MINUTES_TO_TIP} to T-{PREGAME_MIN_MINUTES_TO_TIP}")
    print(f"  games in band   {len(in_band)}")
    for event, minutes in in_band:
        print(f"    {event['away_team']} @ {event['home_team']}  T-{minutes:.0f}m")
    if not in_band:
        print("  Nothing to capture on this tick.")
        return 0

    already = {
        str(row["source_event_id"])
        for row in _captured_event_ids()
    }
    pending = [(event, minutes) for event, minutes in in_band if str(event["id"]) not in already]
    if not pending:
        print("  Every game in the band has already been captured.")
        return 0

    cost = capture_cost_per_game() * len(pending)
    allowance = auto_capture_allowance(estimated_credits=cost)
    _rule("Budget")
    print(f"  would spend     {cost} credits on {len(pending)} game(s)")
    print(f"  remaining       {allowance['remaining']}   used this month {allowance['used_this_month']}")
    print(f"  spent today     {allowance['spent_today']}   dates collected {allowance['game_dates_collected']}")
    blocked = list(allowance["blocked_by"])
    if getattr(args, "override_daily_cap", False):
        # Waives only the daily ceiling, and only when a human typed the flag.
        # The case it exists for: a day whose allowance was consumed by runs that
        # paid and produced nothing, where the owner decides the evening's games
        # are worth more than the cap that is now protecting nothing. Every other
        # limit - the reserve, the monthly ceiling, the failure breaker - still
        # applies, and the unattended agent never passes this flag.
        kept = [reason for reason in blocked if not reason.startswith("Daily ceiling")]
        if len(kept) != len(blocked):
            print(f"  OVERRIDE  daily ceiling waived by --override-daily-cap ({allowance['spent_today']} spent today)")
        blocked = kept
    if blocked:
        print("  REFUSED:")
        for reason in blocked:
            print(f"    - {reason}")
        return 0

    _rule("Capturing")
    # Marked before the money goes out and cleared only on success, so a process
    # that dies outright still leaves evidence that this attempt happened.
    breaker_begin_attempt(", ".join(f"{e['away_team']} @ {e['home_team']}" for e, _ in pending))
    result = asyncio.run(
        refresh_today(
            {
                "market_mode": "core_props_only",
                "include_h2h": False,
                "dry_run": False,
                "confirm_spend_quota": True,
                "target_event_ids": [str(event["id"]) for event, _ in pending],
            }
        )
    )
    breaker_record_success()
    print(f"  status {result.get('status')}  props {result.get('props_inserted')}  sync {result.get('sync_run_id')}")
    for warning in (result.get("warnings") or [])[:5]:
        print(f"  ! {warning}")
    if result.get("sync_run_id"):
        check = capture_self_check(int(result["sync_run_id"]))
        print(f"  self-check: {check['status']}")
        for item in check["checks"]:
            if not item["passed"]:
                print(f"    FAIL {item['check']} - {item['detail']}")
        print(f"  learning-eligible rows: {(check.get('counts') or {}).get('learning_eligible', 0)}")
    asyncio.run(refresh_quota_snapshot())
    print(f"  credits remaining: {credit_budget_status()['remaining']}")
    return 0


# Long enough to cover the whole capture band (T-240 to T-30) with margin, so an
# event can be bought at most once per slate.
PURCHASE_LOOKBACK_HOURS = 12


def _captured_event_ids() -> list[dict[str, Any]]:
    """Games that must not be bought again, from two signals unioned.

    1. A qualifying prospective sample exists - the capture genuinely landed.
    2. The event was already paid for recently, whatever became of the run.

    The second signal is the one that matters. This guard used to rely on the
    sample alone, which is written at the very end of ingest, while payment
    happens near the start. Any failure in between left the event looking
    un-bought, so the next tick bought it again - one game was purchased seven
    times in an afternoon on identical fingerprints, for nothing. Keying on the
    payment itself makes a crash cost one game instead of a day's budget.

    The purchase record is the redacted request URL stored by _save_raw_response
    immediately after the paid call returns, which is the earliest durable
    evidence that money changed hands.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=PURCHASE_LOOKBACK_HOURS)).isoformat()
    with connect() as conn:
        graded = {
            row["source_event_id"]
            for row in conn.execute(
                """
                SELECT DISTINCT g.source_event_id
                FROM model_evaluation_samples mes
                JOIN games g ON g.id = mes.game_id
                WHERE mes.sample_mode='prospective' AND mes.t60_qualified=1
                  AND g.source_event_id IS NOT NULL
                """
            ).fetchall()
        }
        purchased = {
            row["source_event_id"]
            for row in conn.execute(
                """
                SELECT DISTINCT g.source_event_id
                FROM raw_api_responses r
                JOIN games g ON r.request_url_redacted LIKE '%/events/' || g.source_event_id || '/odds%'
                WHERE r.endpoint = 'event_odds'
                  AND g.source_event_id IS NOT NULL
                  AND datetime(r.ingested_at) >= datetime(?)
                """,
                (cutoff,),
            ).fetchall()
        }
    return [{"source_event_id": event_id} for event_id in sorted(graded | purchased)]


def cmd_reset_breaker(args: argparse.Namespace) -> int:
    state = breaker_state()
    failures = int(state.get("consecutive_failures") or 0)
    if not failures and not state.get("in_flight"):
        print("The breaker is already clear. Nothing to reset.")
        return 0
    print(f"Clearing breaker: {failures} consecutive failure(s) recorded.")
    if state.get("last_failure"):
        print(f"  last failure: {state['last_failure']}")
    breaker_reset()
    print("Cleared. Unattended capture may spend again.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("status", help="credits, evidence so far, and capture windows")
    subparsers.add_parser("free", help="availability and game context; spends nothing")
    capture = subparsers.add_parser("capture", help="T-60 capture (dry run unless --confirm)")
    capture.add_argument("--confirm", action="store_true", help="actually spend credits")
    subparsers.add_parser("coverage", help="did we flag the players who sat out?")
    auto = subparsers.add_parser("auto", help="unattended: capture whatever is in the band, under hard caps")
    auto.add_argument("--skip-free", action="store_true", help="skip the free refresh step")
    auto.add_argument(
        "--override-daily-cap",
        action="store_true",
        help="waive only the daily ceiling for this run; every other limit still applies",
    )
    subparsers.add_parser("reset-breaker", help="clear the failure breaker after investigating a crash")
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
        "auto": cmd_auto,
        "reset-breaker": cmd_reset_breaker,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
