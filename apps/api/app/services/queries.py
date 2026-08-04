from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import get_settings
from ..db import connect, rows_to_dicts, row_to_dict
from ..markets import MAJOR_MARKETS, MARKET_LABELS
from .board_sources import active_board_source_override, board_source_status
from .calibration import calibrate_recommendation, cluster_family, market_family
from .conviction import conviction_for_evidence
from .entity_matching import match_provenance
from .injuries import injuries_status
from .market_baseline import market_consensus_for_prop
from .player_splits import player_logs
from .prop_context import prop_context
from .readiness import market_readiness
from .stat_math import prop_type_to_stat_key
from .team_repair import team_assignment_provenance
from .model_quality import model_quality_status
from .hermes_edge_analysis import latest_edge_analysis, latest_edge_analysis_compact


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


def _latest_context_refresh_summary() -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                """
                SELECT *
                FROM context_refresh_runs
                WHERE dry_run=0 AND status IN ('success','warning')
                ORDER BY datetime(started_at) DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
        )
    if not row:
        return None
    row["game_ids"] = _loads(row.pop("game_ids_json", None), [])
    row["warnings"] = _loads(row.pop("warnings_json", None), [])
    row["metadata"] = _loads(row.pop("metadata_json", None), {})
    row["include_ai"] = bool(row.get("include_ai"))
    row["dry_run"] = bool(row.get("dry_run"))
    return row


def _context_impacts_for_prop(prop_snapshot_id: int, game_id: int, player_id: int) -> dict[str, Any]:
    latest = _latest_context_refresh_summary()
    with connect() as conn:
        snapshot = row_to_dict(
            conn.execute(
                "SELECT source_updated_at, ingested_at FROM player_prop_snapshots WHERE id=?",
                (prop_snapshot_id,),
            ).fetchone()
        ) or {}
    coverage = _context_coverage_status(
        latest,
        game_id,
        snapshot.get("source_updated_at") or snapshot.get("ingested_at"),
    )
    if not latest:
        return {"latest_run": None, "prop_impacts": [], "context_review": _context_review_summary([], coverage=coverage)}
    with connect() as conn:
        impacts = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM context_prop_impacts
                WHERE context_run_id = ?
                  AND (prop_snapshot_id = ? OR (game_id = ? AND player_id = ?))
                ORDER BY CASE severity WHEN 'danger' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END, id ASC
                """,
                (latest["id"], prop_snapshot_id, game_id, player_id),
            ).fetchall()
        )
    for impact in impacts:
        impact["metadata"] = _loads(impact.pop("metadata_json", None), {})
    return {"latest_run": latest, "prop_impacts": impacts, "context_review": _context_review_summary(impacts, latest, coverage)}


def _context_source_label(url: str | None, latest: dict[str, Any] | None = None) -> str | None:
    if not url:
        return None
    hermes = ((latest or {}).get("metadata") or {}).get("hermes") or {}
    output = hermes.get("output") or {}
    for source in output.get("sources_checked") or []:
        if isinstance(source, dict) and source.get("url") == url:
            return source.get("label") or url
    return url


def _context_coverage_status(
    latest: dict[str, Any] | None,
    game_id: int | None,
    board_timestamp: str | None,
) -> dict[str, Any]:
    if not latest or game_id is None or int(game_id) not in {int(value) for value in (latest.get("game_ids") or [])}:
        return {
            "status": "missing",
            "age_minutes": None,
            "covered_game_id": None,
            "latest_board_timestamp": board_timestamp,
            "refresh_recommended": True,
        }
    run_time = _parse_datetime(latest.get("finished_at") or latest.get("started_at"))
    board_time = _parse_datetime(board_timestamp)
    now = datetime.now(timezone.utc)
    age_minutes = int(max(0, (now - run_time).total_seconds()) // 60) if run_time else None
    stale = (
        run_time is None
        or (board_time is not None and run_time < board_time)
        or (age_minutes is not None and age_minutes > get_settings().context_freshness_minutes)
    )
    return {
        "status": "stale" if stale else "clean",
        "age_minutes": age_minutes,
        "covered_game_id": int(game_id),
        "latest_board_timestamp": board_timestamp,
        "refresh_recommended": stale,
    }


def _context_review_summary(
    impacts: list[dict[str, Any]],
    latest: dict[str, Any] | None = None,
    coverage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    hermes_impacts = [impact for impact in impacts if str(impact.get("impact_type") or "").startswith("hermes_")]
    warning_impacts = [impact for impact in impacts if impact.get("severity") in {"warning", "danger"}]
    status = str((coverage or {}).get("status") or ("clean" if latest else "missing"))
    if status not in {"missing", "stale"} and any(impact.get("severity") == "danger" for impact in impacts):
        status = "needs_review"
    elif status not in {"missing", "stale"} and warning_impacts:
        status = "warning"
    sources: dict[str, dict[str, str]] = {}
    for impact in impacts:
        metadata = impact.get("metadata") or {}
        url = metadata.get("source_url")
        if url:
            sources[str(url)] = {"label": str(_context_source_label(str(url), latest) or url), "url": str(url)}
    return {
        "context_review_status": status,
        "hermes_warning_count": sum(1 for impact in hermes_impacts if impact.get("impact_type") == "hermes_ready_edge_warning"),
        "hermes_role_note_count": sum(1 for impact in hermes_impacts if impact.get("impact_type") == "hermes_role_shift"),
        "warning_count": len(warning_impacts),
        "messages": [str(impact.get("message") or "") for impact in warning_impacts[:3] if impact.get("message")],
        "sources": list(sources.values()),
        "age_minutes": (coverage or {}).get("age_minutes"),
        "covered_game_id": (coverage or {}).get("covered_game_id"),
        "latest_board_timestamp": (coverage or {}).get("latest_board_timestamp"),
        "refresh_recommended": bool((coverage or {}).get("refresh_recommended")),
    }


def _context_impacts_for_latest_run() -> tuple[dict[str, Any] | None, dict[int, list[dict[str, Any]]], dict[tuple[int, int], list[dict[str, Any]]]]:
    latest = _latest_context_refresh_summary()
    if not latest:
        return None, {}, {}
    with connect() as conn:
        impacts = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM context_prop_impacts
                WHERE context_run_id = ?
                ORDER BY CASE severity WHEN 'danger' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END, id ASC
                """,
                (latest["id"],),
            ).fetchall()
        )
    by_prop: dict[int, list[dict[str, Any]]] = {}
    by_player: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for impact in impacts:
        impact["metadata"] = _loads(impact.pop("metadata_json", None), {})
        if impact.get("prop_snapshot_id") is not None:
            by_prop.setdefault(int(impact["prop_snapshot_id"]), []).append(impact)
        if impact.get("game_id") is not None and impact.get("player_id") is not None:
            by_player.setdefault((int(impact["game_id"]), int(impact["player_id"])), []).append(impact)
    return latest, by_prop, by_player


def _context_review_for_offer(
    prop_snapshot_id: int | None,
    game_id: int | None,
    player_id: int | None,
    latest: dict[str, Any] | None,
    impacts_by_prop: dict[int, list[dict[str, Any]]],
    impacts_by_player: dict[tuple[int, int], list[dict[str, Any]]],
    board_timestamp: str | None = None,
) -> dict[str, Any]:
    impacts: list[dict[str, Any]] = []
    if prop_snapshot_id is not None:
        impacts.extend(impacts_by_prop.get(int(prop_snapshot_id), []))
    if game_id is not None and player_id is not None:
        for impact in impacts_by_player.get((int(game_id), int(player_id)), []):
            if impact not in impacts:
                impacts.append(impact)
    return _context_review_summary(impacts, latest, _context_coverage_status(latest, game_id, board_timestamp))


# Sync types that record something about the account rather than ingesting data.
# They must never be mistaken for the latest board: a free quota probe is a
# successful run of the trusted source that carries no props, and selecting it
# empties the board entirely.
NON_INGESTING_SYNC_TYPES = ("quota_check", "event_index")

# How far back the board will reach to gather other runs covering the same
# slate. Wide enough for a slate bought game by game across an afternoon, or a
# batch of targeted refreshes done in one sitting; short enough that a previous
# day's captures never join the current board.
BOARD_UNION_LOOKBACK_HOURS = 24


def latest_sync(source: str | None = None, status: str | None = None) -> dict[str, Any] | None:
    # A run that never reached a terminal status is not "the latest state" - it
    # is a run that died without being able to say so. Ten of them once sat in
    # 'running' forever and the Settings page reported the newest as an
    # in-flight refresh hours after the process was gone. An explicit status
    # argument still wins, so callers can ask for 'running' deliberately.
    exclude = " AND COALESCE(sync_type,'') NOT IN ({})".format(
        ",".join("?" for _ in NON_INGESTING_SYNC_TYPES)
    )
    if not status:
        exclude += " AND status IN ('success','failed')"
    with connect() as conn:
        if source and status:
            row = conn.execute(
                f"SELECT * FROM source_sync_runs WHERE source = ? AND status = ?{exclude} ORDER BY id DESC LIMIT 1",
                (source, status, *NON_INGESTING_SYNC_TYPES),
            ).fetchone()
            return row_to_dict(row)
        if source:
            row = conn.execute(
                f"SELECT * FROM source_sync_runs WHERE source = ?{exclude} ORDER BY id DESC LIMIT 1",
                (source, *NON_INGESTING_SYNC_TYPES),
            ).fetchone()
            return row_to_dict(row)
        if status:
            row = conn.execute(
                f"SELECT * FROM source_sync_runs WHERE status = ?{exclude} ORDER BY id DESC LIMIT 1",
                (status, *NON_INGESTING_SYNC_TYPES),
            ).fetchone()
            return row_to_dict(row)
        row = conn.execute(
            "SELECT * FROM source_sync_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return row_to_dict(row)


def _metadata(sync: dict[str, Any] | None) -> dict[str, Any]:
    if not sync:
        return {}
    return _loads(sync.get("metadata_json"), {})


def _next_repair_action(coverage: dict[str, Any]) -> str:
    sync = coverage.get("sync") or {}
    identity = coverage.get("identity") or {}
    availability = coverage.get("availability") or {}
    game = coverage.get("gameEnvironment") or {}
    readiness = coverage.get("readiness") or {}
    if sync.get("legacy_fallback_active"):
        return "Run a fresh odds refresh to sync-tag the current board."
    if int(identity.get("low_confidence_markets") or 0) or int(identity.get("unmatched_markets") or 0):
        return "Review identity matches for current-board players."
    if int(availability.get("unknown_or_missing_markets") or 0) or int(availability.get("stale_markets") or 0):
        return "Add or refresh current-board availability statuses."
    if int(game.get("missing_spread_or_total_markets") or 0):
        return "Refresh game odds context or confirm spread/total coverage is unavailable."
    if int(readiness.get("actionable_markets") or 0):
        return "Current board is ready for watchlist and line-movement work."
    return "Refresh current board and review readiness warnings."


def _app_timezone() -> ZoneInfo:
    value = os.getenv("APP_TIMEZONE", "America/Chicago")
    try:
        return ZoneInfo(value)
    except ZoneInfoNotFoundError:
        return ZoneInfo("America/Chicago")


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _local_date(value: str | None, tz: ZoneInfo) -> str | None:
    parsed = _parse_datetime(value)
    if parsed is None:
        return str(value)[:10] if value else None
    return parsed.astimezone(tz).date().isoformat()


def settings_status(has_odds_key: bool, bridge_status: dict[str, Any], hermes_status: dict[str, Any] | None = None) -> dict[str, Any]:
    odds_sync = latest_sync("the_odds_api")
    quota = odds_quota_state()
    stats_sync = latest_sync("espn")
    stats_metadata = _metadata(stats_sync)
    injury_status = injuries_status()
    coverage = model_readiness_coverage()
    quality = model_quality_status()
    return {
        "oddsApi": {
            "configured": has_odds_key,
            "sportKey": "basketball_wnba",
            "lastSync": odds_sync,
            "lastStatus": odds_sync.get("status") if odds_sync else None,
            "requestsUsed": quota.get("used"),
            "requestsRemaining": quota.get("remaining"),
            "quota": quota,
            "requestsLast": odds_sync.get("requests_last") if odds_sync else None,
            "lastMarketMode": odds_sync.get("market_mode") if odds_sync else None,
            "lastEstimatedCredits": odds_sync.get("estimated_credits") if odds_sync else None,
            "lastMarketCount": odds_sync.get("market_count") if odds_sync else None,
            "lastEventCount": odds_sync.get("event_count") if odds_sync else None,
            "excludedBookmakers": list(get_settings().odds_excluded_bookmakers),
        },
        "stats": {
            "source": "espn",
            "lastSync": stats_sync,
            "lastStatus": stats_sync.get("status") if stats_sync else None,
            "gamesUpdated": stats_metadata.get("games_upserted"),
            "playerLogsUpdated": stats_metadata.get("logs_upserted"),
        },
        "injuries": {
            "source": injury_status["source"],
            "latestReport": injury_status["latestReport"],
            "playersCovered": injury_status["playersCovered"],
            "staleOrMissingCount": injury_status["staleOrMissingCount"],
            "availabilityDefaultPolicy": get_settings().availability_default_policy,
        },
        "context": {
            "opponentContext": "espn_player_logs",
            "gameContext": "game_odds_snapshots",
            "coverageNote": "Context is team-level and only uses stored ESPN/odds data.",
            "preGameRefresh": _latest_context_refresh_summary(),
        },
        "coverage": coverage,
        "modelQuality": quality,
        "currentBoardReadiness": {
            "coverage": coverage,
            "nextRepairAction": _next_repair_action(coverage),
        },
        "boardSource": board_source_status(),
        "database": {"connected": True},
        "bridge": bridge_status,
        "hermes": hermes_status
        or {
            "enabled": False,
            "available": False,
            "status": "unknown",
            "detail": "Hermes status was not checked.",
        },
    }


BOARD_STALE_WARNING_MINUTES = 12 * 60


def _board_staleness(age_minutes: int | None, past_games: int, upcoming_games: int) -> dict[str, Any]:
    """Describe whether the loaded board still represents an actionable slate."""
    if age_minutes is None:
        return {
            "level": "warning",
            "status": "unknown",
            "age_minutes": None,
            "past_games": past_games,
            "upcoming_games": upcoming_games,
            "actionable": False,
            "message": "Board age is unknown. Refresh before acting on any edge.",
        }
    if upcoming_games == 0 and past_games:
        return {
            "level": "danger",
            "status": "slate_complete",
            "age_minutes": age_minutes,
            "past_games": past_games,
            "upcoming_games": 0,
            "actionable": False,
            "message": (
                f"Every game on this board has already started. The board is {age_minutes // 60}h old "
                "and is history, not a live slate. Refresh before acting."
            ),
        }
    if age_minutes >= BOARD_STALE_WARNING_MINUTES:
        return {
            "level": "warning",
            "status": "stale",
            "age_minutes": age_minutes,
            "past_games": past_games,
            "upcoming_games": upcoming_games,
            "actionable": upcoming_games > 0,
            "message": f"Board data is {age_minutes // 60}h old. Lines and availability have very likely moved.",
        }
    return {
        "level": "info",
        "status": "fresh",
        "age_minutes": age_minutes,
        "past_games": past_games,
        "upcoming_games": upcoming_games,
        "actionable": upcoming_games > 0,
        "message": f"Board data is {age_minutes} minutes old.",
    }


def odds_quota_state() -> dict[str, Any]:
    """Single source of truth for remaining Odds API credits.

    Callers used to disagree: one read the latest *successful* run and another read
    the latest run of any status, so a failed run that exhausted the quota was
    invisible on some surfaces. The most recent run that actually reported a
    remaining count is authoritative regardless of its status.
    """
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                """
                SELECT id, status, started_at, finished_at, requests_used, requests_remaining, message
                FROM source_sync_runs
                WHERE source = 'the_odds_api' AND requests_remaining IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
        )
    if not row:
        return {
            "remaining": None,
            "used": None,
            "source_sync_run_id": None,
            "source_sync_status": None,
            "observed_at": None,
            "exhausted": False,
            "warnings": ["No Odds API sync run has reported a remaining credit count yet."],
        }
    remaining = int(row["requests_remaining"])
    warnings: list[str] = []
    if remaining <= 0:
        warnings.append("The Odds API quota is exhausted. No paid refresh or T-60 capture can run.")
    elif remaining < get_settings().odds_min_requests_remaining:
        warnings.append(
            f"Only {remaining} Odds API credits remain, below the configured floor of "
            f"{get_settings().odds_min_requests_remaining}."
        )
    if str(row.get("status")) == "failed":
        warnings.append(
            f"The most recent credit reading came from failed sync run {row['id']}. Check the run message before refreshing."
        )
    return {
        "remaining": remaining,
        "used": row.get("requests_used"),
        "source_sync_run_id": row.get("id"),
        "source_sync_status": row.get("status"),
        "observed_at": row.get("finished_at") or row.get("started_at"),
        "exhausted": remaining <= 0,
        "warnings": warnings,
    }


def _latest_board_filter_state() -> dict[str, Any]:
    activation = active_board_source_override()
    if activation:
        with connect() as conn:
            sync = row_to_dict(
                conn.execute("SELECT * FROM source_sync_runs WHERE id=?", (activation["source_sync_run_id"],)).fetchone()
            )
    else:
        sync = latest_sync("the_odds_api", "success") or latest_sync("the_odds_api")
    board_source = {
        "source": activation.get("source") if activation else "the_odds_api",
        "label": "Bovada manual fallback" if activation else "The Odds API",
        "trust_level": activation.get("trust_level") if activation else "primary",
        "provisional": bool(activation.get("provisional")) if activation else False,
        "learning_eligible": bool(activation.get("learning_eligible")) if activation else True,
        "activation_id": activation.get("id") if activation else None,
        "supplemental_run_id": activation.get("supplemental_run_id") if activation else None,
        "expires_at": activation.get("expires_at") if activation else None,
        "warnings": _loads(activation.get("warnings_json"), []) if activation else [],
    }
    if not sync:
        return {
            "sync": None,
            "sync_run_ids": [],
            "uses_sync_run": False,
            "legacy_fallback_active": False,
            "filter_column": None,
            "filter_value": None,
            "board_source": board_source,
        }
    with connect() as conn:
        has_sync_rows = (
            conn.execute("SELECT 1 FROM player_prop_snapshots WHERE sync_run_id = ? LIMIT 1", (sync["id"],)).fetchone()
            is not None
        )
        sync_run_ids = [int(sync["id"])]
        if has_sync_rows and not activation:
            # Union every recent successful run, newest per game.
            #
            # This used to be gated on sync_type == 'game', on the assumption
            # that a full 'today' refresh established the board and per-game
            # 'game' refreshes topped it up. Unattended capture invalidated that:
            # it buys one game at a time, each under its own sync_type='today'
            # run, so the gate never fired and every capture REPLACED the board
            # instead of adding to it. A four-game slate showed one game, then
            # flipped to another, silently discarding paid data.
            #
            # The real distinction is whether a run was aimed at named events. A
            # full-slate refresh re-fetches everything, so it supersedes what
            # came before and becomes the boundary. Targeted runs - a 'game'
            # refresh, or a per-game capture - only bought what they named, so
            # they accumulate on top of that boundary. MAX per game_id keeps the
            # freshest capture of each game and nothing older.
            # Only a run that actually ingests can reset the board. Free probes
            # write successful rows carrying nothing, and they fire every few
            # minutes - left in, the boundary was always seconds old and no
            # earlier capture could ever survive it. Three games captured in one
            # evening showed up as one.
            non_ingesting = ("game", *NON_INGESTING_SYNC_TYPES)
            boundary = conn.execute(
                """
                SELECT id
                FROM source_sync_runs
                WHERE source = 'the_odds_api'
                  AND COALESCE(sync_type,'') NOT IN ({})
                  AND COALESCE(targeted_event_count, 0) = 0
                  AND id <= ?
                ORDER BY id DESC
                LIMIT 1
                """.format(",".join("?" for _ in non_ingesting)),
                (*non_ingesting, sync["id"]),
            ).fetchone()
            floor_id = int(boundary["id"]) if boundary else 0
            rows = conn.execute(
                """
                SELECT MAX(sr.id) AS sync_run_id
                FROM source_sync_runs sr
                JOIN player_prop_snapshots pps ON pps.sync_run_id = sr.id
                WHERE sr.source = 'the_odds_api'
                  AND sr.status = 'success'
                  AND sr.id <= ?
                  AND sr.id >= ?
                  AND datetime(sr.started_at) > datetime(?, ?)
                GROUP BY pps.game_id
                ORDER BY sync_run_id
                """,
                (sync["id"], floor_id, sync["started_at"], f"-{BOARD_UNION_LOOKBACK_HOURS} hours"),
            ).fetchall()
            if rows:
                sync_run_ids = sorted({int(row["sync_run_id"]) for row in rows} | {int(sync["id"])})
    return {
        "sync": sync,
        "sync_run_ids": sync_run_ids,
        "uses_sync_run": has_sync_rows,
        "legacy_fallback_active": not has_sync_rows,
        "filter_column": "sync_run_ids" if has_sync_rows and len(sync_run_ids) > 1 else "sync_run_id" if has_sync_rows else "ingested_at",
        "filter_value": sync_run_ids if has_sync_rows else sync["started_at"],
        "board_source": board_source,
    }


def dashboard(include_secondary: bool = False) -> dict[str, Any]:
    filter_state = _latest_board_filter_state()
    sync = filter_state["sync"]
    markets = None if include_secondary else MAJOR_MARKETS
    excluded_books = list(get_settings().odds_excluded_bookmakers)
    clauses: list[str] = []
    params: list[Any] = []
    latest_props_join_filter = ""
    games_params: list[Any] = []
    if sync:
        if filter_state["uses_sync_run"]:
            sync_run_ids = filter_state["sync_run_ids"]
            placeholders = ",".join("?" for _ in sync_run_ids)
            clauses.append(f"pps.sync_run_id IN ({placeholders})")
            params.extend(sync_run_ids)
            latest_props_join_filter = f"AND pps.sync_run_id IN ({placeholders})"
            games_params.extend(sync_run_ids)
        else:
            clauses.append("pps.ingested_at >= ?")
            params.append(sync["started_at"])
            latest_props_join_filter = "AND pps.ingested_at >= ?"
            games_params.append(sync["started_at"])
    if markets:
        clauses.append(f"pps.prop_type IN ({','.join('?' for _ in markets)})")
        params.extend(markets)
    if excluded_books:
        placeholders = ",".join("?" for _ in excluded_books)
        clauses.append(f"pps.bookmaker NOT IN ({placeholders})")
        params.extend(excluded_books)
        latest_props_join_filter += f" AND pps.bookmaker NOT IN ({placeholders})"
        games_params.extend(excluded_books)
    market_filter = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with connect() as conn:
        games = rows_to_dicts(
            conn.execute(
                f"""
                SELECT g.*,
                  COUNT(DISTINCT pps.id) AS prop_count,
                  MAX(pps.ingested_at) AS props_updated_at
                FROM games g
                LEFT JOIN player_prop_snapshots pps ON pps.game_id = g.id {latest_props_join_filter}
                GROUP BY g.id
                HAVING prop_count > 0
                ORDER BY g.commence_time ASC
                """,
                games_params,
            ).fetchall()
        )
        props = rows_to_dicts(
            conn.execute(
                f"""
                WITH latest_props AS (
                  SELECT MAX(id) AS id
                  FROM player_prop_snapshots pps
                  {market_filter}
                  GROUP BY game_id, player_id, prop_type, line_value, bookmaker
                ),
                latest_projection AS (
                  SELECT MAX(id) AS id, prop_snapshot_id
                  FROM prop_projections
                  GROUP BY prop_snapshot_id
                )
                SELECT
                  pps.id,
                  pps.source,
                  pps.bookmaker,
                  pps.prop_type,
                  pps.line_value,
                  pps.over_price,
                  pps.under_price,
                  pps.source_updated_at,
                  pps.ingested_at,
                  pps.sync_run_id,
                  pps.player_id,
                  p.name AS player_name,
                  g.id AS game_id,
                  g.home_team,
                  g.away_team,
                  g.commence_time,
                  pp.projected_mean,
                  pp.id AS projection_id,
                  pp.projected_median,
                  pp.prob_over,
                  pp.prob_under,
                  pp.fair_line,
                  pp.confidence,
                  pp.inputs_hash,
                  pp.model_version,
                  pp.projected_minutes,
                  pp.season_rate,
                  pp.last5_rate,
                  pp.last10_rate,
                  pp.probability_more,
                  pp.probability_less,
                  pp.missing_data_json AS projection_missing_data_json,
                  pp.evidence_json,
                  r.label,
                  r.id AS recommendation_id,
                  r.side,
                  r.quick_reason,
                  r.drivers_json,
                  r.risks_json
                FROM latest_props lp
                JOIN player_prop_snapshots pps ON pps.id = lp.id
                JOIN players p ON p.id = pps.player_id
                JOIN games g ON g.id = pps.game_id
                LEFT JOIN latest_projection lpp ON lpp.prop_snapshot_id = pps.id
                LEFT JOIN prop_projections pp ON pp.id = lpp.id
                LEFT JOIN recommendations r ON r.projection_id = pp.id
                ORDER BY
                  CASE r.label WHEN 'PLAY' THEN 1 WHEN 'LEAN' THEN 2 WHEN 'PASS' THEN 3 ELSE 4 END,
                  pp.confidence DESC,
                  g.commence_time ASC
                """,
                params,
            ).fetchall()
        )

    for prop in props:
        prop["market_label"] = MARKET_LABELS.get(prop["prop_type"], prop["prop_type"])
        prop["drivers"] = _loads(prop.pop("drivers_json", None), [])
        prop["risks"] = _loads(prop.pop("risks_json", None), [])
        prop["missing_data"] = _loads(prop.pop("projection_missing_data_json", None), [])

    alerts = []
    if sync is None:
        alerts.append({"level": "warning", "message": "No data sync has run yet."})
    elif sync["status"] != "success":
        alerts.append({"level": "danger", "message": f"Last sync failed: {sync['message']}"})
    board_source = filter_state.get("board_source") or {}
    if board_source.get("provisional"):
        alerts.append(
            {
                "level": "warning",
                "message": "Experimental Bovada fallback is active. Lines and projections are provisional and excluded from trusted grading and model learning.",
            }
        )
    if not props:
        alerts.append({"level": "warning", "message": "No major-market prop lines are currently stored."})

    return {
        "sync": sync,
        "sync_run_ids": filter_state["sync_run_ids"],
        "board_source": board_source,
        "games": games,
        "alerts": alerts,
        "props": props,
        "topEdges": [p for p in props if p.get("label") in {"PLAY", "LEAN"}][:8],
        "topPasses": [p for p in props if p.get("label") == "PASS"][:8],
        "marketMode": "all" if include_secondary else "major",
    }


def _side_probability(offer: dict[str, Any]) -> float:
    side = str(offer.get("recommended_side") or offer.get("side") or "").upper()
    if side == "LESS":
        return float(offer.get("prob_less") or offer.get("probability_less") or 0)
    return float(offer.get("prob_more") or offer.get("probability_more") or 0)


def _label_rank(label: str | None) -> int:
    return {"PLAY": 4, "LEAN": 3, "PASS": 2, "AVOID": 1}.get(str(label or "").upper(), 0)


def _offer_sort_key(offer: dict[str, Any]) -> tuple[Any, ...]:
    side = str(offer.get("recommended_side") or "").upper()
    line = float(offer.get("line_value") or 0)
    side_line_score = -line if side == "MORE" else line if side == "LESS" else 0
    updated = offer.get("source_updated_at") or offer.get("ingested_at") or ""
    return (
        _label_rank(offer.get("recommendation")),
        int(offer.get("confidence") or 0),
        _side_probability(offer),
        side_line_score,
        str(updated),
    )


def _projection_block(prop: dict[str, Any]) -> dict[str, Any]:
    evidence = _loads(prop.get("evidence_json"), {})
    raw_model = evidence.get("raw_model") if isinstance(evidence.get("raw_model"), dict) else {}
    calibration = evidence.get("calibration") if isinstance(evidence.get("calibration"), dict) else {}
    raw_label = raw_model.get("recommendation") or calibration.get("original_label") or prop.get("label")
    raw_side = raw_model.get("side") or calibration.get("original_side") or prop.get("side")
    raw_confidence = (
        raw_model.get("confidence")
        if raw_model.get("confidence") is not None
        else calibration.get("original_confidence")
        if calibration.get("original_confidence") is not None
        else prop.get("confidence")
    )
    return {
        "model_version": prop.get("model_version"),
        "projected_mean": prop.get("projected_mean"),
        "projected_minutes": prop.get("projected_minutes"),
        "fair_line": prop.get("fair_line"),
        "season_rate": prop.get("season_rate"),
        "last5_rate": prop.get("last5_rate"),
        "last10_rate": prop.get("last10_rate"),
        "prob_more": prop.get("probability_more") or prop.get("prob_over"),
        "prob_less": prop.get("probability_less") or prop.get("prob_under"),
        "confidence": prop.get("confidence"),
        "recommendation": prop.get("label"),
        "recommended_side": prop.get("side"),
        "quick_reason": prop.get("quick_reason"),
        "drivers": prop.get("drivers") or [],
        "risks": prop.get("risks") or [],
        "missing_data": prop.get("missing_data") or [],
        "raw_recommendation": raw_label,
        "raw_side": raw_side,
        "raw_confidence": raw_confidence,
        "calibrated_model": evidence.get("calibrated_model"),
        "calibration": calibration,
        "minutes_projection": evidence.get("minutes_projection"),
        "minutes_scenarios": evidence.get("minutes_scenarios"),
        "component_projection": evidence.get("component_projection"),
        "role_usage_context": evidence.get("role_usage_context"),
        "mean_adjustments": evidence.get("mean_adjustments"),
        "uncertainty": evidence.get("uncertainty"),
        "projection_diagnostics": evidence.get("projection_diagnostics"),
        "probability_model": evidence.get("probability_model"),
    }


def _offer_from_prop(prop: dict[str, Any]) -> dict[str, Any]:
    projection = _projection_block(prop)
    return {
        "prop_snapshot_id": prop.get("id"),
        "source": prop.get("source"),
        "source_trust": "experimental" if prop.get("source") == "bovada_experimental" else "primary",
        "provisional": prop.get("source") == "bovada_experimental",
        "learning_eligible": prop.get("source") == "the_odds_api",
        "bookmaker": prop.get("bookmaker"),
        "line_value": prop.get("line_value"),
        "over_price": prop.get("over_price"),
        "under_price": prop.get("under_price"),
        "source_updated_at": prop.get("source_updated_at"),
        "ingested_at": prop.get("ingested_at"),
        "sync_run_id": prop.get("sync_run_id"),
        "recommended_side": projection["recommended_side"],
        "probability": _side_probability(projection),
        "confidence": projection["confidence"],
        "recommendation": projection["recommendation"],
        "edge_score": None,
        "projection_mean": projection["projected_mean"],
        "projection_id": prop.get("projection_id"),
        "recommendation_id": prop.get("recommendation_id"),
        "projection": projection,
        "calibration": projection.get("calibration"),
    }


def _apply_offer_calibration(
    *,
    offer: dict[str, Any],
    prop: dict[str, Any],
    availability: dict[str, Any] | None,
    context_review: dict[str, Any] | None,
    match: dict[str, Any],
    readiness: dict[str, Any],
    role_matchup_context: dict[str, Any] | None = None,
    game_context: dict[str, Any] | None = None,
    store_snapshot: bool = False,
) -> dict[str, Any]:
    projection = offer.get("projection") or {}
    calibration = calibrate_recommendation(
        projection=projection,
        prop_type=prop.get("prop_type"),
        availability=availability,
        context_review=context_review,
        match=match,
        readiness=readiness,
        role_matchup_context=role_matchup_context,
        game_context=game_context,
        missing_data=projection.get("missing_data") or [],
        model_version=projection.get("model_version"),
    )
    offer["original_recommendation"] = calibration.get("original_label")
    offer["original_side"] = calibration.get("original_side")
    offer["original_confidence"] = calibration.get("original_confidence")
    offer["calibration"] = calibration
    projection["calibration"] = calibration
    projection["original_recommendation"] = calibration.get("original_label")
    projection["original_side"] = calibration.get("original_side")
    projection["original_confidence"] = calibration.get("original_confidence")
    if calibration.get("changed"):
        offer["recommendation"] = calibration.get("calibrated_label")
        offer["recommended_side"] = calibration.get("calibrated_side")
        offer["confidence"] = calibration.get("calibrated_confidence")
        projection["recommendation"] = calibration.get("calibrated_label")
        projection["recommended_side"] = calibration.get("calibrated_side")
        projection["confidence"] = calibration.get("calibrated_confidence")
        if calibration.get("reasons"):
            projection["risks"] = [*(projection.get("risks") or [])]
            for reason in calibration.get("reasons") or []:
                if reason not in projection["risks"]:
                    projection["risks"].append(reason)
    if store_snapshot and offer.get("prop_snapshot_id"):
        store_calibration_snapshot(
            prop_snapshot_id=int(offer["prop_snapshot_id"]),
            projection_id=offer.get("projection_id"),
            recommendation_id=offer.get("recommendation_id"),
            calibration=calibration,
        )
    return calibration


def _conviction_input(
    *,
    prop: dict[str, Any],
    offer: dict[str, Any],
    match: dict[str, Any],
    context: dict[str, Any],
    readiness: dict[str, Any],
    team_assignment: dict[str, Any],
) -> dict[str, Any]:
    projection = offer.get("projection") or {}
    return {
        "player": {"id": prop.get("player_id"), "name": prop.get("player_name")},
        "game": {
            "id": prop.get("game_id"),
            "home_team": prop.get("home_team"),
            "away_team": prop.get("away_team"),
            "commence_time": prop.get("commence_time"),
        },
        "market": {
            "bookmaker": offer.get("bookmaker"),
            "prop_type": prop.get("prop_type"),
            "market_label": prop.get("market_label"),
            "line_value": offer.get("line_value"),
            "over_price": offer.get("over_price"),
            "under_price": offer.get("under_price"),
            "source_updated_at": offer.get("source_updated_at"),
            "ingested_at": offer.get("ingested_at"),
        },
        "projection": projection,
        "minutes": {
            "projected": projection.get("projected_minutes"),
            "season_avg": None,
            "last_5_avg": None,
            "last_10_avg": None,
            "volatility": None,
        },
        "rates": {
            "season_per_min": projection.get("season_rate"),
            "last_5_per_min": projection.get("last5_rate"),
            "last_10_per_min": projection.get("last10_rate"),
            "projected_per_min": None,
        },
        "recent_logs": [],
        "match_provenance": match,
        "team_assignment": team_assignment,
        "availability": context.get("availability"),
        "teammate_context": context.get("teammate_context"),
        "opponent_context": context.get("opponent_context"),
        "role_matchup_context": context.get("role_matchup_context"),
        "game_context": context.get("game_context"),
        "context_adjustments": context.get("context_adjustments"),
        "readiness": readiness,
        "drivers": projection.get("drivers") or [],
        "risks": projection.get("risks") or [],
        "missing_data": projection.get("missing_data") or [],
    }


def _match_block(player_id: int) -> dict[str, Any]:
    provenance = match_provenance(player_id)
    confidence = float(provenance.get("match_confidence") or 0)
    return {
        "matched": provenance.get("matched", False),
        "match_method": provenance.get("match_method"),
        "match_confidence": confidence,
        "is_low_confidence": bool(provenance.get("matched")) and confidence < 0.85,
        "verified": provenance.get("verified", False),
        "stats_player_id": provenance.get("stats_player_id"),
        "stats_source_player_id": provenance.get("stats_source_player_id"),
        "logs_sample_size": provenance.get("logs_sample_size") or 0,
    }


def _blocker_summary(markets: list[dict[str, Any]]) -> dict[str, Any]:
    labels = {
        "low_confidence_identity": "Low-confidence identity",
        "missing_team": "Missing team",
        "unknown_availability": "Unknown availability",
        "stale_availability": "Stale availability",
        "missing_logs": "Missing player logs",
        "low_sample_size": "Low sample size",
        "missing_game_context": "Missing spread/total",
        "unavailable_players": "Unavailable players",
        "no_strong_model_edge": "No strong model edge",
    }
    next_actions = {
        "low_confidence_identity": "Verify safe identities or add manual identity overrides.",
        "missing_team": "Run current-board team repair, then review skipped players.",
        "unknown_availability": "Infer availability from a fresh covered report or mark statuses manually.",
        "stale_availability": "Refresh injury data or update manual game-day statuses.",
        "missing_logs": "Refresh ESPN stats and reconcile games.",
        "low_sample_size": "Treat the edge as limited until more game logs are available.",
        "missing_game_context": "Refresh game odds context for spreads and totals.",
        "unavailable_players": "Keep unavailable players out of actionable ready edges.",
        "no_strong_model_edge": "Wait for a better line or stronger model signal.",
    }
    players_by_reason: dict[str, set[int]] = {key: set() for key in labels}
    markets_by_reason: dict[str, int] = {key: 0 for key in labels}

    for market in markets:
        reasons: set[str] = set()
        match = market.get("match") or {}
        availability = market.get("availability") or {}
        game_context = market.get("game_context") or {}
        projection = market.get("projection_summary") or {}
        team_assignment = market.get("team_assignment") or {}
        label = str((market.get("best_offer") or {}).get("recommendation") or "")
        sample_size = int(match.get("logs_sample_size") or 0)

        if match.get("is_low_confidence") or not match.get("matched"):
            reasons.add("low_confidence_identity")
        if not market.get("team") and not team_assignment.get("team_name"):
            reasons.add("missing_team")
        if availability.get("player_status") in {None, "unknown"}:
            reasons.add("unknown_availability")
        if availability.get("freshness_status") == "stale":
            reasons.add("stale_availability")
        if sample_size == 0:
            reasons.add("missing_logs")
        elif sample_size < 5:
            reasons.add("low_sample_size")
        if game_context.get("spread") is None or game_context.get("total") is None:
            reasons.add("missing_game_context")
        if availability.get("player_status") in {"out", "inactive"}:
            reasons.add("unavailable_players")
        if label not in {"PLAY", "LEAN"} or not projection.get("model_version"):
            reasons.add("no_strong_model_edge")

        for reason in reasons:
            markets_by_reason[reason] += 1
            if market.get("player_id") is not None:
                players_by_reason[reason].add(int(market["player_id"]))

    rows = [
        {
            "reason": key,
            "label": labels[key],
            "markets": markets_by_reason[key],
            "players": len(players_by_reason[key]),
            "next_action": next_actions[key],
        }
        for key in labels
        if markets_by_reason[key] > 0
    ]
    rows.sort(key=lambda row: row["markets"], reverse=True)
    return {
        "total_blocked_markets": sum(1 for market in markets if not (market.get("readiness") or {}).get("actionable")),
        "reasons": rows,
        "counts": {row["reason"]: row["markets"] for row in rows},
        "next_action": rows[0]["next_action"] if rows else "Current board has no major blockers.",
    }


def _market_from_group(
    group_key: tuple[int, int, str],
    props: list[dict[str, Any]],
    match: dict[str, Any],
    latest_context: dict[str, Any] | None = None,
    impacts_by_prop: dict[int, list[dict[str, Any]]] | None = None,
    impacts_by_player: dict[tuple[int, int], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    first = props[0]
    offers = [_offer_from_prop(prop) for prop in props]
    team_assignment = team_assignment_provenance(int(first["player_id"]))
    team_name = team_assignment.get("team_name")
    context = prop_context(first)
    provisional_projection = offers[0]["projection"] if offers else {}
    readiness = market_readiness(
        match=match,
        availability=context.get("availability"),
        projection=provisional_projection,
        game_context=context.get("game_context"),
    )
    for offer in offers:
        offer["context_review"] = _context_review_for_offer(
            offer.get("prop_snapshot_id"),
            first.get("game_id"),
            first.get("player_id"),
            latest_context,
            impacts_by_prop or {},
            impacts_by_player or {},
            first.get("source_updated_at") or first.get("ingested_at"),
        )
        _apply_offer_calibration(
            offer=offer,
            prop=first,
            availability=context.get("availability"),
            context_review=offer.get("context_review"),
            match=match,
            readiness=readiness,
            role_matchup_context=context.get("role_matchup_context"),
            game_context=context.get("game_context"),
            store_snapshot=False,
        )
        scored = conviction_for_evidence(
            _conviction_input(
                prop=first,
                offer=offer,
                match=match,
                context=context,
                readiness=readiness,
                team_assignment=team_assignment,
            ),
            prop_snapshot_id=offer.get("prop_snapshot_id"),
            projection_id=offer.get("projection_id"),
            recommendation_id=offer.get("recommendation_id"),
            store=False,
        )
        offer["hermes_edge_analysis"] = latest_edge_analysis_compact(offer.get("prop_snapshot_id"))
        offer["market_vs_model"] = scored["market_vs_model"]
        offer["corroboration_summary"] = {
            "score": scored["corroboration"]["score"],
            "supporting": scored["corroboration"]["supporting_count"],
            "conflicting": scored["corroboration"]["conflicting_count"],
            "missing": scored["corroboration"]["missing_count"],
        }
        offer["conviction"] = {
            "score": scored["conviction"]["score"],
            "label": scored["conviction"]["label"],
            "model_side": scored["conviction"]["model_side"],
            "summary": scored["conviction"]["reason"],
            "caps": scored["conviction"]["caps"],
            "top_signals": [
                signal.get("label")
                for signal in (scored["corroboration"].get("primary_supporting_signals") or [])[:2]
            ],
            "top_gaps": (scored["conviction"].get("known_gaps") or [])[:2],
        }
    offers = sorted(offers, key=_offer_sort_key, reverse=True)
    best_offer = offers[0]
    projection_summary = best_offer["projection"]
    readiness = market_readiness(
        match=match,
        availability=context.get("availability"),
        projection=projection_summary,
        game_context=context.get("game_context"),
    )
    context_review = best_offer.get("context_review") or _context_review_summary([], latest_context)
    return {
        "group_id": f"{group_key[0]}_{group_key[1]}_{group_key[2]}",
        "odds_source": {
            "source": first.get("source"),
            "label": "Bovada fallback" if first.get("source") == "bovada_experimental" else "The Odds API",
            "trust_level": "experimental" if first.get("source") == "bovada_experimental" else "primary",
            "provisional": first.get("source") == "bovada_experimental",
            "learning_eligible": first.get("source") == "the_odds_api",
        },
        "game_id": first.get("game_id"),
        "player_id": first.get("player_id"),
        "player_name": first.get("player_name"),
        "team": team_name,
        "opponent": None,
        "prop_type": first.get("prop_type"),
        "market_family": market_family(first.get("prop_type")),
        "market_label": first.get("market_label"),
        "game": {
            "start_time": first.get("commence_time"),
            "home_team": first.get("home_team"),
            "away_team": first.get("away_team"),
            "display_name": f"{first.get('away_team')} @ {first.get('home_team')}",
        },
        "best_offer": {
            "prop_snapshot_id": best_offer.get("prop_snapshot_id"),
            "source": best_offer.get("source"),
            "source_trust": best_offer.get("source_trust"),
            "provisional": best_offer.get("provisional"),
            "learning_eligible": best_offer.get("learning_eligible"),
            "bookmaker": best_offer.get("bookmaker"),
            "line_value": best_offer.get("line_value"),
            "over_price": best_offer.get("over_price"),
            "under_price": best_offer.get("under_price"),
            "recommended_side": best_offer.get("recommended_side"),
            "probability": best_offer.get("probability"),
            "confidence": best_offer.get("confidence"),
            "recommendation": best_offer.get("recommendation"),
            "original_recommendation": best_offer.get("original_recommendation"),
            "original_confidence": best_offer.get("original_confidence"),
            "calibration": best_offer.get("calibration"),
            "edge_score": best_offer.get("edge_score"),
            "projection_mean": best_offer.get("projection_mean"),
            "source_updated_at": best_offer.get("source_updated_at"),
            "market_vs_model": best_offer.get("market_vs_model"),
            "corroboration_summary": best_offer.get("corroboration_summary"),
            "conviction": best_offer.get("conviction"),
            "context_review": best_offer.get("context_review"),
            "hermes_edge_analysis": best_offer.get("hermes_edge_analysis"),
            "role_matchup_context": context.get("role_matchup_context"),
        },
        "market_vs_model": best_offer.get("market_vs_model"),
        "corroboration_summary": best_offer.get("corroboration_summary"),
        "conviction": best_offer.get("conviction"),
        "context_review": context_review,
        "hermes_edge_analysis": best_offer.get("hermes_edge_analysis"),
        "projection_summary": projection_summary,
        "match": match,
        "team_assignment": team_assignment,
        "availability": context.get("availability"),
        "opponent_context": context.get("opponent_context"),
        "role_matchup_context": context.get("role_matchup_context"),
        "context_chips": context.get("context_chips", []),
        "game_context": context.get("game_context"),
        "readiness": readiness,
        "offers": offers,
    }


def _cluster_score(market: dict[str, Any]) -> tuple[Any, ...]:
    offer = market.get("best_offer") or {}
    market_vs_model = market.get("market_vs_model") or offer.get("market_vs_model") or {}
    readiness = market.get("readiness") or {}
    probability = offer.get("probability") or 0
    confidence = offer.get("confidence") or 0
    edge = abs((offer.get("projection_mean") or 0) - (offer.get("line_value") or 0))
    return (
        1 if offer.get("recommendation") == "PLAY" else 0,
        1 if readiness.get("actionable") else 0,
        float(market_vs_model.get("raw_probability_edge") or 0),
        float(readiness.get("score") or 0),
        confidence,
        probability,
        edge,
    )


def _apply_cluster_metadata(markets: list[dict[str, Any]], ready_edges: list[dict[str, Any]]) -> None:
    primary_by_key: dict[tuple[int, int, str], dict[str, Any]] = {}
    for market in ready_edges:
        cluster = cluster_family(market.get("prop_type"))
        key = (int(market["game_id"]), int(market["player_id"]), cluster)
        if key not in primary_by_key or _cluster_score(market) > _cluster_score(primary_by_key[key]):
            primary_by_key[key] = market
    primary_ids = {market.get("group_id") for market in primary_by_key.values()}
    for market in markets:
        cluster = cluster_family(market.get("prop_type"))
        cluster_key = f"{market.get('game_id')}:{market.get('player_id')}:{cluster}"
        primary = market.get("group_id") in primary_ids
        metadata = {
            "family": cluster,
            "cluster_key": cluster_key,
            "cluster_primary": primary,
            "is_secondary": not primary,
            "reason": None if primary else "Correlated player/stat-family edge; default board highlights only the strongest cluster candidate.",
        }
        market["cluster"] = metadata
        if isinstance(market.get("best_offer"), dict):
            market["best_offer"]["cluster"] = metadata


def dashboard_grouped(include_secondary: bool = False) -> dict[str, Any]:
    board = dashboard(include_secondary=include_secondary)
    props = board["props"]
    excluded_books = list(get_settings().odds_excluded_bookmakers)
    tz = _app_timezone()
    now_date = datetime.now(tz).date()
    tomorrow_date = now_date + timedelta(days=1)
    latest_context, impacts_by_prop, impacts_by_player = _context_impacts_for_latest_run()

    matches_by_player: dict[int, dict[str, Any]] = {}
    grouped: dict[tuple[int, int, str], list[dict[str, Any]]] = {}
    for prop in props:
        grouped.setdefault((int(prop["game_id"]), int(prop["player_id"]), str(prop["prop_type"])), []).append(prop)
        matches_by_player.setdefault(int(prop["player_id"]), _match_block(int(prop["player_id"])))

    markets = [
        _market_from_group(
            key,
            group_props,
            matches_by_player[int(group_props[0]["player_id"])],
            latest_context,
            impacts_by_prop,
            impacts_by_player,
        )
        for key, group_props in grouped.items()
    ]
    markets.sort(key=lambda market: _offer_sort_key(market["best_offer"]), reverse=True)

    matchup_map: dict[int, dict[str, Any]] = {}
    for game in board["games"]:
        start_time = game.get("commence_time")
        start_parsed = _parse_datetime(start_time)
        game_date = game.get("game_date") or _local_date(start_time, tz)
        local_date = _local_date(start_time, tz) or game_date
        matchup_map[int(game["id"])] = {
            "game_id": game.get("id"),
            "source_game_id": game.get("source_event_id"),
            "game_date": game_date,
            "start_time": start_time,
            "home_team": game.get("home_team"),
            "away_team": game.get("away_team"),
            "display_name": f"{game.get('away_team')} @ {game.get('home_team')}",
            "status": game.get("status"),
            "prop_offer_count": 0,
            "grouped_market_count": 0,
            "top_edge_count": 0,
            "pass_count": 0,
            "model_ready_count": 0,
            "low_confidence_match_count": 0,
            "is_today": local_date == now_date.isoformat(),
            "is_tomorrow": local_date == tomorrow_date.isoformat(),
            "is_past": bool(start_parsed and start_parsed <= datetime.now(timezone.utc)),
        }

    for market in markets:
        matchup = matchup_map.get(int(market["game_id"]))
        if not matchup:
            continue
        label = str(market["best_offer"].get("recommendation") or "")
        matchup["prop_offer_count"] += len(market["offers"])
        matchup["grouped_market_count"] += 1
        matchup["top_edge_count"] += 1 if label in {"PLAY", "LEAN"} else 0
        matchup["pass_count"] += 1 if label == "PASS" else 0
        matchup["model_ready_count"] += 1 if market["projection_summary"].get("model_version") else 0
        matchup["actionable_count"] = matchup.get("actionable_count", 0) + (1 if market["readiness"].get("actionable") else 0)
        matchup["low_confidence_match_count"] += 1 if market["match"].get("is_low_confidence") else 0

    model_counts: dict[str, int] = {}
    for market in markets:
        model = market["projection_summary"].get("model_version") or "unknown"
        model_counts[model] = model_counts.get(model, 0) + 1

    edge_markets = [market for market in markets if market["best_offer"].get("recommendation") in {"PLAY", "LEAN"}]
    all_ready_edges = [
        market
        for market in edge_markets
        if market.get("readiness", {}).get("actionable")
        and (market.get("match") or {}).get("matched")
        and not (market.get("match") or {}).get("is_low_confidence")
        and ((market.get("availability") or {}).get("player_status") not in {None, "unknown"})
        and (market.get("availability") or {}).get("freshness_status") in {"fresh", "policy_default"}
        and (market.get("projection_summary") or {}).get("model_version") in {"player_history_v1", "player_history_v2", "player_history_v3"}
        and (market.get("game_context") or {}).get("spread") is not None
        and (market.get("game_context") or {}).get("total") is not None
        and float((market.get("market_vs_model") or {}).get("raw_probability_edge") or 0) > 0
    ]
    _apply_cluster_metadata(markets, all_ready_edges)
    ready_edges = [market for market in all_ready_edges if (market.get("cluster") or {}).get("cluster_primary")]
    cluster_secondary_edges = [market for market in all_ready_edges if not (market.get("cluster") or {}).get("cluster_primary")]
    top_edges = ready_edges[:8]
    edges_needing_review = [market for market in edge_markets if market not in all_ready_edges]
    top_passes = [market for market in markets if market["best_offer"].get("recommendation") == "PASS"][:8]
    calibration_transitions: dict[str, int] = {}
    downgrade_reasons: dict[str, int] = {}
    raw_play_count = 0
    calibrated_play_count = 0
    play_to_lean_count = 0
    for market in markets:
        offer = market.get("best_offer") or {}
        calibration = offer.get("calibration") or {}
        raw_label = str(calibration.get("original_label") or offer.get("original_recommendation") or offer.get("recommendation") or "").upper()
        calibrated_label = str(calibration.get("calibrated_label") or offer.get("recommendation") or "").upper()
        if raw_label == "PLAY":
            raw_play_count += 1
        if calibrated_label == "PLAY":
            calibrated_play_count += 1
        if raw_label and calibrated_label:
            key = f"{raw_label}->{calibrated_label}"
            calibration_transitions[key] = calibration_transitions.get(key, 0) + 1
        if raw_label == "PLAY" and calibrated_label == "LEAN":
            play_to_lean_count += 1
        for reason in [
            *(calibration.get("reasons") or []),
            *[cap.get("reason") for cap in calibration.get("caps") or [] if isinstance(cap, dict)],
        ]:
            if reason:
                downgrade_reasons[str(reason)] = downgrade_reasons.get(str(reason), 0) + 1
    top_downgrade_reasons = [
        {"reason": reason, "count": count}
        for reason, count in sorted(downgrade_reasons.items(), key=lambda item: item[1], reverse=True)[:8]
    ]
    blockers = _blocker_summary(markets)
    policy_default_market_rows = [market for market in markets if (market.get("availability") or {}).get("freshness_status") == "policy_default"]
    policy_default_markets = len(policy_default_market_rows)
    policy_default_players = len({int(market["player_id"]) for market in policy_default_market_rows})
    alerts = list(board["alerts"])
    if policy_default_players:
        player_word = "player" if policy_default_players == 1 else "players"
        alerts.append(
            {
                "level": "info",
                "message": f"{policy_default_players} {player_word} assumed available by policy because no explicit injury status is stored.",
            }
        )
    unmatched_players = {
        int(market["player_id"])
        for market in markets
        if not market["match"].get("matched")
    }
    low_confidence = sum(1 for market in markets if market["match"].get("is_low_confidence"))
    sync = board.get("sync") or {}
    sync_time = _parse_datetime(sync.get("finished_at") or sync.get("started_at"))
    sync_age_minutes = int(max(0, (datetime.now(timezone.utc) - sync_time).total_seconds()) // 60) if sync_time else None
    metadata = _metadata(sync)
    local_dates = [matchup.get("game_date") for matchup in matchup_map.values() if matchup.get("game_date")]
    past_games = sum(1 for matchup in matchup_map.values() if matchup.get("is_past"))
    upcoming_games = len(matchup_map) - past_games
    board_window = {
        "start_date": min(local_dates) if local_dates else None,
        "end_date": max(local_dates) if local_dates else None,
        "today_games": sum(1 for matchup in matchup_map.values() if matchup.get("is_today") and not matchup.get("is_past")),
        "tomorrow_games": sum(1 for matchup in matchup_map.values() if matchup.get("is_tomorrow")),
        # "later" used to absorb every game that was not today or tomorrow, so a
        # finished slate was reported as upcoming. Past games are now counted apart.
        "later_games": sum(
            1
            for matchup in matchup_map.values()
            if not matchup.get("is_past") and not matchup.get("is_today") and not matchup.get("is_tomorrow")
        ),
        "past_games": past_games,
        "upcoming_games": upcoming_games,
    }
    # Surfaced through board_staleness so the board can render it beside the heading;
    # it is deliberately not duplicated into alerts.
    board_staleness = _board_staleness(sync_age_minutes, past_games, upcoming_games)
    board_freshness = {
        "sync_run_id": sync.get("id"),
        "sync_run_ids": board.get("sync_run_ids") or ([sync.get("id")] if sync.get("id") else []),
        "status": sync.get("status"),
        "started_at": sync.get("started_at"),
        "finished_at": sync.get("finished_at"),
        "age_minutes": sync_age_minutes,
        "market_mode": sync.get("market_mode") or metadata.get("market_mode") or sync.get("sync_type"),
        "market_count": sync.get("market_count"),
        "event_count": len(board["games"]) if len(board.get("sync_run_ids") or []) > 1 else sync.get("event_count") or len(board["games"]),
        "offer_count": len(props),
        "requests_last": sync.get("requests_last"),
        "requests_remaining": odds_quota_state().get("remaining"),
        "player_markets": sorted({str(prop.get("prop_type")) for prop in props if prop.get("prop_type")}),
        "source": (board.get("board_source") or {}).get("source"),
        "source_label": (board.get("board_source") or {}).get("label"),
        "trust_level": (board.get("board_source") or {}).get("trust_level"),
        "provisional": bool((board.get("board_source") or {}).get("provisional")),
        "learning_eligible": bool((board.get("board_source") or {}).get("learning_eligible", True)),
        "expires_at": (board.get("board_source") or {}).get("expires_at"),
        "staleness": board_staleness,
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "latest_odds_sync_run_id": board["sync"].get("id") if board.get("sync") else None,
        "board_source": board.get("board_source"),
        "board_freshness": board_freshness,
        "board_staleness": board_staleness,
        "board_window": board_window,
        "games": board["games"],
        "matchups": list(matchup_map.values()),
        "markets": markets,
        "ready_edges": ready_edges,
        "all_ready_edges": all_ready_edges,
        "cluster_secondary_edges": cluster_secondary_edges,
        "top_edges": top_edges,
        "edges_needing_review": edges_needing_review,
        "top_passes": top_passes,
        "blockers": blockers,
        "summary": {
            "games": len(board["games"]),
            "markets": len(markets),
            "offers": len(props),
            "player_history_v1": model_counts.get("player_history_v1", 0),
            "player_history_v2": model_counts.get("player_history_v2", 0),
            "player_history_v3": model_counts.get("player_history_v3", 0),
            "fallback_market_proxy_v0": model_counts.get("fallback_market_proxy_v0", 0),
            "unmatched_players": len(unmatched_players),
            "low_confidence_matches": low_confidence,
            "manual_override_matches": sum(1 for market in markets if market["match"].get("match_method") == "manual_override"),
            "policy_default_availability_markets": policy_default_markets,
            "policy_default_availability_players": policy_default_players,
            "ready_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "ready"),
            "all_ready_edges": len(all_ready_edges),
            "cluster_primary_ready_edges": len(ready_edges),
            "cluster_secondary_ready_edges": len(cluster_secondary_edges),
            "raw_play_markets": raw_play_count,
            "calibrated_play_markets": calibrated_play_count,
            "play_to_lean_markets": play_to_lean_count,
            "calibration_transitions": calibration_transitions,
            "top_calibration_reasons": top_downgrade_reasons,
            "limited_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "limited"),
            "needs_review_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "needs_review"),
            "unavailable_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "unavailable"),
            "nonpositive_market_edge_markets": sum(
                1
                for market in edge_markets
                if float((market.get("market_vs_model") or {}).get("raw_probability_edge") or 0) <= 0
            ),
        },
        "marketMode": board["marketMode"],
        "excluded_bookmakers": excluded_books,
        "context_refresh": _latest_context_refresh_summary(),
        "alerts": alerts,
    }


def model_readiness_coverage() -> dict[str, Any]:
    board = dashboard_grouped(include_secondary=False)
    raw = dashboard(include_secondary=False)
    markets = board["markets"]
    props = raw["props"]
    identity = {
        "total_markets": len(markets),
        "high_confidence_markets": sum(1 for market in markets if market["match"].get("matched") and not market["match"].get("is_low_confidence")),
        "low_confidence_markets": sum(1 for market in markets if market["match"].get("is_low_confidence")),
        "manual_override_markets": sum(1 for market in markets if market["match"].get("match_method") == "manual_override"),
        "unmatched_markets": sum(1 for market in markets if not market["match"].get("matched")),
    }
    availability = {
        "known_status_markets": sum(1 for market in markets if (market.get("availability") or {}).get("player_status") not in {None, "unknown"}),
        "unknown_or_missing_markets": sum(1 for market in markets if (market.get("availability") or {}).get("player_status") in {None, "unknown"}),
        "fresh_markets": sum(1 for market in markets if (market.get("availability") or {}).get("freshness_status") == "fresh"),
        "policy_default_markets": sum(1 for market in markets if (market.get("availability") or {}).get("freshness_status") == "policy_default"),
        "stale_markets": sum(1 for market in markets if (market.get("availability") or {}).get("freshness_status") == "stale"),
        "availability_default_policy": get_settings().availability_default_policy,
        "out_questionable_doubtful_markets": sum(
            1
            for market in markets
            if (market.get("availability") or {}).get("player_status") in {"out", "inactive", "questionable", "doubtful"}
        ),
    }
    opponent = {
        "with_context_markets": sum(
            1
            for market in markets
            if not any("unavailable" in note.lower() for note in ((market.get("opponent_context") or {}).get("notes") or []))
        ),
        "missing_context_markets": 0,
    }
    opponent["missing_context_markets"] = max(0, len(markets) - opponent["with_context_markets"])
    game_context = {
        "with_spread_markets": sum(1 for market in markets if (market.get("game_context") or {}).get("spread") is not None),
        "with_total_markets": sum(1 for market in markets if (market.get("game_context") or {}).get("total") is not None),
        "with_implied_total_markets": sum(1 for market in markets if (market.get("game_context") or {}).get("team_implied_total") is not None),
    }
    game_context["missing_spread_or_total_markets"] = sum(
        1
        for market in markets
        if (market.get("game_context") or {}).get("spread") is None or (market.get("game_context") or {}).get("total") is None
    )
    latest_sync_id = board.get("latest_odds_sync_run_id")
    sync_tagging = {
        "latest_props": len(props),
        "props_with_sync_run_id": sum(1 for prop in props if prop.get("sync_run_id") is not None),
        "props_missing_sync_run_id": sum(1 for prop in props if prop.get("sync_run_id") is None),
        "latest_sync_run_id": latest_sync_id,
        "legacy_fallback_active": bool(_latest_board_filter_state().get("legacy_fallback_active")),
    }
    return {
        "identity": identity,
        "availability": availability,
        "opponentContext": opponent,
        "gameEnvironment": game_context,
        "sync": sync_tagging,
        "readiness": {
            "ready_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "ready"),
            "limited_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "limited"),
            "needs_review_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "needs_review"),
            "unavailable_markets": sum(1 for market in markets if market.get("readiness", {}).get("status") == "unavailable"),
            "actionable_markets": sum(1 for market in markets if market.get("readiness", {}).get("actionable")),
        },
        "blockers": board.get("blockers") or _blocker_summary(markets),
    }


def prop_detail(prop_snapshot_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
              pps.*,
              p.name AS player_name,
              g.home_team,
              g.away_team,
              g.commence_time,
              pp.id AS projection_id,
              pp.model_version,
              pp.projected_mean,
              pp.projected_median,
              pp.prob_over,
              pp.prob_under,
              pp.fair_line,
              pp.confidence,
              pp.inputs_hash,
              pp.projected_minutes,
              pp.season_rate,
              pp.last5_rate,
              pp.last10_rate,
              pp.probability_more,
              pp.probability_less,
              pp.raw_probability_more,
              pp.raw_probability_less,
              pp.empirical_probability_more,
              pp.empirical_probability_less,
              pp.calibrated_probability_more,
              pp.calibrated_probability_less,
              pp.probability_calibration_profile_id,
              pp.missing_data_json AS projection_missing_data_json,
              pp.evidence_json,
              r.label,
              r.id AS recommendation_id,
              r.side,
              r.quick_reason,
              r.drivers_json,
              r.risks_json,
              so.distribution_json
            FROM player_prop_snapshots pps
            JOIN players p ON p.id = pps.player_id
            JOIN games g ON g.id = pps.game_id
            LEFT JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
            LEFT JOIN recommendations r ON r.projection_id = pp.id
            LEFT JOIN simulation_outputs so ON so.projection_id = pp.id
            WHERE pps.id = ?
            ORDER BY pp.id DESC
            LIMIT 1
            """,
            (prop_snapshot_id,),
        ).fetchone()
        if row is None:
            return None
        ai = conn.execute(
            """
            SELECT ao.*, aar.status, aar.bridge_status, aar.error
            FROM ai_outputs ao
            JOIN ai_analysis_runs aar ON aar.id = ao.analysis_run_id
            WHERE ao.inputs_hash = ?
            ORDER BY ao.id DESC
            LIMIT 1
            """,
            (row["inputs_hash"],),
        ).fetchone()

    detail = row_to_dict(row) or {}
    detail["market_label"] = MARKET_LABELS.get(detail["prop_type"], detail["prop_type"])
    detail["drivers"] = _loads(detail.pop("drivers_json", None), [])
    detail["risks"] = _loads(detail.pop("risks_json", None), [])
    detail["missing_data"] = _loads(detail.pop("projection_missing_data_json", None), [])
    detail["evidence"] = _loads(detail.pop("evidence_json", None), {})
    detail["distribution"] = _loads(detail.pop("distribution_json", None), {})
    detail["ai"] = row_to_dict(ai)
    if detail["ai"]:
        detail["ai"]["drivers"] = _loads(detail["ai"].pop("drivers_json", None), [])
        detail["ai"]["risks"] = _loads(detail["ai"].pop("risks_json", None), [])
        detail["ai"]["change_triggers"] = _loads(detail["ai"].pop("change_triggers_json", None), [])
    return detail


def game_detail(game_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        game = row_to_dict(conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone())
        if game is None:
            return None
        props = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.id, pps.bookmaker, pps.prop_type, pps.line_value, pps.over_price, pps.under_price,
                  pps.player_id,
                  p.name AS player_name, pp.projected_mean, pp.prob_over, pp.prob_under, pp.confidence,
                  pp.model_version, pp.projected_minutes, r.label, r.side, r.quick_reason
                FROM player_prop_snapshots pps
                JOIN players p ON p.id = pps.player_id
                LEFT JOIN prop_projections pp ON pp.prop_snapshot_id = pps.id
                LEFT JOIN recommendations r ON r.projection_id = pp.id
                WHERE pps.game_id = ?
                ORDER BY p.name, pps.prop_type, pps.bookmaker
                """,
                (game_id,),
            ).fetchall()
        )
    for prop in props:
        prop["market_label"] = MARKET_LABELS.get(prop["prop_type"], prop["prop_type"])
    return {"game": game, "props": props}


def results_summary() -> dict[str, Any]:
    with connect() as conn:
        by_label = rows_to_dicts(
            conn.execute(
                """
                SELECT r.label, COUNT(*) AS total, AVG(pp.confidence) AS avg_confidence
                FROM recommendations r
                JOIN prop_projections pp ON pp.id = r.projection_id
                GROUP BY r.label
                ORDER BY total DESC
                """
            ).fetchall()
        )
        by_market = rows_to_dicts(
            conn.execute(
                """
                SELECT pps.prop_type, COUNT(*) AS total, AVG(pp.confidence) AS avg_confidence
                FROM prop_projections pp
                JOIN player_prop_snapshots pps ON pps.id = pp.prop_snapshot_id
                GROUP BY pps.prop_type
                ORDER BY total DESC
                """
            ).fetchall()
        )
        grading = row_to_dict(
            conn.execute(
                """
                SELECT
                  COUNT(*) AS graded_count,
                  AVG(CASE WHEN gr.hit IS NOT NULL THEN gr.hit END) AS hit_rate,
                  AVG(ABS(gr.projection_error)) AS avg_projection_error
                FROM graded_results gr
                """
            ).fetchone()
        )
        hit_rate_by_label = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  r.label,
                  COUNT(*) AS total,
                  AVG(CASE WHEN gr.hit IS NOT NULL THEN gr.hit END) AS hit_rate,
                  AVG(ABS(gr.projection_error)) AS avg_projection_error
                FROM graded_results gr
                JOIN recommendations r ON r.id = gr.recommendation_id
                GROUP BY r.label
                ORDER BY total DESC
                """
            ).fetchall()
        )
        hit_rate_by_type = rows_to_dicts(
            conn.execute(
                """
                SELECT
                  pps.prop_type,
                  COUNT(*) AS total,
                  AVG(CASE WHEN gr.hit IS NOT NULL THEN gr.hit END) AS hit_rate,
                  AVG(ABS(gr.projection_error)) AS avg_projection_error
                FROM graded_results gr
                JOIN outcomes o ON o.id = gr.outcome_id
                JOIN player_prop_snapshots pps ON pps.id = o.prop_snapshot_id
                GROUP BY pps.prop_type
                ORDER BY total DESC
                """
            ).fetchall()
        )
        skipped = row_to_dict(conn.execute("SELECT COUNT(*) AS skipped_count FROM grading_skips").fetchone())
    return {
        "byLabel": by_label,
        "byMarket": by_market,
        "grading": grading or {"graded_count": 0, "hit_rate": None, "avg_projection_error": None},
        "hitRateByLabel": hit_rate_by_label,
        "hitRateByType": hit_rate_by_type,
        "skipped": skipped or {"skipped_count": 0},
    }


def prop_evidence(prop_snapshot_id: int) -> dict[str, Any] | None:
    detail = prop_detail(prop_snapshot_id)
    if detail is None:
        return None

    evidence = detail.get("evidence") or {}
    stored_context_keys = (
        "availability",
        "teammate_context",
        "opponent_context",
        "role_matchup_context",
        "game_context",
        "context_adjustments",
        "context_chips",
        "projection_provenance",
    )
    stored_context = {key: evidence.get(key) for key in stored_context_keys if evidence.get(key) is not None}
    context = stored_context if stored_context.get("projection_provenance") else prop_context(detail)
    projection = {
        "model_version": detail.get("model_version"),
        "projected_mean": detail.get("projected_mean"),
        "projected_median": detail.get("projected_median"),
        "fair_line": detail.get("fair_line"),
        "probability_more": detail.get("probability_more") or detail.get("prob_over"),
        "probability_less": detail.get("probability_less") or detail.get("prob_under"),
        "confidence": detail.get("confidence"),
        "raw_recommendation": (evidence.get("raw_model") or {}).get("recommendation") or (evidence.get("calibration") or {}).get("original_label"),
        "raw_side": (evidence.get("raw_model") or {}).get("side") or (evidence.get("calibration") or {}).get("original_side"),
        "raw_confidence": (evidence.get("raw_model") or {}).get("confidence") if (evidence.get("raw_model") or {}).get("confidence") is not None else (evidence.get("calibration") or {}).get("original_confidence"),
        "recommendation": detail.get("label"),
        "side": detail.get("side"),
        "quick_reason": detail.get("quick_reason"),
    }
    stat_key = (evidence.get("rates") or {}).get("stat_key") or prop_type_to_stat_key(str(detail.get("prop_type")))
    feature_cutoff = (context.get("projection_provenance") or {}).get("feature_cutoff")
    logs = evidence.get("recent_logs") or player_logs(int(detail["player_id"]), limit=10, as_of=feature_cutoff)
    provenance = match_provenance(int(detail["player_id"]))
    availability = context.get("availability") or evidence.get("availability")
    game_context_block = context.get("game_context") or evidence.get("game_context")
    context_refresh = _context_impacts_for_prop(
        prop_snapshot_id,
        int(detail.get("game_id") or 0),
        int(detail.get("player_id") or 0),
    )
    readiness = market_readiness(
        match={
            "matched": provenance.get("matched"),
            "is_low_confidence": bool(provenance.get("matched")) and float(provenance.get("match_confidence") or 0) < 0.85,
            "match_confidence": provenance.get("match_confidence"),
            "logs_sample_size": provenance.get("logs_sample_size"),
        },
        availability=availability,
        projection=projection,
        game_context=game_context_block,
    )
    calibration = calibrate_recommendation(
        projection=projection,
        prop_type=detail.get("prop_type"),
        availability=availability,
        context_review=context_refresh.get("context_review"),
        match={
            "matched": provenance.get("matched"),
            "is_low_confidence": bool(provenance.get("matched")) and float(provenance.get("match_confidence") or 0) < 0.85,
            "match_confidence": provenance.get("match_confidence"),
            "logs_sample_size": provenance.get("logs_sample_size"),
        },
        readiness=readiness,
        role_matchup_context=context.get("role_matchup_context") or evidence.get("role_matchup_context"),
        game_context=game_context_block,
        missing_data=detail.get("missing_data") or [],
        model_version=detail.get("model_version"),
    )
    projection["calibration"] = calibration
    projection["original_recommendation"] = calibration.get("original_label")
    projection["original_side"] = calibration.get("original_side")
    projection["original_confidence"] = calibration.get("original_confidence")
    if calibration.get("changed"):
        projection["recommendation"] = calibration.get("calibrated_label")
        projection["side"] = calibration.get("calibrated_side")
        projection["confidence"] = calibration.get("calibrated_confidence")
        readiness = market_readiness(
            match={
                "matched": provenance.get("matched"),
                "is_low_confidence": bool(provenance.get("matched")) and float(provenance.get("match_confidence") or 0) < 0.85,
                "match_confidence": provenance.get("match_confidence"),
                "logs_sample_size": provenance.get("logs_sample_size"),
            },
            availability=availability,
            projection=projection,
            game_context=game_context_block,
        )
    with connect() as conn:
        shadow_v3_2_row = row_to_dict(
            conn.execute(
                """
                SELECT * FROM shadow_projection_snapshots
                WHERE prop_snapshot_id=? AND model_version='player_history_v3_2'
                ORDER BY id DESC LIMIT 1
                """,
                (prop_snapshot_id,),
            ).fetchone()
        )
        shadow_v3_3_row = row_to_dict(
            conn.execute(
                """
                SELECT * FROM shadow_projection_snapshots
                WHERE prop_snapshot_id=? AND model_version='player_history_v3_3'
                ORDER BY id DESC LIMIT 1
                """,
                (prop_snapshot_id,),
            ).fetchone()
        )
        shadow_v3_4_row = row_to_dict(
            conn.execute(
                """
                SELECT * FROM shadow_projection_snapshots
                WHERE prop_snapshot_id=? AND model_version='player_history_v3_4'
                ORDER BY id DESC LIMIT 1
                """,
                (prop_snapshot_id,),
            ).fetchone()
        )
        shadow_v3_5_row = row_to_dict(
            conn.execute(
                """
                SELECT * FROM shadow_projection_snapshots
                WHERE prop_snapshot_id=? AND model_version='player_history_v3_5'
                ORDER BY id DESC LIMIT 1
                """,
                (prop_snapshot_id,),
            ).fetchone()
        )
    shadow_v3_2 = None
    shadow_v3_3 = None
    shadow_v3_4 = None
    shadow_v3_5 = None
    if shadow_v3_2_row:
        try:
            shadow_v3_2 = json.loads(str(shadow_v3_2_row.get("evidence_json") or "{}"))
        except json.JSONDecodeError:
            shadow_v3_2 = {"model_version": "player_history_v3_2", "warnings": ["Stored v3.2 evidence could not be parsed."]}
        shadow_v3_2.update(
            {
                "projected_mean": shadow_v3_2_row.get("projected_mean"),
                "projected_median": shadow_v3_2_row.get("projected_median"),
                "lower_bound": shadow_v3_2_row.get("lower_bound"),
                "upper_bound": shadow_v3_2_row.get("upper_bound"),
                "probability_more": shadow_v3_2_row.get("probability_more"),
                "probability_less": shadow_v3_2_row.get("probability_less"),
                "probability_push": shadow_v3_2_row.get("probability_push"),
                "shadow_only": True,
            }
        )
    if shadow_v3_3_row:
        try:
            shadow_v3_3 = json.loads(str(shadow_v3_3_row.get("evidence_json") or "{}"))
        except json.JSONDecodeError:
            shadow_v3_3 = {"model_version": "player_history_v3_3", "warnings": ["Stored v3.3 evidence could not be parsed."]}
        shadow_v3_3.update(
            {
                "projected_mean": shadow_v3_3_row.get("projected_mean"),
                "projected_median": shadow_v3_3_row.get("projected_median"),
                "lower_bound": shadow_v3_3_row.get("lower_bound"),
                "upper_bound": shadow_v3_3_row.get("upper_bound"),
                "probability_more": shadow_v3_3_row.get("probability_more"),
                "probability_less": shadow_v3_3_row.get("probability_less"),
                "probability_push": shadow_v3_3_row.get("probability_push"),
                "shadow_only": True,
            }
        )
    if shadow_v3_4_row:
        try:
            shadow_v3_4 = json.loads(str(shadow_v3_4_row.get("evidence_json") or "{}"))
        except json.JSONDecodeError:
            shadow_v3_4 = {"model_version": "player_history_v3_4", "warnings": ["Stored v3.4 evidence could not be parsed."]}
        shadow_v3_4.update(
            {
                "projected_mean": shadow_v3_4_row.get("projected_mean"),
                "projected_median": shadow_v3_4_row.get("projected_median"),
                "lower_bound": shadow_v3_4_row.get("lower_bound"),
                "upper_bound": shadow_v3_4_row.get("upper_bound"),
                "probability_more": shadow_v3_4_row.get("probability_more"),
                "probability_less": shadow_v3_4_row.get("probability_less"),
                "probability_push": shadow_v3_4_row.get("probability_push"),
                "shadow_only": True,
            }
        )
    if shadow_v3_5_row:
        try:
            shadow_v3_5 = json.loads(str(shadow_v3_5_row.get("evidence_json") or "{}"))
        except json.JSONDecodeError:
            shadow_v3_5 = {"model_version": "player_history_v3_5", "warnings": ["Stored v3.5 evidence could not be parsed."]}
        shadow_v3_5.update(
            {
                "projected_mean": shadow_v3_5_row.get("projected_mean"),
                "projected_median": shadow_v3_5_row.get("projected_median"),
                "lower_bound": shadow_v3_5_row.get("lower_bound"),
                "upper_bound": shadow_v3_5_row.get("upper_bound"),
                "probability_more": shadow_v3_5_row.get("probability_more"),
                "probability_less": shadow_v3_5_row.get("probability_less"),
                "probability_push": shadow_v3_5_row.get("probability_push"),
                "shadow_only": True,
            }
        )
    packet = {
        "player": {
            "id": detail.get("player_id"),
            "name": detail.get("player_name"),
        },
        "game": {
            "id": detail.get("game_id"),
            "home_team": detail.get("home_team"),
            "away_team": detail.get("away_team"),
            "commence_time": detail.get("commence_time"),
        },
        "market": {
            "source": detail.get("source"),
            "source_label": "Bovada fallback" if detail.get("source") == "bovada_experimental" else "The Odds API",
            "source_trust": "experimental" if detail.get("source") == "bovada_experimental" else "primary",
            "provisional": detail.get("source") == "bovada_experimental",
            "learning_eligible": detail.get("source") == "the_odds_api",
            "bookmaker": detail.get("bookmaker"),
            "prop_type": detail.get("prop_type"),
            "market_label": detail.get("market_label"),
            "line_value": detail.get("line_value"),
            "over_price": detail.get("over_price"),
            "under_price": detail.get("under_price"),
            "source_updated_at": detail.get("source_updated_at"),
            "ingested_at": detail.get("ingested_at"),
        },
        "market_consensus": market_consensus_for_prop(prop_snapshot_id),
        "projection": projection,
        "minutes": evidence.get("minutes")
        or {
            "projected": detail.get("projected_minutes"),
            "season_avg": None,
            "last_5_avg": None,
            "last_10_avg": None,
            "volatility": None,
        },
        "minutes_projection": evidence.get("minutes_projection"),
        "minutes_scenarios": evidence.get("minutes_scenarios"),
        "rates": evidence.get("rates")
        or {
            "stat_key": stat_key,
            "season_per_min": detail.get("season_rate"),
            "last_5_per_min": detail.get("last5_rate"),
            "last_10_per_min": detail.get("last10_rate"),
        },
        "component_projection": evidence.get("component_projection"),
        "role_usage_context": evidence.get("role_usage_context"),
        "mean_adjustments": evidence.get("mean_adjustments") or [],
        "uncertainty": evidence.get("uncertainty"),
        "projection_diagnostics": evidence.get("projection_diagnostics"),
        "probability_model": evidence.get("probability_model")
        or {
            "analytical_more": detail.get("raw_probability_more"),
            "analytical_less": detail.get("raw_probability_less"),
            "empirical_hybrid_more": detail.get("empirical_probability_more"),
            "empirical_hybrid_less": detail.get("empirical_probability_less"),
            "calibrated_more": detail.get("calibrated_probability_more"),
            "calibrated_less": detail.get("calibrated_probability_less"),
            "calibration": {"profile_id": detail.get("probability_calibration_profile_id")},
        },
        "shadow_projection_v3_2": shadow_v3_2,
        "shadow_projection_v3_3": shadow_v3_3,
        "shadow_projection_v3_4": shadow_v3_4,
        "shadow_projection_v3_5": shadow_v3_5,
        "recent_logs": logs,
        "match_provenance": provenance,
        "team_assignment": team_assignment_provenance(int(detail["player_id"])),
        "availability": availability,
        "teammate_context": context.get("teammate_context") or evidence.get("teammate_context"),
        "opponent_context": context.get("opponent_context") or evidence.get("opponent_context"),
        "role_matchup_context": context.get("role_matchup_context") or evidence.get("role_matchup_context"),
        "game_context": game_context_block,
        "context_adjustments": context.get("context_adjustments") or evidence.get("context_adjustments"),
        "context_refresh": context_refresh,
        "hermes_edge_analysis": latest_edge_analysis(prop_snapshot_id),
        "readiness": readiness,
        "calibration": calibration,
        "drivers": detail.get("drivers") or [],
        "risks": [*(detail.get("risks") or []), *(calibration.get("reasons") or [])],
        "missing_data": detail.get("missing_data") or [],
        "formula": evidence.get("fantasy_scoring")
        or "Projected minutes x weighted per-minute rate; fallback uses market-price proxy when logs are unavailable.",
    }
    packet.update(
        conviction_for_evidence(
            packet,
            prop_snapshot_id=prop_snapshot_id,
            projection_id=detail.get("projection_id"),
            recommendation_id=detail.get("recommendation_id"),
            store=False,
        )
    )
    return packet


def projection_audit() -> dict[str, Any]:
    board = dashboard(include_secondary=False)
    props = board["props"]
    model_counts: dict[str, int] = {}
    missing_logs = 0
    low_sample_size = 0
    low_confidence_matches = 0
    sample_sizes: dict[str, int] = {"0": 0, "1-4": 0, "5-9": 0, "10+": 0}
    warnings: list[str] = []
    for prop in props:
        model = prop.get("model_version") or "unknown"
        model_counts[model] = model_counts.get(model, 0) + 1
        provenance = match_provenance(int(prop["player_id"]))
        sample_size = int(provenance.get("logs_sample_size") or 0)
        if sample_size == 0:
            missing_logs += 1
            sample_sizes["0"] += 1
        elif sample_size < 5:
            low_sample_size += 1
            sample_sizes["1-4"] += 1
        elif sample_size < 10:
            sample_sizes["5-9"] += 1
        else:
            sample_sizes["10+"] += 1
        if float(provenance.get("match_confidence") or 0) < 0.85:
            low_confidence_matches += 1
    if missing_logs:
        warnings.append(f"{missing_logs} latest props have no matched player logs.")
    if low_sample_size:
        warnings.append(f"{low_sample_size} latest props have fewer than 5 matched player logs.")
    if low_confidence_matches:
        warnings.append(f"{low_confidence_matches} latest props depend on low-confidence player matching.")
    return {
        "total_latest_props": len(props),
        "model_counts": model_counts,
        "player_history_v1": model_counts.get("player_history_v1", 0),
        "player_history_v2": model_counts.get("player_history_v2", 0),
        "player_history_v3": model_counts.get("player_history_v3", 0),
        "fallback_market_proxy_v0": model_counts.get("fallback_market_proxy_v0", 0),
        "missing_logs": missing_logs,
        "low_sample_size": low_sample_size,
        "low_confidence_matches": low_confidence_matches,
        "sample_size_buckets": sample_sizes,
        "coverage": model_readiness_coverage(),
        "blockers": dashboard_grouped(include_secondary=False).get("blockers"),
        "warnings": warnings,
    }
