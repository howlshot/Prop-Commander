"""Free game context (spread and total) from ESPN.

A T-60 capture buys four player markets plus spreads and totals, and The Odds API
charges per market per event, so game context is a third of every capture's cost.
On a 500-credit monthly allowance that is the difference between roughly 83 and
125 game captures - about ten extra slates a month, which matters when the goal is
twenty independent T-60 dates.

ESPN publishes a book's spread and over/under in the ``pickcenter`` block of the
same summary endpoint already used for box scores, at no cost.

This is a *fallback*, not a peer of the paid feed. Rows are written under their own
bookmaker so provenance stays visible, and :func:`game_context` prefers trusted
rows wherever they exist: ESPN relays a single book's number, which would
otherwise be medianed together with that same book's real line and double-count
it. Player prop lines are never sourced here - only spread and total.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from ..db import connect, json_dumps, row_to_dict
from .entity_matching import normalize_name

ESPN_SOURCE = "espn"
ESPN_CONTEXT_BOOKMAKER_KEY = "espn_pickcenter"
ESPN_CONTEXT_BOOKMAKER_TITLE = "ESPN Pickcenter"
SCOREBOARD_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/scoreboard"
SUMMARY_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/summary"
REQUEST_TIMEOUT_SECONDS = 25


def espn_context_bookmaker_id() -> int | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM bookmakers WHERE source=? AND bookmaker_key=?",
            (ESPN_SOURCE, ESPN_CONTEXT_BOOKMAKER_KEY),
        ).fetchone()
    return int(row["id"]) if row else None


def _ensure_bookmaker() -> int:
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO bookmakers(source, bookmaker_key, title) VALUES (?,?,?)",
            (ESPN_SOURCE, ESPN_CONTEXT_BOOKMAKER_KEY, ESPN_CONTEXT_BOOKMAKER_TITLE),
        )
        row = conn.execute(
            "SELECT id FROM bookmakers WHERE source=? AND bookmaker_key=?",
            (ESPN_SOURCE, ESPN_CONTEXT_BOOKMAKER_KEY),
        ).fetchone()
    return int(row["id"])


def _start_sync_run() -> int:
    with connect() as conn:
        return int(
            conn.execute(
                """
                INSERT INTO source_sync_runs(source, sync_type, status, market_mode, metadata_json)
                VALUES (?, 'game_context', 'running', 'espn_pickcenter', '{}')
                """,
                (ESPN_SOURCE,),
            ).lastrowid
        )


def _finish_sync_run(sync_run_id: int, status: str, message: str, metadata: dict[str, Any]) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE source_sync_runs
            SET status=?, message=?, finished_at=CURRENT_TIMESTAMP, metadata_json=?
            WHERE id=?
            """,
            (status, message, json_dumps(metadata), sync_run_id),
        )


def _resolve_target_game(home: str | None, away: str | None, date: str | None) -> dict[str, Any] | None:
    """Find the board game these teams and date refer to.

    Projections key off the odds-feed game, so that is what context must attach to;
    an ESPN row would never be read. Matching is on normalised team names and date
    rather than the reconciliation link, because context is most valuable for games
    that have not been reconciled yet.
    """
    if not home or not away or not date:
        return None
    with connect() as conn:
        rows = [
            dict(row)
            for row in conn.execute(
                """
                SELECT id, home_team, away_team, source, commence_time, game_date
                FROM games
                WHERE COALESCE(game_date, substr(commence_time,1,10)) = ?
                  AND source = 'the_odds_api'
                """,
                (date,),
            ).fetchall()
        ]
    home_key, away_key = normalize_name(home), normalize_name(away)
    for candidate in rows:
        if normalize_name(candidate.get("home_team")) == home_key and normalize_name(candidate.get("away_team")) == away_key:
            return candidate
    # Deliberately board games only. Context written against an ESPN-sourced game
    # row is never read: projections key off the odds-feed game, so attaching it
    # there would report a credit saving that was not actually made.
    return None


def _pickcenter_line(summary: dict[str, Any]) -> dict[str, Any] | None:
    """Extract one spread/total pair, preferring an entry that has both."""
    entries = [entry for entry in (summary.get("pickcenter") or []) if isinstance(entry, dict)]
    entries += [entry for entry in (summary.get("odds") or []) if isinstance(entry, dict)]
    for entry in entries:
        spread = entry.get("spread")
        total = entry.get("overUnder")
        if spread is None and total is None:
            continue
        return {
            "provider": (entry.get("provider") or {}).get("name"),
            "spread": float(spread) if spread is not None else None,
            "total": float(total) if total is not None else None,
        }
    return None


def _write_context(
    *,
    game: dict[str, Any],
    line: dict[str, Any],
    bookmaker_id: int,
    sync_run_id: int,
    fetched_at: str,
) -> int:
    """Store spread/total as game odds rows the existing context builder understands."""
    written = 0
    with connect() as conn:
        if line.get("spread") is not None:
            # ESPN's spread is quoted for the home team, matching the odds feed's
            # convention of naming the team the number applies to.
            conn.execute(
                """
                INSERT INTO game_odds_snapshots(
                  game_id, bookmaker_id, market_key, outcome_name, price, point,
                  source_updated_at, sync_run_id, ingested_at
                ) VALUES (?,?,'spreads',?,NULL,?,?,?,?)
                """,
                (game["id"], bookmaker_id, game.get("home_team"), line["spread"], fetched_at, sync_run_id, fetched_at),
            )
            conn.execute(
                """
                INSERT INTO game_odds_snapshots(
                  game_id, bookmaker_id, market_key, outcome_name, price, point,
                  source_updated_at, sync_run_id, ingested_at
                ) VALUES (?,?,'spreads',?,NULL,?,?,?,?)
                """,
                (game["id"], bookmaker_id, game.get("away_team"), -line["spread"], fetched_at, sync_run_id, fetched_at),
            )
            written += 2
        if line.get("total") is not None:
            for outcome in ("Over", "Under"):
                conn.execute(
                    """
                    INSERT INTO game_odds_snapshots(
                      game_id, bookmaker_id, market_key, outcome_name, price, point,
                      source_updated_at, sync_run_id, ingested_at
                    ) VALUES (?,?,'totals',?,NULL,?,?,?,?)
                    """,
                    (game["id"], bookmaker_id, outcome, line["total"], fetched_at, sync_run_id, fetched_at),
                )
            written += 2
    return written


async def refresh_espn_game_context(*, days_ahead: int = 1) -> dict[str, Any]:
    """Fetch spread and total for upcoming games from ESPN, spending no credits."""
    sync_run_id = _start_sync_run()
    fetched_at = datetime.now(timezone.utc).isoformat()
    bookmaker_id = _ensure_bookmaker()
    warnings: list[str] = []
    dates = [
        (datetime.now(timezone.utc) + timedelta(days=offset)).strftime("%Y%m%d")
        for offset in range(0, max(0, days_ahead) + 1)
    ]
    events: list[dict[str, Any]] = []
    try:
        # No User-Agent header on purpose. ESPN's site API began returning 403 to
        # this one while serving the same URL fine with no UA at all - verified
        # three times each way. The other two ESPN callers here never set one,
        # which is why box scores and availability kept working while only game
        # context broke. Sending nothing is both what works and the honest thing
        # to send; a spoofed browser string would be a lie that also gets blocked.
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            seen_event_ids: set[str] = set()
            for date_text in dates:
                response = await client.get(SCOREBOARD_URL, params={"dates": date_text})
                response.raise_for_status()
                for event in response.json().get("events") or []:
                    # Scoreboard windows overlap at timezone boundaries, so the same
                    # game can arrive twice and would otherwise be written twice.
                    event_id = str(event.get("id") or "")
                    if event_id and event_id in seen_event_ids:
                        continue
                    seen_event_ids.add(event_id)
                    events.append(event)
            matched = 0
            written = 0
            unresolved: list[str] = []
            for event in events:
                competition = (event.get("competitions") or [{}])[0]
                competitors = competition.get("competitors") or []
                home = next((c for c in competitors if c.get("homeAway") == "home"), None)
                away = next((c for c in competitors if c.get("homeAway") == "away"), None)
                home_name = ((home or {}).get("team") or {}).get("displayName")
                away_name = ((away or {}).get("team") or {}).get("displayName")
                start = str(event.get("date") or "")[:10]
                target = _resolve_target_game(home_name, away_name, start)
                if target is None:
                    unresolved.append(f"{away_name} @ {home_name} on {start}")
                    continue
                summary_response = await client.get(SUMMARY_URL, params={"event": event.get("id")})
                summary_response.raise_for_status()
                line = _pickcenter_line(summary_response.json())
                if not line:
                    unresolved.append(f"{away_name} @ {home_name}: no pickcenter line published")
                    continue
                written += _write_context(
                    game=target, line=line, bookmaker_id=bookmaker_id, sync_run_id=sync_run_id, fetched_at=fetched_at
                )
                matched += 1
    except Exception as exc:
        _finish_sync_run(sync_run_id, "failed", f"ESPN game context fetch failed: {exc}", {"error": str(exc)})
        return {
            "source": ESPN_SOURCE,
            "sync_run_id": sync_run_id,
            "status": "failed",
            "events": len(events),
            "games_updated": 0,
            "rows_written": 0,
            "estimated_credits_saved": 0,
            "warnings": [f"ESPN game context fetch failed: {exc}"],
        }

    if not events:
        status = "failed"
        warnings.append("ESPN returned no scheduled games, so no game context could be captured.")
    elif not matched:
        status = "failed"
        warnings.append(
            f"ESPN returned {len(events)} games but none matched a stored board game. "
            "Game context attaches to odds-feed games only, so refresh the board first."
        )
    else:
        status = "success"
    if unresolved:
        warnings.append("Skipped: " + "; ".join(unresolved[:6]) + ".")
    # Spreads and totals are two of the six markets a T-60 capture would buy.
    saved = matched * 2
    metadata = {
        "events": len(events),
        "games_updated": matched,
        "rows_written": written,
        "estimated_credits_saved": saved,
        "unresolved": unresolved,
    }
    _finish_sync_run(sync_run_id, status, f"Captured free game context for {matched} games.", metadata)
    return {
        "source": ESPN_SOURCE,
        "sync_run_id": sync_run_id,
        "status": status,
        "events": len(events),
        "games_updated": matched,
        "rows_written": written,
        "estimated_credits_saved": saved,
        "warnings": warnings,
    }
