from __future__ import annotations

import html
import json
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .entity_matching import ensure_player, ensure_team, find_player_match, normalize_name
from .queries_common import parse_datetime


STATUSES = {"available", "probable", "questionable", "doubtful", "out", "inactive", "unknown"}
UNAVAILABLE_STATUSES = {"out", "inactive"}
UNRESOLVED_STATUSES = {"questionable", "doubtful"}


def normalize_status(value: str | None) -> str:
    text = normalize_name(value)
    if not text:
        return "unknown"
    if "available" in text or "active" == text:
        return "available"
    if "probable" in text:
        return "probable"
    if "questionable" in text or "game time" in text:
        return "questionable"
    if "doubtful" in text:
        return "doubtful"
    if text in {"out", "inactive"} or " out" in f" {text}" or "inactive" in text:
        return "out" if "inactive" not in text else "inactive"
    return "unknown"


def freshness_status(fetched_at: str | None, report_date: str | None = None, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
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
        parts = [part.strip() for part in re.split(r"\s{2,}|\s+\|\s+| - ", before) if part.strip()]
        if len(parts) >= 2:
            team_name, player_name = parts[-2], parts[-1]
        elif len(parts) == 1:
            team_name, player_name = None, parts[0]
        else:
            continue
        if len(player_name.split()) < 2:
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
) -> dict[str, Any]:
    normalized_status = normalize_status(status)
    fetched_at = fetched_at or datetime.now(timezone.utc).isoformat()
    team_id = ensure_team(source, None, team_name) if team_name else None
    match = find_player_match(player_name, team_id=team_id)
    player_id = match.get("player_id") if match.get("matched") else ensure_player(source, None, player_name, team_id=team_id)
    fresh = freshness_status(fetched_at, report_date)
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_status_snapshots(
              player_id, source, source_player_name, team_id, team_name, status,
              injury_description, report_date, game_id, fetched_at, freshness_status,
              confidence, raw_payload_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
        raw_payload=payload,
    )


async def refresh_injuries() -> dict[str, Any]:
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

    rows, parse_warnings = parse_official_report(raw)
    warnings.extend(parse_warnings)
    report_id = _insert_report("wnba_official", raw, {"url": url, "status_code": status_code, "parsed_rows": len(rows)})
    inserted = 0
    for row in rows:
        upsert_status_snapshot(
            player_name=row["player_name"],
            team_name=row.get("team_name"),
            status=row["status"],
            injury_description=row.get("injury_description"),
            source="wnba_official",
            confidence=0.8,
            raw_payload=row,
        )
        inserted += 1
    return {
        "source": "wnba_official",
        "report_id": report_id,
        "status": "success" if inserted else "warning",
        "statuses_inserted": inserted,
        "warnings": warnings,
    }


def latest_availability(player_id: int, game_id: int | None = None) -> dict[str, Any]:
    params: list[Any] = [player_id]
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
            {game_clause}
            """,
            params,
        ).fetchone()
    if not row:
        return {
            "player_status": "unknown",
            "injury_description": None,
            "source": None,
            "fetched_at": None,
            "freshness_status": "missing",
            "confidence": 0.0,
            "warnings": ["No injury or availability status is stored for this player."],
        }
    data = row_to_dict(row) or {}
    data["freshness_status"] = freshness_status(data.get("fetched_at"), data.get("report_date"))
    warnings: list[str] = []
    if data["freshness_status"] != "fresh":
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
        "warnings": warnings,
    }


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
                GROUP BY status, freshness_status
                ORDER BY count DESC
                """
            ).fetchall()
        )
        covered = row_to_dict(
            conn.execute("SELECT COUNT(DISTINCT player_id) AS players_covered FROM player_status_snapshots").fetchone()
        )
    stale_missing = sum(int(row["count"]) for row in counts if row["freshness_status"] != "fresh")
    return {
        "source": "wnba_official",
        "latestReport": latest_report,
        "playersCovered": (covered or {}).get("players_covered", 0),
        "staleOrMissingCount": stale_missing,
        "statusCounts": counts,
    }
