from __future__ import annotations

import gc
import json
import hashlib
import logging
import os
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from ..config import get_settings, redact_url
from ..db import connect, json_dumps
from ..markets import ALL_MARKETS, MAJOR_MARKETS, MARKET_LABELS, SECONDARY_MARKETS
from .decision_records import store_prediction_decision
from .entity_matching import normalize_name
from .evaluation_integrity import record_evaluation_candidate, refresh_evaluation_provenance_for_sync
from .game_reconciliation import reconcile_games
from .market_baseline import compute_market_consensus_for_sync
from .prop_context import prop_context
from .projections import distribution_stub, project_prop, project_prop_v2, project_prop_v3_1, project_prop_v3_6
from .projection_v3_2 import project_prop_v3_2, store_v3_2_shadow
from .projection_v3_3 import project_prop_v3_3, store_v3_3_shadow
from .projection_v3_4 import project_prop_v3_4, store_v3_4_shadow
from .projection_v3_5 import project_prop_v3_5, store_v3_5_shadow
from .credit_budget import assess_spend
from .queries import latest_sync, odds_quota_state
from .temporal import projection_cutoff


LOGGER = logging.getLogger(__name__)

SOURCE = "the_odds_api"
GAME_MARKETS = ("h2h", "spreads", "totals")
DEFAULT_GAME_MARKETS = ("spreads", "totals")
CORE_MARKETS = ("player_points", "player_rebounds", "player_assists", "player_threes")
REFRESH_MODES = {"core", "core_props_only", "major", "all", "game_context_only", "watchlist_only", "secondary_only", "custom"}
REFRESH_COOLDOWN_MINUTES = 15


@dataclass(frozen=True)
class RefreshOptions:
    market_mode: str = "core"
    include_h2h: bool | None = None
    force: bool = False
    dry_run: bool = False
    confirm_spend_quota: bool = False
    custom_markets: tuple[str, ...] = ()
    # Restrict the refresh to named source events. Refreshing a whole slate to
    # capture the one game inside its T-60 window costs several times what the
    # evidence is worth, which is how a monthly allowance disappears.
    target_event_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class MarketPlan:
    market_mode: str
    player_markets: tuple[str, ...]
    game_markets: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    no_op_reason: str | None = None
    target_event_ids: tuple[str, ...] = ()

    @property
    def market_count(self) -> int:
        return len(self.player_markets) + len(self.game_markets)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bool_or_default(value: bool | None, default: bool) -> bool:
    return default if value is None else bool(value)


def _normalize_options(options: RefreshOptions | dict[str, Any] | None = None) -> RefreshOptions:
    settings = get_settings()
    if isinstance(options, RefreshOptions):
        raw = options
    else:
        payload = options or {}
        raw = RefreshOptions(
            market_mode=str(payload.get("market_mode") or settings.odds_refresh_default_mode or "core"),
            include_h2h=payload.get("include_h2h"),
            force=bool(payload.get("force") or False),
            dry_run=bool(payload.get("dry_run") or False),
            confirm_spend_quota=bool(payload.get("confirm_spend_quota") or False),
            custom_markets=tuple(str(market) for market in (payload.get("custom_markets") or []) if market),
            target_event_ids=tuple(str(event) for event in (payload.get("target_event_ids") or []) if event),
        )
    mode = raw.market_mode if raw.market_mode in REFRESH_MODES else settings.odds_refresh_default_mode
    if mode not in REFRESH_MODES:
        mode = "core"
    return RefreshOptions(
        market_mode=mode,
        include_h2h=raw.include_h2h,
        force=raw.force,
        dry_run=raw.dry_run,
        confirm_spend_quota=raw.confirm_spend_quota,
        custom_markets=raw.custom_markets,
        target_event_ids=raw.target_event_ids,
    )


def _current_event_count() -> int:
    sync = latest_sync(SOURCE, "success") or latest_sync(SOURCE)
    with connect() as conn:
        if sync:
            row = conn.execute(
                "SELECT COUNT(DISTINCT game_id) FROM player_prop_snapshots WHERE sync_run_id = ?",
                (sync["id"],),
            ).fetchone()
            count = int(row[0] or 0)
            if count:
                return count
        row = conn.execute(
            "SELECT COUNT(*) FROM games WHERE source = ? AND status != 'final'",
            (SOURCE,),
        ).fetchone()
        return int(row[0] or 0)


def _watchlist_scope() -> tuple[tuple[str, ...], tuple[str, ...]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT wi.prop_type, g.source_event_id
            FROM watchlist_items wi
            LEFT JOIN games g ON g.id = wi.game_id
            WHERE COALESCE(wi.status, 'active') = 'active'
              AND wi.prop_type IS NOT NULL
            ORDER BY wi.prop_type, g.source_event_id
            """
        ).fetchall()
    markets = tuple(dict.fromkeys(str(row["prop_type"]) for row in rows if row["prop_type"] in ALL_MARKETS))
    event_ids = tuple(dict.fromkeys(str(row["source_event_id"]) for row in rows if row["source_event_id"]))
    return markets, event_ids


def _game_markets(include_h2h: bool) -> tuple[str, ...]:
    return GAME_MARKETS if include_h2h else DEFAULT_GAME_MARKETS


def resolve_market_plan(options: RefreshOptions | dict[str, Any] | None = None) -> MarketPlan:
    settings = get_settings()
    normalized = _normalize_options(options)
    explicit_targets = normalized.target_event_ids
    include_h2h = _bool_or_default(normalized.include_h2h, settings.odds_include_h2h_default)
    warnings: list[str] = []
    target_event_ids: tuple[str, ...] = ()
    if normalized.market_mode == "core":
        player_markets = CORE_MARKETS
        game_markets = _game_markets(include_h2h)
    elif normalized.market_mode == "core_props_only":
        player_markets = CORE_MARKETS
        game_markets = ()
    elif normalized.market_mode == "major":
        player_markets = tuple(MAJOR_MARKETS)
        game_markets = _game_markets(include_h2h)
    elif normalized.market_mode == "all":
        player_markets = tuple(ALL_MARKETS)
        game_markets = _game_markets(include_h2h)
        if not settings.odds_allow_all_mode and not normalized.force:
            warnings.append("All mode requires force=true because it is quota-expensive.")
    elif normalized.market_mode == "game_context_only":
        player_markets = ()
        game_markets = _game_markets(include_h2h)
    elif normalized.market_mode == "secondary_only":
        player_markets = tuple(SECONDARY_MARKETS)
        game_markets = ()
    elif normalized.market_mode == "watchlist_only":
        player_markets, target_event_ids = _watchlist_scope()
        game_markets = ()
        if not player_markets or not target_event_ids:
            return MarketPlan(
                market_mode=normalized.market_mode,
                player_markets=(),
                game_markets=(),
                warnings=("No active watchlist games and supported markets are available to refresh.",),
                no_op_reason="No active watchlist items with a supported game and prop market.",
            )
    else:
        invalid = [market for market in normalized.custom_markets if market not in ALL_MARKETS and market not in GAME_MARKETS]
        if invalid:
            warnings.append(f"Ignoring unsupported custom markets: {', '.join(invalid)}")
        allowed = tuple(dict.fromkeys(market for market in normalized.custom_markets if market in ALL_MARKETS or market in GAME_MARKETS))
        player_markets = tuple(market for market in allowed if market in ALL_MARKETS)
        game_markets = tuple(market for market in allowed if market in GAME_MARKETS)
        if not player_markets and not game_markets:
            return MarketPlan(
                market_mode="custom",
                player_markets=(),
                game_markets=(),
                warnings=tuple(warnings + ["Custom mode has no supported markets."]),
                no_op_reason="No supported custom markets were provided.",
            )
    return MarketPlan(
        market_mode=normalized.market_mode,
        player_markets=player_markets,
        game_markets=game_markets,
        warnings=tuple(warnings),
        # An explicit target list wins over whatever the mode derived, so a capture
        # can pay for the one game inside its window instead of the whole slate.
        target_event_ids=explicit_targets or target_event_ids,
    )


def estimate_refresh(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    options = _normalize_options(payload)
    plan = resolve_market_plan(options)
    event_count = payload.get("event_count") if payload else None
    try:
        event_count_int = int(event_count) if event_count is not None else (len(plan.target_event_ids) if plan.target_event_ids else _current_event_count())
    except (TypeError, ValueError):
        event_count_int = _current_event_count()
    if event_count_int <= 0:
        event_count_int = 0
    regions = ["us"]
    per_event = plan.market_count * len(regions)
    total = per_event * event_count_int
    quota = odds_quota_state()
    remaining = quota.get("remaining")
    used = quota.get("used")
    settings = get_settings()
    warnings = list(plan.warnings)
    if plan.no_op_reason:
        warnings.append(plan.no_op_reason)
    if remaining is None:
        warnings.append("Latest Odds API remaining quota is unknown.")
    elif total > int(remaining):
        warnings.append("Estimated refresh cost exceeds latest known remaining quota.")
    elif int(remaining) - total < settings.odds_min_requests_remaining:
        warnings.append(f"Estimated refresh would leave fewer than {settings.odds_min_requests_remaining} credits.")
    if options.market_mode == "all" and not settings.odds_allow_all_mode and not options.force:
        warnings.append("Use force=true to run all mode manually.")
    # State what the spend costs the month's evidence budget before it happens.
    budget = assess_spend(
        estimated_credits=total,
        sync_type=plan.market_mode,
        is_capture=bool(plan.target_event_ids),
        include_game_context=bool(plan.game_markets),
    )
    warnings.extend(budget.get("warnings") or [])
    return {
        "market_mode": plan.market_mode,
        "event_count": event_count_int,
        "player_markets": list(plan.player_markets),
        "game_markets": list(plan.game_markets),
        "target_event_ids": list(plan.target_event_ids),
        "regions": regions,
        "estimated_credits_per_event": per_event,
        "estimated_total_credits": total,
        "latest_requests_remaining": remaining,
        "latest_requests_used": used,
        "quota": quota,
        "budget": budget,
        "quota_safe": not any("exceeds" in warning or "fewer than" in warning or "force=true" in warning for warning in warnings),
        "warnings": list(dict.fromkeys(warnings)),
        "no_op": bool(plan.no_op_reason),
        "no_op_reason": plan.no_op_reason,
        "defaults": {
            "default_mode": settings.odds_refresh_default_mode,
            "include_h2h_default": settings.odds_include_h2h_default,
            "min_requests_remaining": settings.odds_min_requests_remaining,
            "allow_all_mode": settings.odds_allow_all_mode,
            "daily_credit_budget": settings.odds_daily_credit_budget,
        },
    }


async def refresh_quota_snapshot() -> dict[str, Any]:
    """Record the current credit balance without spending one.

    The /v4/sports endpoint does not count against the quota but still returns the
    usage headers. Without this the stored balance only moves when a paid refresh
    runs, so a new month's allowance stays invisible and the budget guard keeps
    refusing spends on a reading that is weeks stale.
    """
    settings = get_settings()
    if not settings.has_odds_key:
        return {"status": "skipped", "reason": "No Odds API key is configured.", "remaining": None}
    url = f"{settings.odds_api_base_url}/v4/sports"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(url, params={"apiKey": settings.odds_api_key})
        response.raise_for_status()
    except Exception as exc:
        return {"status": "failed", "reason": redact_url(str(exc)), "remaining": None}
    headers = response.headers
    remaining = headers.get("x-requests-remaining")
    used = headers.get("x-requests-used")
    last = headers.get("x-requests-last")
    if remaining is None:
        return {"status": "failed", "reason": "Response carried no quota headers.", "remaining": None}
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(
              source, sync_type, status, message, started_at, finished_at,
              requests_used, requests_remaining, requests_last, actual_credits, estimated_credits
            ) VALUES (?, 'quota_check', 'success', ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, ?, ?, ?, 0, 0)
            """,
            (
                SOURCE,
                "Free quota check; no credits consumed.",
                int(used) if used is not None else None,
                int(remaining),
                int(last) if last is not None else 0,
            ),
        )
    return {
        "status": "success",
        "remaining": int(remaining),
        "used": int(used) if used is not None else None,
        "credits_spent": int(last) if last is not None else 0,
    }


async def refresh_event_index() -> dict[str, Any]:
    """Put the upcoming slate on the board without buying any odds.

    The /events endpoint returns fixtures with no prices and does not count
    against the quota. Seeding from it is what lets the free ESPN game-context
    job work at all: that job attaches spread and total to games the board
    already knows about, and until now the board only learned about a game when
    a paid capture bought it. Every morning the context job therefore ran a
    slate too early, matched nothing, and the two credits per game that ESPN
    gives away were paid to the odds feed instead.

    Upserts are keyed on (source, source_event_id), so a later paid refresh
    updates these rows rather than duplicating them.
    """
    settings = get_settings()
    if not settings.has_odds_key:
        return {"status": "skipped", "reason": "No Odds API key is configured.", "games_upserted": 0}
    url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(url, params={"apiKey": settings.odds_api_key, "dateFormat": "iso"})
        response.raise_for_status()
        events = response.json()
    except Exception as exc:
        return {"status": "failed", "reason": redact_url(str(exc)), "games_upserted": 0}

    upserted = 0
    for event in events or []:
        if not event.get("id"):
            continue
        _upsert_game(event)
        upserted += 1

    # Recorded as non-ingesting: it carries no props, and a successful run of the
    # trusted source with no props would otherwise be selected as the board and
    # empty it - the exact failure a free quota probe caused once already.
    spent = int(response.headers.get("x-requests-last") or 0)
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO source_sync_runs(
              source, sync_type, status, message, started_at, finished_at, actual_credits, estimated_credits
            ) VALUES (?, 'event_index', 'success', ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 0, 0)
            """,
            (SOURCE, f"Free event index; {upserted} games on the board, no credits consumed."),
        )
    return {"status": "success", "games_upserted": upserted, "credits_spent": spent}


def _assert_refresh_allowed(options: RefreshOptions, event_count: int | None = None) -> dict[str, Any]:
    estimate_payload: dict[str, Any] = {
        "market_mode": options.market_mode,
        "include_h2h": options.include_h2h,
        "force": options.force,
        "custom_markets": list(options.custom_markets),
        # Carried through so the estimate is scoped to what will actually be
        # bought, and so the run records that it was targeted. Dropping it here
        # made every per-game capture look like a full-slate refresh, which is
        # what the board uses to decide whether a run supersedes or accumulates.
        "target_event_ids": list(options.target_event_ids),
    }
    if event_count is not None:
        estimate_payload["event_count"] = event_count
    estimate = estimate_refresh(estimate_payload)
    if estimate["no_op"]:
        return estimate
    if not options.confirm_spend_quota:
        raise RuntimeError("confirm_spend_quota=true is required before any paid Odds API refresh.")
    if not options.force and not estimate["quota_safe"]:
        raise RuntimeError("; ".join(estimate["warnings"]) or "Refresh blocked by quota guardrails.")
    return estimate


def _quota_from_headers(headers: httpx.Headers) -> dict[str, str | None]:
    return {
        "requests_used": headers.get("x-requests-used"),
        "requests_remaining": headers.get("x-requests-remaining"),
        "requests_last": headers.get("x-requests-last"),
    }


def _int_header(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _update_sync_quota(sync_run_id: int, headers: httpx.Headers) -> None:
    used = _int_header(headers.get("x-requests-used"))
    remaining = _int_header(headers.get("x-requests-remaining"))
    last = _int_header(headers.get("x-requests-last"))
    if used is None and remaining is None and last is None:
        return
    with connect() as conn:
        current = conn.execute(
            "SELECT quota_used_before, actual_credits FROM source_sync_runs WHERE id = ?",
            (sync_run_id,),
        ).fetchone()
        inferred_before_used = None if used is None else used - int(last or 0)
        inferred_before_remaining = None if remaining is None else remaining + int(last or 0)
        untracked_gap = 0
        if current and current["quota_used_before"] is None and inferred_before_used is not None:
            previous = conn.execute(
                """
                SELECT requests_used
                FROM source_sync_runs
                WHERE source = ? AND id < ? AND requests_used IS NOT NULL
                ORDER BY id DESC LIMIT 1
                """,
                (SOURCE, sync_run_id),
            ).fetchone()
            if previous and previous["requests_used"] is not None:
                untracked_gap = max(0, inferred_before_used - int(previous["requests_used"]))
        conn.execute(
            """
            UPDATE source_sync_runs
            SET requests_used = COALESCE(?, requests_used),
                requests_remaining = COALESCE(?, requests_remaining),
                requests_last = COALESCE(?, requests_last),
                actual_credits = COALESCE(actual_credits, 0) + COALESCE(?, 0),
                quota_used_before = COALESCE(quota_used_before, ?),
                quota_used_after = COALESCE(?, quota_used_after),
                quota_remaining_before = COALESCE(quota_remaining_before, ?),
                quota_remaining_after = COALESCE(?, quota_remaining_after),
                untracked_quota_gap = CASE
                  WHEN quota_used_before IS NULL THEN MAX(COALESCE(untracked_quota_gap, 0), ?)
                  ELSE COALESCE(untracked_quota_gap, 0)
                END
            WHERE id = ?
            """,
            (used, remaining, last, last, inferred_before_used, used, inferred_before_remaining, remaining, untracked_gap, sync_run_id),
        )


def _refresh_fingerprint(plan: MarketPlan, event_ids: list[str]) -> str:
    payload = {
        "source": SOURCE,
        "mode": plan.market_mode,
        "events": sorted(event_ids),
        "player_markets": sorted(plan.player_markets),
        "game_markets": sorted(plan.game_markets),
    }
    return hashlib.sha256(json_dumps(payload).encode("utf-8")).hexdigest()


def _recent_duplicate(fingerprint: str) -> dict[str, Any] | None:
    # Deliberately counts failed and still-'running' runs, not just successes.
    # This guard exists to stop repeat spending, and a run that reached the
    # vendor has already been charged for whether or not it finished. Filtering
    # on success alone made every crashed run look novel: one game was bought
    # seven times on identical fingerprints.
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=REFRESH_COOLDOWN_MINUTES)).isoformat()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id, started_at, market_mode, actual_credits
            FROM source_sync_runs
            WHERE source = ? AND status IN ('success', 'running', 'failed')
              AND refresh_fingerprint = ?
              AND datetime(started_at) >= datetime(?)
            ORDER BY id DESC LIMIT 1
            """,
            (SOURCE, fingerprint, cutoff),
        ).fetchone()
    return dict(row) if row else None


# Comfortably longer than the unattended agent's 30-minute tick. When the TTL
# equalled the schedule interval, each lock expired exactly as the next tick
# began, so it never once suppressed a repeat run.
REFRESH_LOCK_TTL_SECONDS = 5400


def _acquire_refresh_lock(ttl_seconds: int = REFRESH_LOCK_TTL_SECONDS) -> tuple[bool, str]:
    owner = f"odds-{os.getpid()}-{time.time_ns()}"
    expires = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    try:
        with connect() as conn:
            conn.execute("DELETE FROM scheduler_locks WHERE datetime(expires_at) <= datetime('now')")
            conn.execute(
                "INSERT INTO scheduler_locks(lock_name, expires_at, owner) VALUES ('odds_refresh', ?, ?)",
                (expires.isoformat(), owner),
            )
        return True, owner
    except sqlite3.IntegrityError:
        # The only failure that genuinely means "someone else holds the lock".
        return False, owner
    # Anything else - the database being unreachable, for instance - propagates.
    # Swallowing it here reported descriptor exhaustion to the operator as
    # "Another Odds refresh is already running", which sent them looking for a
    # phantom concurrent run instead of the real failure.


def _release_refresh_lock(owner: str) -> None:
    # Runs from a finally block, so it must never raise: if it does, it replaces
    # the exception that actually killed the refresh and the real cause is lost.
    try:
        with connect() as conn:
            conn.execute("DELETE FROM scheduler_locks WHERE lock_name = 'odds_refresh' AND owner = ?", (owner,))
    except Exception:
        LOGGER.warning("Could not release the odds refresh lock; it will expire on its own.", exc_info=True)


def _sync_quota_summary(sync_run_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT actual_credits, estimated_credits, quota_used_before, quota_used_after,
                   quota_remaining_before, quota_remaining_after, untracked_quota_gap,
                   refresh_fingerprint, duplicate_of_sync_run_id
            FROM source_sync_runs WHERE id = ?
            """,
            (sync_run_id,),
        ).fetchone()
    return dict(row) if row else {}


def _safe_headers(headers: httpx.Headers) -> dict[str, str]:
    allow = {
        "content-type",
        "x-requests-used",
        "x-requests-remaining",
        "x-requests-last",
        "date",
    }
    return {key: value for key, value in headers.items() if key.lower() in allow}


def _insert_sync_run(
    sync_type: str,
    estimate: dict[str, Any] | None = None,
    *,
    refresh_fingerprint: str | None = None,
    duplicate_of_sync_run_id: int | None = None,
) -> int:
    estimate = estimate or {}
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO source_sync_runs(
              source, sync_type, status, estimated_credits, market_mode, market_count, event_count,
              refresh_fingerprint, duplicate_of_sync_run_id, targeted_event_count, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                SOURCE,
                sync_type,
                "running",
                estimate.get("estimated_total_credits"),
                estimate.get("market_mode"),
                len(estimate.get("player_markets") or []) + len(estimate.get("game_markets") or []),
                estimate.get("event_count"),
                refresh_fingerprint,
                duplicate_of_sync_run_id,
                # Recorded now because _finish_sync_run replaces metadata_json
                # wholesale, so the estimate does not survive to completion.
                len(estimate.get("target_event_ids") or []),
                json_dumps({"estimate": estimate} if estimate else {}),
            ),
        )
        return int(cur.lastrowid)


def _finish_sync_run(sync_run_id: int, status: str, message: str, metadata: dict[str, Any] | None = None) -> None:
    # This is the only thing standing between a crash and a row that says
    # 'running' forever, and it is most needed exactly when the process is out of
    # resources - so it retries once after reclaiming whatever the collector can.
    # Ten paid captures once hung in 'running' because this call needed a
    # database connection at the moment descriptors ran out.
    for attempt in (1, 2):
        try:
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE source_sync_runs
                    SET status = ?, finished_at = CURRENT_TIMESTAMP, message = ?, metadata_json = ?
                    WHERE id = ?
                    """,
                    (status, message, json_dumps(metadata or {}), sync_run_id),
                )
            return
        except Exception:
            if attempt == 1:
                gc.collect()
                continue
            LOGGER.error(
                "Could not record terminal status %r for sync run %s; the reaper will mark it abandoned.",
                status,
                sync_run_id,
                exc_info=True,
            )


# Generous on purpose. A capture takes a minute or two, so anything still
# 'running' after this long is dead - but setting it near the real run duration
# would mark a live run failed and let a second paid refresh overlap it.
STALE_RUN_MINUTES = 90


def reap_stale_sync_runs() -> int:
    """Close out runs that died before they could record their own failure.

    Writing status='failed' needs a database connection, so a failure caused by
    resource exhaustion cannot record itself. Without this, those rows stay
    'running' forever and every consumer that reads the latest sync inherits the
    lie.

    finished_at is derived from started_at rather than stamped with the current
    time: credit accounting buckets a run by date(COALESCE(finished_at,
    started_at)), so stamping "now" would move a hung run's credits onto the day
    of the cleanup and silently eat that day's ceiling.
    """
    with connect() as conn:
        cur = conn.execute(
            """
            UPDATE source_sync_runs
            SET status = 'failed',
                finished_at = datetime(started_at, ?),
                message = 'Abandoned: the process died before it could record a terminal status.'
            WHERE source = ? AND status = 'running'
              AND datetime(started_at) < datetime('now', ?)
            """,
            (f"+{STALE_RUN_MINUTES} minutes", SOURCE, f"-{STALE_RUN_MINUTES} minutes"),
        )
        reaped = int(cur.rowcount or 0)
    if reaped:
        LOGGER.warning("Marked %s abandoned sync run(s) as failed.", reaped)
    return reaped


def _save_raw_response(
    sync_run_id: int,
    endpoint: str,
    request_url: str,
    response: httpx.Response,
) -> int:
    _update_sync_quota(sync_run_id, response.headers)
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO raw_api_responses(
              sync_run_id, source, endpoint, request_url_redacted, status_code,
              response_headers_json, quota_json, response_body, source_updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sync_run_id,
                SOURCE,
                endpoint,
                redact_url(request_url),
                response.status_code,
                json_dumps(_safe_headers(response.headers)),
                json_dumps(_quota_from_headers(response.headers)),
                response.text,
                response.headers.get("date"),
            ),
        )
        return int(cur.lastrowid)


def _upsert_game(event: dict[str, Any]) -> int:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(source, source_event_id, commence_time, home_team, away_team, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source, source_event_id)
            DO UPDATE SET commence_time=excluded.commence_time, home_team=excluded.home_team,
              away_team=excluded.away_team, updated_at=CURRENT_TIMESTAMP
            """,
            (
                SOURCE,
                event["id"],
                event.get("commence_time"),
                event.get("home_team"),
                event.get("away_team"),
            ),
        )
        row = conn.execute(
            "SELECT id FROM games WHERE source = ? AND source_event_id = ?",
            (SOURCE, event["id"]),
        ).fetchone()
        return int(row["id"])


def _upsert_player(name: str) -> int:
    normalized = normalize_name(name)
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id
            FROM players
            WHERE normalized_name = ? AND sport = 'WNBA'
            ORDER BY CASE WHEN team_id IS NULL THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (normalized,),
        ).fetchone()
        if row:
            return int(row["id"])
        conn.execute(
            "INSERT OR IGNORE INTO players(name, sport, normalized_name) VALUES (?, 'WNBA', ?)",
            (name, normalized),
        )
        row = conn.execute(
            "SELECT id FROM players WHERE normalized_name = ? AND sport = 'WNBA' AND team_id IS NULL",
            (normalized,),
        ).fetchone()
        return int(row["id"])


def _upsert_bookmaker(bookmaker: dict[str, Any]) -> int:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO bookmakers(source, bookmaker_key, title)
            VALUES (?, ?, ?)
            ON CONFLICT(source, bookmaker_key) DO UPDATE SET title=excluded.title
            """,
            (SOURCE, bookmaker.get("key"), bookmaker.get("title") or bookmaker.get("key")),
        )
        row = conn.execute(
            "SELECT id FROM bookmakers WHERE source = ? AND bookmaker_key = ?",
            (SOURCE, bookmaker.get("key")),
        ).fetchone()
        return int(row["id"])


def _seed_market_table() -> None:
    with connect() as conn:
        for market_key in ALL_MARKETS:
            tier = "major" if market_key in MAJOR_MARKETS else "secondary"
            conn.execute(
                """
                INSERT INTO player_prop_markets(market_key, market_label, market_tier)
                VALUES (?, ?, ?)
                ON CONFLICT(market_key) DO UPDATE SET market_label=excluded.market_label, market_tier=excluded.market_tier
                """,
                (market_key, MARKET_LABELS.get(market_key, market_key), tier),
            )


def _insert_projection(prop_snapshot_id: int) -> None:
    with connect() as conn:
        snapshot = conn.execute(
            """
            SELECT pps.*,g.home_team,g.away_team,g.commence_time,g.game_date,g.status AS game_status
            FROM player_prop_snapshots pps
            JOIN games g ON g.id=pps.game_id
            WHERE pps.id=?
            """,
            (prop_snapshot_id,),
        ).fetchone()
        if snapshot is None:
            return
        snapshot_dict = dict(snapshot)
        cutoff = projection_cutoff(snapshot_dict)["feature_cutoff"]
        context = prop_context(snapshot_dict, as_of=cutoff)
        projection = project_prop(snapshot_dict, context=context)
        shadow_v2 = project_prop_v2(snapshot_dict, context=context)
        shadow_v3_1 = project_prop_v3_1(snapshot_dict, context=context)
        shadow_v3_2 = project_prop_v3_2(snapshot_dict, context=context)
        shadow_v3_3 = project_prop_v3_3(snapshot_dict, context=context)
        shadow_v3_4 = project_prop_v3_4(snapshot_dict, context=context)
        shadow_v3_5 = project_prop_v3_5(snapshot_dict, context=context, base_result=shadow_v3_4)
        shadow_v3_6 = project_prop_v3_6(snapshot_dict, context=context)
        cur = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over,
              prob_under, fair_line, confidence, inputs_hash, projected_minutes,
              season_rate, last5_rate, last10_rate, probability_more, probability_less,
              raw_probability_more, raw_probability_less,
              empirical_probability_more, empirical_probability_less,
              calibrated_probability_more, calibrated_probability_less,
              probability_calibration_profile_id,
              as_of_time, feature_cutoff_time, feature_set_version,
              source_sync_run_id, context_snapshot_json,
              drivers_json, risks_json, missing_data_json, evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prop_snapshot_id,
                projection.model_version,
                projection.projected_mean,
                projection.projected_median,
                projection.prob_over,
                projection.prob_under,
                projection.fair_line,
                projection.confidence,
                projection.inputs_hash,
                projection.projected_minutes,
                projection.season_rate,
                projection.last5_rate,
                projection.last10_rate,
                projection.probability_more,
                projection.probability_less,
                projection.raw_probability_more,
                projection.raw_probability_less,
                projection.empirical_probability_more,
                projection.empirical_probability_less,
                projection.calibrated_probability_more,
                projection.calibrated_probability_less,
                projection.probability_calibration_profile_id,
                (projection.evidence.get("projection_provenance") or {}).get("as_of"),
                (projection.evidence.get("projection_provenance") or {}).get("feature_cutoff"),
                (projection.evidence.get("projection_provenance") or {}).get("feature_set_version"),
                snapshot_dict.get("sync_run_id"),
                json_dumps(context),
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
                json_dumps(projection.missing_data),
                json_dumps(projection.evidence),
            ),
        )
        projection_id = int(cur.lastrowid)
        if shadow_v3_2 is not None:
            comparison_probability = shadow_v3_2.evidence.setdefault("probability_model", {})
            comparison_probability["current_empirical_hybrid_more"] = projection.empirical_probability_more
            comparison_probability["current_empirical_hybrid_less"] = projection.empirical_probability_less
        if shadow_v3_3 is not None:
            comparison_probability = shadow_v3_3.evidence.setdefault("probability_model", {})
            comparison_probability["current_empirical_hybrid_more"] = projection.empirical_probability_more
            comparison_probability["current_empirical_hybrid_less"] = projection.empirical_probability_less
        if shadow_v3_4 is not None:
            comparison_probability = shadow_v3_4.evidence.setdefault("probability_model", {})
            comparison_probability["current_empirical_hybrid_more"] = projection.empirical_probability_more
            comparison_probability["current_empirical_hybrid_less"] = projection.empirical_probability_less
        if shadow_v3_5 is not None:
            comparison_probability = shadow_v3_5.evidence.setdefault("probability_model", {})
            comparison_probability["current_empirical_hybrid_more"] = projection.empirical_probability_more
            comparison_probability["current_empirical_hybrid_less"] = projection.empirical_probability_less
        if shadow_v2 is not None:
            conn.execute(
                """
                INSERT INTO shadow_projection_snapshots(
                  prop_snapshot_id, model_version, projected_mean, probability_more,
                  probability_less, confidence, label, side, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prop_snapshot_id,
                    shadow_v2.model_version,
                    shadow_v2.projected_mean,
                    shadow_v2.probability_more,
                    shadow_v2.probability_less,
                    shadow_v2.confidence,
                    shadow_v2.label,
                    shadow_v2.side,
                    json_dumps(shadow_v2.evidence),
                ),
            )
        if shadow_v3_1 is not None:
            conn.execute(
                """
                INSERT INTO shadow_projection_snapshots(
                  prop_snapshot_id, model_version, projected_mean, probability_more,
                  probability_less, confidence, label, side, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prop_snapshot_id,
                    shadow_v3_1.model_version,
                    shadow_v3_1.projected_mean,
                    shadow_v3_1.probability_more,
                    shadow_v3_1.probability_less,
                    shadow_v3_1.confidence,
                    shadow_v3_1.label,
                    shadow_v3_1.side,
                    json_dumps(shadow_v3_1.evidence),
                ),
            )
        if shadow_v3_6 is not None:
            conn.execute(
                """
                INSERT INTO shadow_projection_snapshots(
                  prop_snapshot_id, model_version, projected_mean, probability_more,
                  probability_less, confidence, label, side, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prop_snapshot_id,
                    shadow_v3_6.model_version,
                    shadow_v3_6.projected_mean,
                    shadow_v3_6.probability_more,
                    shadow_v3_6.probability_less,
                    shadow_v3_6.confidence,
                    shadow_v3_6.label,
                    shadow_v3_6.side,
                    json_dumps(shadow_v3_6.evidence),
                ),
            )
        store_v3_2_shadow(prop_snapshot_id, shadow_v3_2, conn=conn)
        store_v3_3_shadow(prop_snapshot_id, shadow_v3_3, conn=conn)
        store_v3_4_shadow(prop_snapshot_id, shadow_v3_4, conn=conn)
        store_v3_5_shadow(prop_snapshot_id, shadow_v3_5, conn=conn)
        recommendation = conn.execute(
            """
            INSERT INTO recommendations(projection_id, label, side, quick_reason, drivers_json, risks_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                projection_id,
                projection.label,
                projection.side,
                projection.quick_reason,
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
            ),
        )
        conn.execute(
            "INSERT INTO confidence_scores(projection_id, score, factors_json) VALUES (?, ?, ?)",
            (
                projection_id,
                projection.confidence,
                json_dumps({"model_version": projection.model_version, "noisy_market": snapshot["prop_type"] not in MAJOR_MARKETS}),
            ),
        )
        conn.execute(
            "INSERT INTO simulation_outputs(projection_id, distribution_json) VALUES (?, ?)",
            (projection_id, json_dumps(distribution_stub(projection.projected_mean, snapshot["line_value"], snapshot["prop_type"]))),
        )
        recommendation_id = int(recommendation.lastrowid)
        store_prediction_decision(
            snapshot=snapshot_dict,
            projection=projection,
            projection_id=projection_id,
            recommendation_id=recommendation_id,
            context=context,
            conn=conn,
        )
    record_evaluation_candidate(
        prop_snapshot_id=prop_snapshot_id,
        projection_id=projection_id,
        recommendation_id=recommendation_id,
    )


def _normalize_event_odds(payload: dict[str, Any], raw_response_id: int, sync_run_id: int | None = None) -> int:
    excluded = {book.lower() for book in get_settings().odds_excluded_bookmakers}
    event = {
        "id": payload["id"],
        "commence_time": payload.get("commence_time"),
        "home_team": payload.get("home_team"),
        "away_team": payload.get("away_team"),
    }
    game_id = _upsert_game(event)
    inserted = 0
    for bookmaker in payload.get("bookmakers", []):
        bookmaker_id = _upsert_bookmaker(bookmaker)
        bookmaker_title = bookmaker.get("title") or bookmaker.get("key") or "Unknown Book"
        if bookmaker_title.lower() in excluded or str(bookmaker.get("key") or "").lower() in excluded:
            continue
        for market in bookmaker.get("markets", []):
            market_key = market.get("key")
            if market_key not in ALL_MARKETS:
                continue
            grouped: dict[tuple[str, float], dict[str, Any]] = {}
            for outcome in market.get("outcomes", []):
                player_name = outcome.get("description") or outcome.get("name")
                point = outcome.get("point")
                if not player_name or point is None:
                    continue
                group = grouped.setdefault((player_name, float(point)), {"over": None, "under": None})
                outcome_name = str(outcome.get("name", "")).lower()
                if outcome_name == "over":
                    group["over"] = outcome.get("price")
                elif outcome_name == "under":
                    group["under"] = outcome.get("price")
            for (player_name, point), prices in grouped.items():
                player_id = _upsert_player(player_name)
                with connect() as conn:
                    cur = conn.execute(
                        """
                        INSERT INTO player_prop_snapshots(
                          source, bookmaker, game_id, player_id, prop_type, line_value, over_price,
                          under_price, market_key, source_updated_at, raw_response_id, sync_run_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            SOURCE,
                            bookmaker_title,
                            game_id,
                            player_id,
                            market_key,
                            point,
                            prices["over"],
                            prices["under"],
                            market_key,
                            market.get("last_update"),
                            raw_response_id,
                            sync_run_id,
                        ),
                    )
                    prop_snapshot_id = int(cur.lastrowid)
                _insert_projection(prop_snapshot_id)
                inserted += 1
    if sync_run_id is not None:
        compute_market_consensus_for_sync(sync_run_id, game_id=game_id)
        refresh_evaluation_provenance_for_sync(sync_run_id, game_id=game_id)
    return inserted


def _normalize_game_odds(payload: dict[str, Any], raw_response_id: int, sync_run_id: int | None = None) -> int:
    event = {
        "id": payload["id"],
        "commence_time": payload.get("commence_time"),
        "home_team": payload.get("home_team"),
        "away_team": payload.get("away_team"),
    }
    game_id = _upsert_game(event)
    inserted = 0
    for bookmaker in payload.get("bookmakers", []):
        bookmaker_id = _upsert_bookmaker(bookmaker)
        for market in bookmaker.get("markets", []):
            market_key = market.get("key")
            if market_key not in GAME_MARKETS:
                continue
            for outcome in market.get("outcomes", []):
                outcome_name = outcome.get("name")
                if not outcome_name:
                    continue
                with connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO game_odds_snapshots(
                          game_id, bookmaker_id, market_key, outcome_name, price, point,
                          source_updated_at, raw_response_id, sync_run_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            game_id,
                            bookmaker_id,
                            market_key,
                            outcome_name,
                            outcome.get("price"),
                            outcome.get("point"),
                            market.get("last_update"),
                            raw_response_id,
                            sync_run_id,
                        ),
                    )
                inserted += 1
    return inserted


async def refresh_today(options: RefreshOptions | dict[str, Any] | None = None) -> dict[str, Any]:
    options = _normalize_options(options)
    plan = resolve_market_plan(options)
    if options.dry_run or plan.no_op_reason:
        estimate = estimate_refresh(
            {
                "market_mode": options.market_mode,
                "include_h2h": options.include_h2h,
                "force": options.force,
                "confirm_spend_quota": options.confirm_spend_quota,
                "custom_markets": list(options.custom_markets),
            }
        )
        return {"status": "dry_run" if options.dry_run else "skipped", "planned": estimate, "warnings": estimate["warnings"]}

    _seed_market_table()
    # Before anything reads run history - the duplicate guard and the credit
    # ledger both do - settle any run that died without recording it.
    reap_stale_sync_runs()
    preflight = _assert_refresh_allowed(options)
    settings = get_settings()
    if not settings.has_odds_key:
        raise RuntimeError("ODDS_API_KEY is missing. Add it to .env.local before refreshing data.")
    locked, lock_owner = _acquire_refresh_lock()
    if not locked:
        raise RuntimeError("Another Odds refresh is already running. Wait for it to finish before retrying.")
    sync_run_id = _insert_sync_run("today", preflight)
    events_inserted = 0
    props_inserted = 0
    game_odds_inserted = 0
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            events_params = {"apiKey": settings.odds_api_key, "dateFormat": "iso"}
            events_url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events"
            events_response = await client.get(events_url, params=events_params)
            _save_raw_response(sync_run_id, "events", str(events_response.request.url), events_response)
            events_response.raise_for_status()
            events = events_response.json()
            if plan.target_event_ids:
                target_ids = set(plan.target_event_ids)
                events = [event for event in events if str(event.get("id")) in target_ids]
            event_ids = [str(event.get("id")) for event in events if event.get("id")]
            fingerprint = _refresh_fingerprint(plan, event_ids)
            duplicate = _recent_duplicate(fingerprint)
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE source_sync_runs
                    SET refresh_fingerprint = ?, duplicate_of_sync_run_id = ?, event_count = ?
                    WHERE id = ?
                    """,
                    (fingerprint, int(duplicate["id"]) if duplicate else None, len(events), sync_run_id),
                )
            if duplicate and not options.force:
                _finish_sync_run(
                    sync_run_id,
                    "skipped",
                    f"Duplicate refresh blocked by {REFRESH_COOLDOWN_MINUTES}-minute cooldown.",
                    {"duplicate_of_sync_run_id": duplicate["id"], "fingerprint": fingerprint},
                )
                return {
                    "status": "skipped",
                    "sync_run_id": sync_run_id,
                    "reason": "duplicate_refresh_cooldown",
                    "duplicate_of_sync_run_id": duplicate["id"],
                    "cooldown_minutes": REFRESH_COOLDOWN_MINUTES,
                    "planned": {**preflight, "event_count": len(events)},
                    "warnings": [
                        f"The same events and markets were refreshed within {REFRESH_COOLDOWN_MINUTES} minutes. Use force=true only when a repeat is intentional."
                    ],
                }
            for event in events:
                _upsert_game(event)
                events_inserted += 1

            actual_estimate = _assert_refresh_allowed(options, event_count=len(events))
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE source_sync_runs
                    SET estimated_credits = ?, market_mode = ?, market_count = ?, event_count = ?, metadata_json = ?
                    WHERE id = ?
                    """,
                    (
                        actual_estimate["estimated_total_credits"],
                        actual_estimate["market_mode"],
                        len(actual_estimate["player_markets"]) + len(actual_estimate["game_markets"]),
                        len(events),
                        json_dumps({"estimate": actual_estimate}),
                        sync_run_id,
                    ),
                )

            markets = ",".join(plan.player_markets)
            for event in events:
                odds_url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events/{event['id']}/odds"
                response = None
                raw_id = None
                game_odds_response = None
                game_raw_id = None
                if markets:
                    odds_params = {
                        "apiKey": settings.odds_api_key,
                        "regions": "us",
                        "markets": markets,
                        "oddsFormat": "american",
                        "dateFormat": "iso",
                    }
                    response = await client.get(odds_url, params=odds_params)
                    raw_id = _save_raw_response(sync_run_id, "event_odds", str(response.request.url), response)

                if plan.game_markets:
                    game_odds_params = {
                        "apiKey": settings.odds_api_key,
                        "regions": "us",
                        "markets": ",".join(plan.game_markets),
                        "oddsFormat": "american",
                        "dateFormat": "iso",
                    }
                    game_odds_response = await client.get(odds_url, params=game_odds_params)
                    game_raw_id = _save_raw_response(sync_run_id, "event_game_odds", str(game_odds_response.request.url), game_odds_response)

                if game_odds_response is not None:
                    if game_odds_response.status_code == 422:
                        pass
                    else:
                        game_odds_response.raise_for_status()
                        game_odds_inserted += _normalize_game_odds(game_odds_response.json(), game_raw_id, sync_run_id)

                if response is not None:
                    if response.status_code == 422:
                        continue
                    response.raise_for_status()
                    props_inserted += _normalize_event_odds(response.json(), raw_id, sync_run_id)

        reconciliation = reconcile_games()
        quota = _sync_quota_summary(sync_run_id)
        _finish_sync_run(
            sync_run_id,
            "success",
            f"Pulled {events_inserted} events, {props_inserted} prop snapshots, and {game_odds_inserted} game odds rows.",
            {
                "events_inserted": events_inserted,
                "props_inserted": props_inserted,
                "game_odds_inserted": game_odds_inserted,
                "market_mode": plan.market_mode,
                "player_markets": list(plan.player_markets),
                "game_markets": list(plan.game_markets),
                "estimated_credits": len(events) * plan.market_count,
                "quota": quota,
                "duplicate_refresh": bool(quota.get("duplicate_of_sync_run_id")),
                "reconciliation": reconciliation,
            },
        )
        return {
            "sync_run_id": sync_run_id,
            "events_inserted": events_inserted,
            "props_inserted": props_inserted,
            "game_odds_inserted": game_odds_inserted,
            "market_mode": plan.market_mode,
            "player_markets": list(plan.player_markets),
            "game_markets": list(plan.game_markets),
            "estimated_credits": len(events) * plan.market_count,
            "actual_credits": quota.get("actual_credits"),
            "quota": quota,
            "duplicate_refresh": bool(quota.get("duplicate_of_sync_run_id")),
            "warnings": list(plan.warnings),
            "reconciliation": reconciliation,
        }
    except Exception as exc:
        message = redact_url(str(exc))
        _finish_sync_run(sync_run_id, "failed", message)
        raise RuntimeError(message) from exc
    finally:
        _release_refresh_lock(lock_owner)


async def refresh_game(game_id: int, options: RefreshOptions | dict[str, Any] | None = None) -> dict[str, Any]:
    options = _normalize_options(options)
    plan = resolve_market_plan(options)
    if options.dry_run or plan.no_op_reason:
        estimate = estimate_refresh(
            {
                "market_mode": options.market_mode,
                "include_h2h": options.include_h2h,
                "force": options.force,
                "confirm_spend_quota": options.confirm_spend_quota,
                "event_count": 1,
                "custom_markets": list(options.custom_markets),
            }
        )
        return {"status": "dry_run" if options.dry_run else "skipped", "planned": estimate, "warnings": estimate["warnings"]}

    with connect() as conn:
        game = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if game is None:
        raise ValueError("Game not found.")

    reap_stale_sync_runs()
    estimate = _assert_refresh_allowed(options, event_count=1)
    settings = get_settings()
    if not settings.has_odds_key:
        raise RuntimeError("ODDS_API_KEY is missing. Add it to .env.local before refreshing data.")
    locked, lock_owner = _acquire_refresh_lock()
    if not locked:
        raise RuntimeError("Another Odds refresh is already running. Wait for it to finish before retrying.")
    fingerprint = _refresh_fingerprint(plan, [str(game["source_event_id"])])
    duplicate = _recent_duplicate(fingerprint)
    if duplicate and not options.force:
        _release_refresh_lock(lock_owner)
        return {
            "status": "skipped",
            "reason": "duplicate_refresh_cooldown",
            "duplicate_of_sync_run_id": duplicate["id"],
            "cooldown_minutes": REFRESH_COOLDOWN_MINUTES,
            "planned": estimate,
            "warnings": [f"This game and market set was refreshed within {REFRESH_COOLDOWN_MINUTES} minutes."],
        }
    sync_run_id = _insert_sync_run(
        "game",
        estimate,
        refresh_fingerprint=fingerprint,
        duplicate_of_sync_run_id=int(duplicate["id"]) if duplicate else None,
    )
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            odds_url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events/{game['source_event_id']}/odds"
            props_inserted = 0
            game_odds_inserted = 0
            requested_markets = tuple(dict.fromkeys((*plan.player_markets, *plan.game_markets)))
            if requested_markets:
                response = await client.get(
                    odds_url,
                    params={
                        "apiKey": settings.odds_api_key,
                        "regions": "us",
                        "markets": ",".join(requested_markets),
                        "oddsFormat": "american",
                        "dateFormat": "iso",
                    },
                )
                response_type = "event_odds" if plan.player_markets else "event_game_odds"
                raw_id = _save_raw_response(sync_run_id, response_type, str(response.request.url), response)
                if response.status_code != 422:
                    response.raise_for_status()
                    payload = response.json()
                    # Context must exist before projections are generated from this snapshot.
                    if plan.game_markets:
                        game_odds_inserted = _normalize_game_odds(payload, raw_id, sync_run_id)
                    if plan.player_markets:
                        props_inserted = _normalize_event_odds(payload, raw_id, sync_run_id)
        reconciliation = reconcile_games()
        quota = _sync_quota_summary(sync_run_id)
        _finish_sync_run(
            sync_run_id,
            "success",
            f"Pulled {props_inserted} prop snapshots and {game_odds_inserted} game odds rows.",
            {
                "props_inserted": props_inserted,
                "game_odds_inserted": game_odds_inserted,
                "market_mode": plan.market_mode,
                "player_markets": list(plan.player_markets),
                "game_markets": list(plan.game_markets),
                "estimated_credits": plan.market_count,
                "quota": quota,
                "duplicate_refresh": bool(quota.get("duplicate_of_sync_run_id")),
                "reconciliation": reconciliation,
            },
        )
        return {
            "sync_run_id": sync_run_id,
            "props_inserted": props_inserted,
            "game_odds_inserted": game_odds_inserted,
            "market_mode": plan.market_mode,
            "player_markets": list(plan.player_markets),
            "game_markets": list(plan.game_markets),
            "estimated_credits": plan.market_count,
            "actual_credits": quota.get("actual_credits"),
            "quota": quota,
            "duplicate_refresh": bool(quota.get("duplicate_of_sync_run_id")),
            "warnings": list(plan.warnings),
            "reconciliation": reconciliation,
        }
    except Exception as exc:
        message = redact_url(str(exc))
        _finish_sync_run(sync_run_id, "failed", message)
        raise RuntimeError(message) from exc
    finally:
        _release_refresh_lock(lock_owner)
