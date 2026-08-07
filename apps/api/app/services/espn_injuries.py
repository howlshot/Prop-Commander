"""ESPN availability ingestion.

The previous availability source fetched the official WNBA injury page over plain
HTTP. That page renders client-side, so the stored documents contained no player
names and no status designations at all: fifteen fetches across six weeks produced
statuses for a single player, while every projection ran with "assume available by
policy". Nothing failed loudly, so the gap was invisible.

ESPN publishes the same information as JSON on the host already used for player
logs. This module reads it, maps it onto known players, and refuses to do either
of the two things that would quietly corrupt the record:

* it never invents a player from a feed row, and
* it never reports success when it parsed nothing usable.

The feed carries current state only. There is no history and it cannot be
backfilled, so each observation is stamped with the time *we* fetched it rather
than the time the news broke. ``latest_availability`` filters on that stamp, which
is what keeps a decision from claiming knowledge it did not have.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import get_settings
from ..db import connect
from .entity_matching import normalize_name
from .injuries import _insert_report, normalize_status, upsert_status_snapshot


ESPN_SOURCE = "espn"
ESPN_INJURY_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/wnba/injuries"
REQUEST_TIMEOUT_SECONDS = 25

# Statuses ESPN is known to emit. Anything outside this set still flows through
# normalize_status, but is counted so an unexpected vocabulary shows up as a
# warning rather than being silently mapped to "unknown".
KNOWN_ESPN_STATUSES = {"out", "day-to-day", "questionable", "doubtful", "probable", "active", "available"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _player_by_espn_id(source_id: Any) -> int | None:
    """Resolve an ESPN athlete id through the stored identity map."""
    if source_id in (None, ""):
        return None
    with connect() as conn:
        row = conn.execute(
            """
            SELECT COALESCE(canonical_id, internal_id) AS player_id
            FROM entity_id_map
            WHERE entity_type='player' AND source=? AND source_id=?
            LIMIT 1
            """,
            (ESPN_SOURCE, str(source_id)),
        ).fetchone()
    return int(row["player_id"]) if row and row["player_id"] is not None else None


def _player_by_name(name: str | None) -> int | None:
    normalized = normalize_name(name)
    if not normalized:
        return None
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id FROM players
            WHERE normalized_name=?
            ORDER BY CASE WHEN team_id IS NULL THEN 1 ELSE 0 END, id
            LIMIT 1
            """,
            (normalized,),
        ).fetchone()
    return int(row["id"]) if row else None


def parse_espn_injuries(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Flatten the nested team/injury payload into observation rows."""
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    teams = payload.get("injuries")
    if not isinstance(teams, list):
        return [], ["ESPN injuries payload had no 'injuries' array; the feed shape may have changed."]
    unexpected: set[str] = set()
    for team in teams:
        if not isinstance(team, dict):
            continue
        team_name = team.get("displayName")
        for entry in team.get("injuries") or []:
            if not isinstance(entry, dict):
                continue
            athlete = entry.get("athlete") or {}
            raw_status = str(entry.get("status") or "").strip()
            if raw_status and raw_status.lower() not in KNOWN_ESPN_STATUSES:
                unexpected.add(raw_status)
            details = entry.get("details") or {}
            rows.append(
                {
                    "espn_athlete_id": athlete.get("id"),
                    "player_name": athlete.get("displayName") or athlete.get("shortName"),
                    "team_name": team_name,
                    "raw_status": raw_status,
                    "status": normalize_status(raw_status),
                    "reported_at": entry.get("date"),
                    "return_date": details.get("returnDate"),
                    "injury_description": entry.get("shortComment") or entry.get("longComment"),
                    "injury_type": details.get("type"),
                    "injury_side": details.get("side"),
                    "source_entry_id": entry.get("id"),
                }
            )
    if unexpected:
        warnings.append(
            "ESPN reported status values this build does not recognise: " + ", ".join(sorted(unexpected)) + "."
        )
    return rows, warnings


def _note(row: dict[str, Any]) -> str | None:
    """Human-readable context for the operator.

    The feed's ``returnDate`` is an *expected return*, not an expiry of what we
    know. Treating it as ``expires_at`` marks a status we fetched seconds ago as
    stale whenever the expected return is today or tomorrow, which silently drops
    the player back to "assumed available" precisely when the information matters
    most. It is recorded as context instead; freshness stays governed by when we
    fetched, and the feed drops players once they return.
    """
    parts: list[str] = []
    detail = " ".join(str(value) for value in (row.get("injury_side"), row.get("injury_type")) if value).strip()
    if detail:
        parts.append(detail)
    if row.get("return_date"):
        parts.append(f"expected return {row['return_date']}")
    if row.get("reported_at"):
        parts.append(f"reported {row['reported_at']}")
    return "; ".join(parts) or None


async def refresh_espn_injuries(*, url: str | None = None) -> dict[str, Any]:
    """Fetch ESPN availability and store one observation per matched player."""
    target = url or ESPN_INJURY_URL
    fetched_at = _now()
    try:
        # No User-Agent header. ESPN's site API returns 403 when one is sent and
        # 200 when none is. The sibling game-context module was fixed for this on
        # 2026-08-05; that commit claimed availability was unaffected, which was
        # wrong - the header here is set on the request rather than the client,
        # so a check of the AsyncClient constructor alone missed it, and this feed
        # had already been dark for a day.
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(target)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # network, HTTP, or JSON decode
        report_id = _insert_report(ESPN_SOURCE, "", {"url": target, "error": str(exc), "fetched_at": fetched_at})
        return {
            "source": ESPN_SOURCE,
            "report_id": report_id,
            "status": "failed",
            "statuses_inserted": 0,
            "entries_parsed": 0,
            "matched": 0,
            "unmatched": [],
            "warnings": [f"ESPN availability fetch failed: {exc}"],
        }

    rows, warnings = parse_espn_injuries(payload)
    inserted = 0
    matched_rows: list[dict[str, Any]] = []
    matched_player_ids: list[int] = []
    unmatched: list[dict[str, Any]] = []
    for row in rows:
        player_id = _player_by_espn_id(row.get("espn_athlete_id")) or _player_by_name(row.get("player_name"))
        if player_id is None:
            # Deliberately not created. An unrecognised name is an identity problem
            # to resolve, not a licence to add a player from a third-party feed.
            unmatched.append(
                {
                    "player_name": row.get("player_name"),
                    "team_name": row.get("team_name"),
                    "status": row.get("status"),
                    "espn_athlete_id": row.get("espn_athlete_id"),
                }
            )
            continue
        stored = upsert_status_snapshot(
            player_name=row.get("player_name") or "",
            status=row.get("raw_status") or row.get("status") or "unknown",
            team_name=row.get("team_name"),
            injury_description=row.get("injury_description"),
            source=ESPN_SOURCE,
            fetched_at=fetched_at,
            confidence=0.9,
            note=_note(row),
            status_scope="player_global",
            raw_payload=row,
            player_id=player_id,
            allow_create=False,
        )
        if stored:
            inserted += 1
            matched_rows.append(row)
            matched_player_ids.append(int(player_id))

    # A player who has dropped off the injury report has returned. Nothing else
    # ever says so, and without this an 'out' flag lives forever: teammates keep
    # getting minutes redistributed around an absence that ended days ago, which
    # is the exact error the absence work exists to remove, applied backwards.
    #
    # Guarded on rows being non-empty so a dark or empty feed is never read as
    # "the whole league is healthy". If nothing matched, the NOT IN comparison
    # against an empty set updates nothing, which is the safe direction.
    expired = 0
    if rows and matched_player_ids:
        placeholders = ",".join("?" for _ in matched_player_ids)
        with connect() as conn:
            cur = conn.execute(
                f"""
                UPDATE player_status_snapshots
                SET expired_at = ?, freshness_status = 'stale', updated_at = CURRENT_TIMESTAMP
                WHERE source = ? AND expired_at IS NULL AND player_id IS NOT NULL
                  AND player_id NOT IN ({placeholders})
                """,
                (fetched_at, ESPN_SOURCE, *matched_player_ids),
            )
            expired = int(cur.rowcount or 0)
    if expired:
        warnings.append(f"{expired} player(s) dropped off the injury report and were marked returned.")

    status = "success"
    if not rows:
        status = "failed"
        warnings.append(
            "ESPN availability returned no injury entries. Treat availability as unverified and do not "
            "assume the league is healthy."
        )
    elif not inserted:
        status = "failed"
        warnings.append(
            f"ESPN availability parsed {len(rows)} entries but matched none to known players. "
            "Availability is not being updated; resolve the identity mismatches before relying on it."
        )
    elif unmatched:
        status = "warning"
        warnings.append(
            f"{len(unmatched)} ESPN availability rows did not match a known player and were skipped: "
            + ", ".join(sorted({str(item['player_name']) for item in unmatched})[:8])
            + "."
        )

    report_id = _insert_report(
        ESPN_SOURCE,
        "",
        {
            "url": target,
            "fetched_at": fetched_at,
            "entries_parsed": len(rows),
            "matched": inserted,
            "unmatched": unmatched,
            "status": status,
            "warnings": warnings,
            "status_counts": {
                value: sum(1 for row in matched_rows if row.get("status") == value)
                for value in sorted({row.get("status") for row in matched_rows if row.get("status")})
            },
        },
        report_date=str(fetched_at)[:10],
    )
    return {
        "source": ESPN_SOURCE,
        "report_id": report_id,
        "status": status,
        "statuses_inserted": inserted,
        "statuses_expired": expired,
        "entries_parsed": len(rows),
        "matched": inserted,
        "unmatched": unmatched,
        "warnings": warnings,
    }
