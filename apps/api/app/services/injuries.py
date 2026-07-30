from __future__ import annotations

import html
import json
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .entity_matching import _latest_prop_player_rows, ensure_player, ensure_team, find_player_match, normalize_name
from .queries_common import parse_datetime


STATUSES = {"available", "probable", "questionable", "doubtful", "out", "inactive", "unknown"}
UNAVAILABLE_STATUSES = {"out", "inactive"}
UNRESOLVED_STATUSES = {"questionable", "doubtful"}
STRICT_UNKNOWN_BLOCKS = "strict_unknown_blocks"
ASSUME_AVAILABLE_UNLESS_LISTED = "assume_available_unless_listed"
WNBA_TEAM_NAMES = [
    "Atlanta Dream",
    "Chicago Sky",
    "Connecticut Sun",
    "Dallas Wings",
    "Golden State Valkyries",
    "Indiana Fever",
    "Las Vegas Aces",
    "Los Angeles Sparks",
    "Minnesota Lynx",
    "New York Liberty",
    "Phoenix Mercury",
    "Seattle Storm",
    "Washington Mystics",
    "Toronto Tempo",
    "Portland Fire",
]
INVALID_OFFICIAL_PLAYER_NAMES = {
    "user logged",
    "log in",
    "sign in",
    "sign up",
    "account menu",
    "privacy policy",
    "terms conditions",
}
INVALID_OFFICIAL_PLAYER_TOKENS = {
    "cookie",
    "copyright",
    "logged",
    "navigation",
    "newsletter",
    "privacy",
    "sign in",
    "sign up",
    "terms of use",
}


def normalize_status(value: str | None) -> str:
    text = normalize_name(value)
    if not text:
        return "unknown"
    if "available" in text or "active" == text:
        return "available"
    if "probable" in text:
        return "probable"
    if "questionable" in text or "game time" in text or "day to day" in text:
        # ESPN reports short-term absences as "Day-To-Day", which carries the same
        # operational meaning as questionable: the player may or may not play.
        return "questionable"
    if "doubtful" in text:
        return "doubtful"
    if text in {"out", "inactive"} or " out" in f" {text}" or "inactive" in text:
        return "out" if "inactive" not in text else "inactive"
    return "unknown"


def freshness_status(
    fetched_at: str | None,
    report_date: str | None = None,
    now: datetime | None = None,
    expires_at: str | None = None,
    expired_at: str | None = None,
) -> str:
    now = now or datetime.now(timezone.utc)
    if expired_at:
        return "stale"
    parsed_expiry = parse_datetime(expires_at)
    if parsed_expiry is not None and parsed_expiry.astimezone(timezone.utc) <= now:
        return "stale"
    parsed = parse_datetime(fetched_at)
    if parsed is None:
        return "missing"
    age = now - parsed.astimezone(timezone.utc)
    if age <= timedelta(hours=30):
        return "fresh"
    if report_date:
        try:
            if datetime.fromisoformat(report_date[:10]).date() > now.date():
                return "future_report_expected"
        except ValueError:
            pass
    return "stale"


def _strip_html(text: str) -> str:
    text = re.sub(r"<script\\b[^>]*>.*?</script>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<style\\b[^>]*>.*?</style>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", "\n", text)
    text = html.unescape(text)
    return re.sub(r"\n{2,}", "\n", text)


def _plausible_official_player_name(value: str | None) -> bool:
    normalized = normalize_name(value)
    if not normalized or normalized in INVALID_OFFICIAL_PLAYER_NAMES:
        return False
    if any(token in normalized for token in INVALID_OFFICIAL_PLAYER_TOKENS):
        return False
    words = normalized.split()
    return 2 <= len(words) <= 6 and all(any(char.isalpha() for char in word) for word in words)


def _known_player_names() -> set[str]:
    with connect() as conn:
        rows = conn.execute("SELECT name FROM players WHERE name IS NOT NULL").fetchall()
    return {normalize_name(row["name"]) for row in rows if normalize_name(row["name"])}


def _validate_official_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    known = _known_player_names()
    valid: list[dict[str, Any]] = []
    rejected: list[str] = []
    for row in rows:
        player_name = str(row.get("player_name") or "").strip()
        normalized = normalize_name(player_name)
        if not _plausible_official_player_name(player_name) or normalized not in known:
            rejected.append(player_name or "missing player name")
            continue
        valid.append(row)
    warnings: list[str] = []
    if rejected:
        warnings.append(f"Rejected {len(rejected)} unsafe or unmatched official injury row(s).")
    if rows and not valid:
        warnings.append("Official injury report shape was unsafe: no parsed player names matched the stored WNBA player index.")
    return valid, warnings


def parse_official_report(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Best-effort parser for public injury report text.

    The official page shape can change. This parser only accepts rows where a
    known status token is present near a plausible player/team string.
    """
    plain = _strip_html(text)
    warnings: list[str] = []
    rows: list[dict[str, Any]] = []
    status_pattern = re.compile(r"\b(available|probable|questionable|doubtful|out|inactive)\b", re.IGNORECASE)
    for raw_line in plain.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if len(line) < 10:
            continue
        match = status_pattern.search(line)
        if not match:
            continue
        before = line[: match.start()].strip(" -:|")
        after = line[match.end() :].strip(" -:|")
        team_name = next((team for team in WNBA_TEAM_NAMES if normalize_name(before).startswith(normalize_name(team))), None)
        if team_name:
            player_name = before[len(team_name) :].strip(" -:|")
        else:
            parts = [part.strip() for part in re.split(r"\s{2,}|\s+\|\s+| - ", before) if part.strip()]
            if len(parts) >= 2:
                team_name, player_name = parts[-2], parts[-1]
            elif len(parts) == 1:
                team_name, player_name = None, parts[0]
            else:
                continue
        if not _plausible_official_player_name(player_name):
            continue
        rows.append(
            {
                "player_name": player_name,
                "team_name": team_name,
                "status": normalize_status(match.group(1)),
                "injury_description": after or None,
                "raw": line,
            }
        )
    if not rows:
        warnings.append("Official injury report fetched, but no safe player status rows were parsed.")
    return rows, warnings


def _parse_report_date(plain: str) -> str | None:
    patterns = [
        r"\b(20\d{2}-\d{1,2}-\d{1,2})\b",
        r"\b(?:updated|report date|as of)\s*:?\s*([A-Z][a-z]+\.?\s+\d{1,2},?\s+20\d{2})",
        r"\b([A-Z][a-z]+\.?\s+\d{1,2},?\s+20\d{2})",
    ]
    for pattern in patterns:
        match = re.search(pattern, plain, flags=re.IGNORECASE)
        if not match:
            continue
        value = match.group(1).replace(".", "")
        for fmt in ("%Y-%m-%d", "%B %d, %Y", "%B %d %Y", "%b %d, %Y", "%b %d %Y"):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                pass
    return None


def parse_report_coverage(text: str, rows: list[dict[str, Any]] | None = None, warnings: list[str] | None = None) -> dict[str, Any]:
    plain = re.sub(r"\s+", " ", _strip_html(text))
    warnings = list(warnings or [])
    rows = rows or []
    teams: set[str] = set()
    for row in rows:
        if row.get("team_name"):
            teams.add(str(row["team_name"]))
    for team in WNBA_TEAM_NAMES:
        if normalize_name(team) and normalize_name(team) in normalize_name(plain):
            teams.add(team)

    games: list[dict[str, str]] = []
    team_list = sorted(teams)
    for away in team_list:
        for home in team_list:
            if away == home:
                continue
            away_name = re.escape(away)
            home_name = re.escape(home)
            if re.search(rf"{away_name}\s+(?:@|at|vs\.?|versus)\s+{home_name}", plain, flags=re.IGNORECASE):
                games.append({"away_team": away, "home_team": home, "display_name": f"{away} @ {home}"})
    unique_games: list[dict[str, str]] = []
    seen_games: set[tuple[str, str]] = set()
    for game in games:
        key = (game["away_team"], game["home_team"])
        if key not in seen_games:
            unique_games.append(game)
            seen_games.add(key)

    explicit_coverage = bool(re.search(r"\b(teams covered|games covered|matchups|injury report)\b", plain, flags=re.IGNORECASE))
    parser_confidence = 0.8 if rows else 0.0
    if not rows:
        coverage_confidence = 0.0
        warnings.append("Official report coverage is not trusted because no validated player status rows were found.")
    elif unique_games:
        coverage_confidence = 0.9
    elif explicit_coverage and teams:
        coverage_confidence = 0.8
    elif teams:
        coverage_confidence = 0.55
    else:
        coverage_confidence = 0.0
        warnings.append("No confident team or game coverage was detected in the official injury report.")
    return {
        "report_date": _parse_report_date(plain),
        "teams_covered": team_list,
        "games_covered": unique_games,
        "parser_confidence": parser_confidence,
        "coverage_confidence": coverage_confidence,
        "warnings": warnings,
    }


def _insert_report(source: str, raw_text: str, raw_payload: dict[str, Any], report_date: str | None = None) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO injury_reports(source, source_report_id, report_date, raw_text, raw_payload_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (source, raw_payload.get("url") or source, report_date, raw_text, json_dumps(raw_payload)),
        )
        return int(cur.lastrowid)


def upsert_status_snapshot(
    player_name: str,
    status: str,
    team_name: str | None = None,
    injury_description: str | None = None,
    source: str = "manual",
    report_date: str | None = None,
    game_id: int | None = None,
    fetched_at: str | None = None,
    confidence: float = 1.0,
    raw_payload: dict[str, Any] | None = None,
    expires_at: str | None = None,
    note: str | None = None,
    status_scope: str | None = None,
    player_id: int | None = None,
    allow_create: bool = True,
) -> dict[str, Any]:
    """Store an availability observation.

    ``allow_create=False`` refuses to invent a player when the name does not match
    anything already known. Automated feeds must use it: silently creating an
    entity from a third-party injury row would corrupt identity and let a
    fabricated player carry a status. Callers get an empty dict back and are
    expected to surface the row for review instead.
    """
    normalized_status = normalize_status(status)
    fetched_at = fetched_at or datetime.now(timezone.utc).isoformat()
    if source == "manual" and not expires_at and not report_date:
        base_time = parse_datetime(fetched_at) or datetime.now(timezone.utc)
        expires_at = (base_time.astimezone(timezone.utc) + timedelta(hours=24)).isoformat()
    team_id = ensure_team(source, None, team_name) if team_name else None
    if player_id is None:
        match = find_player_match(player_name, team_id=team_id)
        if match.get("matched"):
            player_id = match.get("player_id")
        elif allow_create:
            player_id = ensure_player(source, None, player_name, team_id=team_id)
        else:
            return {}
    fresh = freshness_status(fetched_at, report_date, expires_at=expires_at)
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_status_snapshots(
              player_id, source, source_player_name, team_id, team_name, status,
              injury_description, report_date, game_id, fetched_at, freshness_status,
              confidence, expires_at, note, status_scope, raw_payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                player_id,
                source,
                player_name,
                team_id,
                team_name,
                normalized_status,
                injury_description,
                report_date,
                game_id,
                fetched_at,
                fresh,
                confidence,
                expires_at,
                note,
                status_scope,
                json_dumps(raw_payload or {}),
            ),
        )
        row = conn.execute("SELECT * FROM player_status_snapshots WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return row_to_dict(row) or {}


def manual_status(payload: dict[str, Any]) -> dict[str, Any]:
    return upsert_status_snapshot(
        player_name=str(payload["player_name"]),
        team_name=payload.get("team") or payload.get("team_name"),
        status=str(payload.get("status") or "unknown"),
        injury_description=payload.get("injury_description") or payload.get("note"),
        source="manual",
        report_date=payload.get("report_date"),
        game_id=payload.get("game_id"),
        confidence=1.0,
        expires_at=payload.get("expires_at"),
        note=payload.get("note"),
        status_scope=payload.get("status_scope") or ("game_day" if payload.get("game_id") else "player_global"),
        raw_payload=payload,
    )


def _player_review_row(prop_player_id: int) -> dict[str, Any] | None:
    return next((row for row in _latest_prop_player_rows() if int(row["prop_player_id"]) == int(prop_player_id)), None)


def _default_expiry_for_player(prop_player_id: int) -> str:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT MAX(g.commence_time) AS commence_time
            FROM player_prop_snapshots pps
            JOIN games g ON g.id = pps.game_id
            WHERE pps.player_id = ?
            """,
            (prop_player_id,),
        ).fetchone()
    parsed = parse_datetime(row["commence_time"] if row and row["commence_time"] else None)
    if parsed is not None:
        return (parsed.astimezone(timezone.utc) + timedelta(hours=5)).isoformat()
    return (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()


def mark_review_statuses(
    prop_player_ids: list[int],
    status: str,
    note: str | None = None,
    expires_at: str | None = None,
    status_scope: str | None = None,
) -> dict[str, Any]:
    from .repair_summary import readiness_impact, readiness_snapshot

    before = readiness_snapshot()
    normalized = normalize_status(status)
    updated: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for prop_player_id in prop_player_ids:
        row = _player_review_row(int(prop_player_id))
        if row is None:
            skipped.append({"prop_player_id": prop_player_id, "reason": "Prop player is not on the current board."})
            continue
        updated.append(
            upsert_status_snapshot(
                player_name=str(row.get("prop_player_name") or row.get("player_name") or ""),
                team_name=row.get("prop_team_name"),
                status=normalized,
                source="manual",
                confidence=1.0,
                expires_at=expires_at or _default_expiry_for_player(int(prop_player_id)),
                note=note or f"Marked {normalized} from current-board availability review.",
                status_scope=status_scope or "game_day",
                raw_payload={
                    "prop_player_id": prop_player_id,
                    "status": normalized,
                    "source": "availability_review_bulk",
                },
            )
        )
    return {
        "updated_count": len(updated),
        "skipped_count": len(skipped),
        "updated": updated,
        "skipped": skipped,
        "readiness_impact": readiness_impact(before),
    }


def clear_review_statuses(prop_player_ids: list[int]) -> dict[str, Any]:
    from .repair_summary import readiness_impact, readiness_snapshot

    before = readiness_snapshot()
    expired: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for prop_player_id in prop_player_ids:
        availability = latest_availability(int(prop_player_id))
        status_id = availability.get("status_id")
        if not status_id:
            skipped.append({"prop_player_id": prop_player_id, "reason": "No stored status to clear."})
            continue
        cleared = expire_status_snapshot(int(status_id))
        if cleared is None:
            skipped.append({"prop_player_id": prop_player_id, "reason": "Stored status was not found."})
        else:
            expired.append(cleared)
    return {
        "cleared_count": len(expired),
        "skipped_count": len(skipped),
        "cleared": expired,
        "skipped": skipped,
        "readiness_impact": readiness_impact(before),
    }


def update_status_snapshot(status_id: int, payload: dict[str, Any]) -> dict[str, Any] | None:
    with connect() as conn:
        existing = conn.execute("SELECT * FROM player_status_snapshots WHERE id = ?", (status_id,)).fetchone()
        if existing is None:
            return None
        fetched_at = payload.get("fetched_at") or existing["fetched_at"]
        report_date = payload.get("report_date") if "report_date" in payload else existing["report_date"]
        expires_at = payload.get("expires_at") if "expires_at" in payload else existing["expires_at"]
        expired_at = payload.get("expired_at") if "expired_at" in payload else existing["expired_at"]
        next_status = normalize_status(payload.get("status") or existing["status"])
        fresh = freshness_status(fetched_at, report_date, expires_at=expires_at, expired_at=expired_at)
        conn.execute(
            """
            UPDATE player_status_snapshots
            SET status = ?, injury_description = ?, report_date = ?, game_id = ?,
                fetched_at = ?, freshness_status = ?, expires_at = ?, expired_at = ?,
                note = ?, status_scope = ?, raw_payload_json = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                next_status,
                payload.get("injury_description") if "injury_description" in payload else existing["injury_description"],
                report_date,
                payload.get("game_id") if "game_id" in payload else existing["game_id"],
                fetched_at,
                fresh,
                expires_at,
                expired_at,
                payload.get("note") if "note" in payload else existing["note"],
                payload.get("status_scope") if "status_scope" in payload else existing["status_scope"],
                json_dumps(payload or {}),
                status_id,
            ),
        )
        row = conn.execute("SELECT * FROM player_status_snapshots WHERE id = ?", (status_id,)).fetchone()
    return row_to_dict(row)


def expire_status_snapshot(status_id: int) -> dict[str, Any] | None:
    now = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        existing = conn.execute("SELECT * FROM player_status_snapshots WHERE id = ?", (status_id,)).fetchone()
        if existing is None:
            return None
        conn.execute(
            """
            UPDATE player_status_snapshots
            SET expired_at = ?, freshness_status = 'stale', updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (now, status_id),
        )
        row = conn.execute("SELECT * FROM player_status_snapshots WHERE id = ?", (status_id,)).fetchone()
    return row_to_dict(row)


async def refresh_injuries(source: str | None = None) -> dict[str, Any]:
    """Refresh availability from the configured source.

    ESPN is the default because the official WNBA page renders client-side and a
    plain fetch of it yields no statuses at all.
    """
    selected = (source or get_settings().injury_source or "espn").lower()
    if selected == "espn":
        from .espn_injuries import refresh_espn_injuries

        return await refresh_espn_injuries()
    return await refresh_official_injury_report()


async def refresh_official_injury_report() -> dict[str, Any]:
    settings = get_settings()
    url = settings.injury_report_url
    warnings: list[str] = []
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "PropCommander/0.3"})
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status_code = getattr(response, "status", None)
    except Exception as exc:
        report_id = _insert_report("wnba_official", "", {"url": url, "error": str(exc)})
        return {
            "source": "wnba_official",
            "report_id": report_id,
            "status": "warning",
            "statuses_inserted": 0,
            "warnings": [f"Injury report fetch failed: {exc}"],
        }

    parsed_rows, parse_warnings = parse_official_report(raw)
    rows, validation_warnings = _validate_official_rows(parsed_rows)
    warnings.extend(parse_warnings)
    warnings.extend(validation_warnings)
    coverage = parse_report_coverage(raw, rows, warnings)
    warnings = coverage["warnings"]
    report_id = _insert_report(
        "wnba_official",
        raw,
        {
            "url": url,
            "status_code": status_code,
            "parsed_rows": len(rows),
            "raw_parsed_rows": len(parsed_rows),
            "warnings": warnings,
            **coverage,
        },
        report_date=coverage.get("report_date"),
    )
    inserted = 0
    unmatched: list[dict[str, Any]] = []
    for row in rows:
        stored = upsert_status_snapshot(
            player_name=row["player_name"],
            team_name=row.get("team_name"),
            status=row["status"],
            injury_description=row.get("injury_description"),
            source="wnba_official",
            report_date=coverage.get("report_date"),
            confidence=0.8,
            raw_payload=row,
            allow_create=False,
        )
        if stored:
            inserted += 1
        else:
            unmatched.append({"player_name": row["player_name"], "team_name": row.get("team_name")})
    if not inserted:
        # This path returned "warning" with zero statuses for six weeks while the
        # page it scrapes rendered client-side. A fetch that produces no usable
        # status is a failure, not a quiet success.
        warnings.append(
            "The official injury report produced no usable player statuses. The page is rendered "
            "client-side, so a plain fetch cannot see it. Availability is not being updated."
        )
    return {
        "source": "wnba_official",
        "report_id": report_id,
        "status": "success" if inserted else "failed",
        "statuses_inserted": inserted,
        "entries_parsed": len(rows),
        "matched": inserted,
        "unmatched": unmatched,
        "coverage": coverage,
        "warnings": warnings,
    }


def latest_availability(player_id: int, game_id: int | None = None, as_of: str | None = None) -> dict[str, Any]:
    policy = get_settings().availability_default_policy
    params: list[Any] = [player_id]
    as_of_clause = "AND datetime(COALESCE(fetched_at, created_at)) <= datetime(?)" if as_of else ""
    if as_of:
        params.append(as_of)
    game_clause = ""
    if game_id is not None:
        game_clause = "ORDER BY CASE WHEN game_id = ? THEN 0 WHEN game_id IS NULL THEN 1 ELSE 2 END, id DESC LIMIT 1"
        params.append(game_id)
    else:
        game_clause = "ORDER BY id DESC LIMIT 1"
    with connect() as conn:
        row = conn.execute(
            f"""
            SELECT *
            FROM player_status_snapshots
            WHERE player_id = ?
              {as_of_clause}
            {game_clause}
            """,
            params,
        ).fetchone()
    def default_available(reason: str, existing: dict[str, Any] | None = None) -> dict[str, Any]:
        existing = existing or {}
        payload = {
            "player_status": "available",
            "injury_description": None,
            "source": "availability_default_policy",
            "fetched_at": None,
            "freshness_status": "policy_default",
            "confidence": 0.5,
            "availability_policy": policy,
            "policy_default": True,
            "warnings": [
                "No explicit injury status found; assumed available by policy.",
                reason,
            ],
        }
        if existing:
            payload.update(
                {
                    "status_id": existing.get("id"),
                    "expires_at": existing.get("expires_at"),
                    "expired_at": existing.get("expired_at"),
                    "status_scope": existing.get("status_scope"),
                    "note": existing.get("note"),
                    "stored_player_status": existing.get("status"),
                    "stored_freshness_status": existing.get("freshness_status"),
                }
            )
        return payload

    if not row:
        if policy == ASSUME_AVAILABLE_UNLESS_LISTED:
            return default_available("No injury or availability status is stored for this player.")
        return {
            "player_status": "unknown",
            "injury_description": None,
            "source": None,
            "fetched_at": None,
            "freshness_status": "missing",
            "confidence": 0.0,
            "availability_policy": policy,
            "policy_default": False,
            "warnings": ["No injury or availability status is stored for this player."],
        }
    data = row_to_dict(row) or {}
    data["freshness_status"] = freshness_status(
        data.get("fetched_at"),
        data.get("report_date"),
        expires_at=data.get("expires_at"),
        expired_at=data.get("expired_at"),
    )
    if (
        policy == ASSUME_AVAILABLE_UNLESS_LISTED
        and data.get("status") in {"available", "probable", "unknown"}
        and data["freshness_status"] in {"missing", "stale"}
    ):
        return default_available(f"Stored availability status is {data.get('status')} but freshness is {data['freshness_status']}.", data)
    warnings: list[str] = []
    if data["freshness_status"] not in {"fresh", "policy_default"}:
        warnings.append(f"Availability data is {data['freshness_status']}.")
    if data["status"] in UNAVAILABLE_STATUSES:
        warnings.append(f"Player status is {data['status']}.")
    elif data["status"] in UNRESOLVED_STATUSES:
        warnings.append(f"Player availability is unresolved: {data['status']}.")
    return {
        "player_status": data["status"],
        "injury_description": data.get("injury_description"),
        "source": data.get("source"),
        "fetched_at": data.get("fetched_at"),
        "freshness_status": data["freshness_status"],
        "confidence": data.get("confidence"),
        "expires_at": data.get("expires_at"),
        "expired_at": data.get("expired_at"),
        "status_id": data.get("id"),
        "status_scope": data.get("status_scope"),
        "note": data.get("note"),
        "availability_policy": policy,
        "policy_default": False,
        "warnings": warnings,
    }


def _report_summary(report: dict[str, Any] | None) -> dict[str, Any] | None:
    if not report:
        return None
    raw_text = report.get("raw_text") or ""
    raw_payload = report.get("raw_payload_json") or "{}"
    payload: dict[str, Any] = {}
    try:
        payload = json.loads(raw_payload)
    except json.JSONDecodeError:
        payload = {}
    parsed_count = payload.get("parsed_rows")
    if report.get("source") == "wnba_official" and raw_text:
        reparsed, reparse_warnings = parse_official_report(raw_text)
        validated, validation_warnings = _validate_official_rows(reparsed)
        validation_warnings = [*reparse_warnings, *validation_warnings]
        if validation_warnings or len(validated) != int(parsed_count or 0):
            parsed_count = len(validated)
            payload["warnings"] = list(dict.fromkeys([*(payload.get("warnings") or []), *validation_warnings]))
            if not validated:
                payload["parser_confidence"] = 0.0
                payload["coverage_confidence"] = 0.0
                payload["teams_covered"] = []
                payload["games_covered"] = []
    warning_count = len(payload.get("warnings") or []) if isinstance(payload.get("warnings"), list) else 0
    parser_status = "parsed" if parsed_count else "unsafe_shape" if raw_text else "warning" if payload.get("error") else "missing"
    coverage = {
        "report_date": payload.get("report_date") or report.get("report_date"),
        "fetched_at": report.get("fetched_at"),
        "teams_covered": payload.get("teams_covered") or payload.get("covered_teams") or [],
        "games_covered": payload.get("games_covered") or [],
        "parser_confidence": payload.get("parser_confidence") or (0.8 if parsed_count else 0.0),
        "coverage_confidence": payload.get("coverage_confidence") or 0.0,
        "warnings": payload.get("warnings") or [],
    }
    return {
        "id": report.get("id"),
        "source": report.get("source"),
        "source_report_id": report.get("source_report_id"),
        "report_date": report.get("report_date"),
        "fetched_at": report.get("fetched_at"),
        "parsed_status_count": parsed_count,
        "warning_count": warning_count,
        "raw_text_length": len(raw_text),
        "raw_payload_size": len(raw_payload),
        "parser_status": parser_status,
        "coverage": coverage,
    }


def injury_report_raw(report_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM injury_reports WHERE id = ?", (report_id,)).fetchone())
    return row


def injuries_status() -> dict[str, Any]:
    with connect() as conn:
        latest_report = row_to_dict(
            conn.execute("SELECT * FROM injury_reports ORDER BY id DESC LIMIT 1").fetchone()
        )
        counts = rows_to_dicts(
            conn.execute(
                """
                SELECT status, freshness_status, COUNT(*) AS count
                FROM player_status_snapshots
                WHERE NOT (
                  source = 'wnba_official'
                  AND COALESCE(lower(trim(source_player_name)), '') IN ('user logged', 'log in', 'sign in', 'sign up', 'account menu')
                )
                GROUP BY status, freshness_status
                ORDER BY count DESC
                """
            ).fetchall()
        )
        covered = row_to_dict(
            conn.execute(
                """
                SELECT COUNT(DISTINCT player_id) AS players_covered
                FROM player_status_snapshots
                WHERE NOT (
                  source = 'wnba_official'
                  AND COALESCE(lower(trim(source_player_name)), '') IN ('user logged', 'log in', 'sign in', 'sign up', 'account menu')
                )
                """
            ).fetchone()
        )
        manual = row_to_dict(
            conn.execute("SELECT COUNT(*) AS manual_statuses FROM player_status_snapshots WHERE source = 'manual'").fetchone()
        )
        current = rows_to_dicts(
            conn.execute(
                """
                WITH latest AS (
                  SELECT MAX(id) AS id
                  FROM player_status_snapshots
                  WHERE NOT (
                    source = 'wnba_official'
                    AND COALESCE(lower(trim(source_player_name)), '') IN ('user logged', 'log in', 'sign in', 'sign up', 'account menu')
                  )
                  GROUP BY player_id
                )
                SELECT pss.*, p.name AS player_name, t.name AS normalized_team_name
                FROM latest
                JOIN player_status_snapshots pss ON pss.id = latest.id
                LEFT JOIN players p ON p.id = pss.player_id
                LEFT JOIN teams t ON t.id = pss.team_id
                ORDER BY
                  CASE pss.status
                    WHEN 'out' THEN 1 WHEN 'inactive' THEN 2 WHEN 'doubtful' THEN 3
                    WHEN 'questionable' THEN 4 WHEN 'probable' THEN 5 ELSE 6 END,
                  p.name
                LIMIT 200
                """
            ).fetchall()
        )
    stale_missing = sum(int(row["count"]) for row in counts if row["freshness_status"] != "fresh")
    freshness_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    for row in counts:
        freshness_counts[row["freshness_status"]] = freshness_counts.get(row["freshness_status"], 0) + int(row["count"])
        status_counts[row["status"]] = status_counts.get(row["status"], 0) + int(row["count"])
    for row in current:
        row["freshness_status"] = freshness_status(
            row.get("fetched_at"),
            row.get("report_date"),
            expires_at=row.get("expires_at"),
            expired_at=row.get("expired_at"),
        )
    summary = _report_summary(latest_report)
    payload: dict[str, Any] = {}
    if latest_report:
        try:
            payload = json.loads(latest_report.get("raw_payload_json") or "{}")
        except json.JSONDecodeError:
            payload = {}
    fresh_statuses = sum(count for key, count in freshness_counts.items() if key == "fresh")
    unmatched = payload.get("unmatched") or []
    # A feed that silently returns nothing is the failure mode this pipeline already
    # had for six weeks. Surface it as a health verdict rather than leaving the
    # reader to notice that a count is zero.
    health_warnings: list[str] = []
    if not latest_report:
        health = "never_run"
        health_warnings.append("Availability has never been fetched. Every player is assumed available by policy.")
    elif str(payload.get("status") or "") == "failed" or payload.get("error"):
        health = "failing"
        health_warnings.append(
            f"The last availability refresh failed: {payload.get('error') or 'no usable statuses were parsed'}."
        )
    elif not fresh_statuses:
        health = "stale"
        health_warnings.append("No availability status is currently fresh; projections fall back to policy default.")
    else:
        health = "healthy"
    if unmatched:
        health_warnings.append(
            f"{len(unmatched)} availability rows did not match a known player and were skipped rather than "
            "creating new players. Resolve them in identity review."
        )
    return {
        "source": get_settings().injury_source,
        "latestReport": summary,
        "playersCovered": (covered or {}).get("players_covered", 0),
        "staleOrMissingCount": stale_missing,
        "statusCounts": counts,
        "statusSummary": status_counts,
        "freshnessSummary": freshness_counts,
        "manualStatuses": (manual or {}).get("manual_statuses", 0),
        "currentStatuses": current,
        "health": health,
        "healthy": health == "healthy",
        "freshStatusCount": fresh_statuses,
        "unmatched": unmatched,
        "entriesParsed": payload.get("entries_parsed"),
        "warnings": health_warnings,
    }


def availability_review_queue() -> dict[str, Any]:
    from .availability_inference import availability_inference_decisions

    inference = availability_inference_decisions()
    decisions_by_player = {int(row["prop_player_id"]): row for row in inference.get("decisions") or []}
    rows: list[dict[str, Any]] = []
    for player in _latest_prop_player_rows():
        player_id = int(player["prop_player_id"])
        availability = latest_availability(player_id)
        needs_review = (
            availability.get("player_status") in {None, "unknown"}
            or availability.get("freshness_status") in {"missing", "stale"}
        )
        row = {
            "prop_player_id": player_id,
            "player_id": player_id,
            "player_name": player.get("prop_player_name"),
            "team_name": player.get("prop_team_name"),
            "team": player.get("prop_team_name"),
            "game_id": player.get("game_id"),
            "matchup": player.get("matchup_hint"),
            "matchup_hint": player.get("matchup_hint"),
            "markets_affected": player.get("markets_affected"),
            "prop_offer_count": player.get("prop_offer_count"),
            "availability": availability,
            "status_source": availability.get("source"),
            "needs_review": needs_review,
        }
        decision = decisions_by_player.get(player_id) or {}
        row.update(
            {
                "inference_result": decision.get("inference_result"),
                "skip_reason": decision.get("skip_reason"),
                "skip_details": decision.get("skip_details") or decision.get("details"),
            }
        )
        if needs_review:
            rows.append(row)
    return {
        "summary": {
            "needs_review": len(rows),
            "unknown_or_missing": sum(
                1 for row in rows if (row["availability"] or {}).get("player_status") in {None, "unknown"}
            ),
            "stale": sum(1 for row in rows if (row["availability"] or {}).get("freshness_status") == "stale"),
        },
        "coverage": inference.get("coverage"),
        "decisions": inference.get("decisions"),
        "rows": rows,
    }
