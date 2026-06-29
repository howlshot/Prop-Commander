from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..db import connect, row_to_dict, rows_to_dicts


def normalize_name(name: str | None) -> str:
    if not name:
        return ""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"['’`]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def ensure_team(source: str, source_id: str | None, name: str, abbreviation: str | None = None) -> int:
    normalized = normalize_name(name)
    with connect() as conn:
        if source_id:
            row = conn.execute("SELECT id FROM teams WHERE source = ? AND source_id = ?", (source, source_id)).fetchone()
            if row:
                return int(row["id"])
        row = conn.execute("SELECT id FROM teams WHERE normalized_name = ? AND sport = 'WNBA'", (normalized,)).fetchone()
        if row:
            team_id = int(row["id"])
            conn.execute(
                """
                UPDATE teams
                SET source = COALESCE(source, ?), source_id = COALESCE(source_id, ?),
                    abbreviation = COALESCE(abbreviation, ?), updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (source, source_id, abbreviation, team_id),
            )
            return team_id
        cur = conn.execute(
            """
            INSERT INTO teams(name, abbreviation, sport, normalized_name, source, source_id, updated_at)
            VALUES (?, ?, 'WNBA', ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (name, abbreviation, normalized, source, source_id),
        )
        return int(cur.lastrowid)


def ensure_player(source: str, source_id: str | None, name: str, team_id: int | None = None) -> int:
    normalized = normalize_name(name)
    with connect() as conn:
        if source_id:
            mapped = conn.execute(
                "SELECT canonical_id FROM entity_id_map WHERE entity_type = 'player' AND source = ? AND source_id = ?",
                (source, source_id),
            ).fetchone()
            if mapped and mapped["canonical_id"]:
                return int(mapped["canonical_id"])
        if team_id is not None:
            row = conn.execute(
                """
                SELECT id
                FROM players
                WHERE normalized_name = ? AND sport = 'WNBA' AND team_id = ?
                ORDER BY id
                LIMIT 1
                """,
                (normalized, team_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id FROM players WHERE normalized_name = ? AND sport = 'WNBA' ORDER BY CASE WHEN team_id IS NULL THEN 0 ELSE 1 END, id LIMIT 1",
                (normalized,),
            ).fetchone()
        if row:
            player_id = int(row["id"])
            conn.execute(
                """
                UPDATE players
                SET team_id = COALESCE(team_id, ?), source = COALESCE(source, ?),
                    source_id = COALESCE(source_id, ?), updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (team_id, source, source_id, player_id),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO players(name, team_id, sport, normalized_name, source, source_id, updated_at)
                VALUES (?, ?, 'WNBA', ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (name, team_id, normalized, source, source_id),
            )
            player_id = int(cur.lastrowid)

        if source_id:
            conn.execute(
                """
                INSERT OR IGNORE INTO entity_id_map(
                  entity_type, internal_id, canonical_id, source, source_id, source_name,
                  confidence, match_method, verified, updated_at
                )
                VALUES ('player', ?, ?, ?, ?, ?, ?, 'source_id', 1, CURRENT_TIMESTAMP)
                """,
                (player_id, player_id, source, source_id, name, 1.0),
            )
        return player_id


def create_identity_override(
    prop_player_id: int | None,
    prop_player_name: str | None,
    prop_team_name: str | None,
    stats_source_id: str,
    stats_player_id: int | None = None,
    stats_player_name: str | None = None,
    verified_by: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    if stats_player_id is None and not stats_source_id:
        raise ValueError("stats_source_id or stats_player_id is required.")
    with connect() as conn:
        if stats_player_id is None:
            row = conn.execute(
                "SELECT id, name FROM players WHERE source = 'espn' AND source_id = ? ORDER BY id LIMIT 1",
                (stats_source_id,),
            ).fetchone()
            if row:
                stats_player_id = int(row["id"])
                stats_player_name = stats_player_name or row["name"]
        cur = conn.execute(
            """
            INSERT INTO identity_overrides(
              prop_player_id, prop_player_name, prop_team_name, stats_source_id,
              stats_player_id, stats_player_name, verified_by, notes, active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                prop_player_id,
                prop_player_name,
                prop_team_name,
                stats_source_id,
                stats_player_id,
                stats_player_name,
                verified_by,
                notes,
            ),
        )
        override_id = int(cur.lastrowid)
        if prop_player_id is not None:
            conn.execute(
                """
                INSERT INTO entity_id_map(
                  entity_type, internal_id, canonical_id, source, source_id, source_name,
                  confidence, match_method, verified, verified_by, verified_at, notes, updated_at
                )
                VALUES ('player', ?, COALESCE(?, ?), 'manual_override', ?, ?, 1.0,
                        'manual_override', 1, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(entity_type, source, source_id) DO UPDATE SET
                  internal_id=excluded.internal_id,
                  canonical_id=excluded.canonical_id,
                  source_name=excluded.source_name,
                  confidence=excluded.confidence,
                  match_method=excluded.match_method,
                  verified=excluded.verified,
                  verified_by=excluded.verified_by,
                  verified_at=excluded.verified_at,
                  notes=excluded.notes,
                  updated_at=CURRENT_TIMESTAMP
                """,
                (
                    prop_player_id,
                    stats_player_id,
                    prop_player_id,
                    str(prop_player_id),
                    prop_player_name,
                    verified_by,
                    notes,
                ),
            )
        row = conn.execute("SELECT * FROM identity_overrides WHERE id = ?", (override_id,)).fetchone()
    return dict(row)


def update_identity_override(
    override_id: int,
    prop_player_id: int | None = None,
    prop_player_name: str | None = None,
    prop_team_name: str | None = None,
    stats_source_id: str | None = None,
    stats_player_id: int | None = None,
    stats_player_name: str | None = None,
    verified_by: str | None = None,
    notes: str | None = None,
) -> dict[str, Any] | None:
    with connect() as conn:
        existing = conn.execute("SELECT * FROM identity_overrides WHERE id = ? AND active = 1", (override_id,)).fetchone()
        if existing is None:
            return None
        next_prop_player_id = prop_player_id if prop_player_id is not None else existing["prop_player_id"]
        next_stats_source_id = stats_source_id or existing["stats_source_id"]
        next_stats_player_id = stats_player_id if stats_player_id is not None else existing["stats_player_id"]
        next_stats_player_name = stats_player_name or existing["stats_player_name"]
        if next_stats_player_id is None and next_stats_source_id:
            row = conn.execute(
                "SELECT id, name FROM players WHERE source = 'espn' AND source_id = ? ORDER BY id LIMIT 1",
                (next_stats_source_id,),
            ).fetchone()
            if row:
                next_stats_player_id = int(row["id"])
                next_stats_player_name = next_stats_player_name or row["name"]
        conn.execute(
            """
            UPDATE identity_overrides
            SET prop_player_id = ?, prop_player_name = ?, prop_team_name = ?,
                stats_source_id = ?, stats_player_id = ?, stats_player_name = ?,
                verified_by = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                next_prop_player_id,
                prop_player_name if prop_player_name is not None else existing["prop_player_name"],
                prop_team_name if prop_team_name is not None else existing["prop_team_name"],
                next_stats_source_id,
                next_stats_player_id,
                next_stats_player_name,
                verified_by if verified_by is not None else existing["verified_by"],
                notes if notes is not None else existing["notes"],
                override_id,
            ),
        )
        if next_prop_player_id is not None:
            conn.execute(
                """
                INSERT INTO entity_id_map(
                  entity_type, internal_id, canonical_id, source, source_id, source_name,
                  confidence, match_method, verified, verified_by, verified_at, notes, updated_at
                )
                VALUES ('player', ?, COALESCE(?, ?), 'manual_override', ?, ?, 1.0,
                        'manual_override', 1, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(entity_type, source, source_id) DO UPDATE SET
                  internal_id=excluded.internal_id,
                  canonical_id=excluded.canonical_id,
                  source_name=excluded.source_name,
                  confidence=excluded.confidence,
                  match_method=excluded.match_method,
                  verified=excluded.verified,
                  verified_by=excluded.verified_by,
                  verified_at=excluded.verified_at,
                  notes=excluded.notes,
                  updated_at=CURRENT_TIMESTAMP
                """,
                (
                    next_prop_player_id,
                    next_stats_player_id,
                    next_prop_player_id,
                    str(next_prop_player_id),
                    prop_player_name if prop_player_name is not None else existing["prop_player_name"],
                    verified_by if verified_by is not None else existing["verified_by"],
                    notes if notes is not None else existing["notes"],
                ),
            )
        row = conn.execute("SELECT * FROM identity_overrides WHERE id = ?", (override_id,)).fetchone()
    return row_to_dict(row)


def delete_identity_override(override_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        existing = conn.execute("SELECT * FROM identity_overrides WHERE id = ? AND active = 1", (override_id,)).fetchone()
        if existing is None:
            return None
        conn.execute(
            "UPDATE identity_overrides SET active = 0, deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (override_id,),
        )
        if existing["prop_player_id"] is not None:
            conn.execute(
                """
                DELETE FROM entity_id_map
                WHERE entity_type = 'player' AND source = 'manual_override' AND source_id = ?
                """,
                (str(existing["prop_player_id"]),),
            )
    return row_to_dict(existing)


def matching_candidates(name: str | None = None, team: str | None = None, limit: int = 25) -> list[dict[str, Any]]:
    normalized = normalize_name(name)
    team_normalized = normalize_name(team)
    params: list[Any] = []
    filters = ["pgl.id IS NOT NULL"]
    if normalized:
        filters.append("p.normalized_name LIKE ?")
        params.append(f"%{normalized}%")
    if team_normalized:
        filters.append("COALESCE(t.normalized_name, '') LIKE ?")
        params.append(f"%{team_normalized}%")
    params.append(limit)
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  p.id AS stats_player_id,
                  p.name AS stats_player_name,
                  p.source AS player_source,
                  p.source_id AS stats_source_id,
                  t.name AS team_name,
                  COUNT(pgl.id) AS logs_sample_size,
                  MAX(pgl.source_player_id) AS latest_source_player_id,
                  MAX(pgl.game_date) AS latest_game_date
                FROM players p
                JOIN player_game_logs pgl ON pgl.player_id = p.id
                LEFT JOIN teams t ON t.id = p.team_id
                WHERE {' AND '.join(filters)}
                GROUP BY p.id, p.name, p.source, p.source_id, t.name
                ORDER BY
                  CASE WHEN p.normalized_name = ? THEN 0 ELSE 1 END,
                  logs_sample_size DESC,
                  p.name
                LIMIT ?
                """,
                [*params[:-1], normalized, params[-1]],
            ).fetchall()
        )
    for row in rows:
        row["stats_source_id"] = row.get("stats_source_id") or row.get("latest_source_player_id")
    return rows


def _latest_prop_player_rows() -> list[dict[str, Any]]:
    with connect() as conn:
        sync = conn.execute(
            "SELECT * FROM source_sync_runs WHERE source = 'the_odds_api' AND status = 'success' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        clauses: list[str] = []
        params: list[Any] = []
        if sync:
            has_sync_rows = conn.execute(
                "SELECT 1 FROM player_prop_snapshots WHERE sync_run_id = ? LIMIT 1",
                (sync["id"],),
            ).fetchone()
            if has_sync_rows:
                clauses.append("pps.sync_run_id = ?")
                params.append(sync["id"])
            else:
                clauses.append("pps.ingested_at >= ?")
                params.append(sync["started_at"])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  p.id AS prop_player_id,
                  p.name AS prop_player_name,
                  p.normalized_name,
                  COALESCE(t.name, p.team_assignment_team_name) AS prop_team_name,
                  MIN(pps.game_id) AS game_id,
                  COUNT(pps.id) AS prop_offer_count,
                  COUNT(DISTINCT pps.prop_type) AS markets_affected,
                  MAX(g.away_team || ' @ ' || g.home_team) AS matchup_hint,
                  MAX(g.commence_time) AS commence_time
                FROM player_prop_snapshots pps
                JOIN players p ON p.id = pps.player_id
                LEFT JOIN teams t ON t.id = p.team_id
                LEFT JOIN games g ON g.id = pps.game_id
                {where}
                GROUP BY p.id, p.name, p.normalized_name, t.name
                ORDER BY p.name
                """,
                params,
            ).fetchall()
        )


def _exact_logged_candidates(prop_player_name: str, prop_team_name: str | None = None) -> list[dict[str, Any]]:
    normalized = normalize_name(prop_player_name)
    team_normalized = normalize_name(prop_team_name)
    filters = ["p.normalized_name = ?", "pgl.id IS NOT NULL"]
    params: list[Any] = [normalized]
    if team_normalized:
        filters.append("COALESCE(t.normalized_name, '') = ?")
        params.append(team_normalized)
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT
                  p.id AS stats_player_id,
                  p.name AS stats_player_name,
                  p.source_id AS stats_source_id,
                  t.name AS team_name,
                  COUNT(pgl.id) AS logs_sample_size,
                  MAX(pgl.source_player_id) AS latest_source_player_id,
                  MAX(pgl.game_date) AS latest_game_date
                FROM players p
                JOIN player_game_logs pgl ON pgl.player_id = p.id
                LEFT JOIN teams t ON t.id = p.team_id
                WHERE {' AND '.join(filters)}
                GROUP BY p.id, p.name, p.source_id, t.name
                ORDER BY logs_sample_size DESC, p.name
                """,
                params,
            ).fetchall()
        )


def _stats_player_override_collision(prop_player_id: int, stats_player_id: int | None) -> bool:
    if stats_player_id is None:
        return False
    with connect() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM identity_overrides
            WHERE active = 1
              AND stats_player_id = ?
              AND COALESCE(prop_player_id, -1) != ?
            LIMIT 1
            """,
            (stats_player_id, prop_player_id),
        ).fetchone()
    return row is not None


def identity_review_queue() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for player in _latest_prop_player_rows():
        prop_player_id = int(player["prop_player_id"])
        provenance = match_provenance(prop_player_id)
        exact_candidates = _exact_logged_candidates(str(player["prop_player_name"]), player.get("prop_team_name"))
        if not exact_candidates and not player.get("prop_team_name"):
            exact_candidates = _exact_logged_candidates(str(player["prop_player_name"]))
        best_candidate = exact_candidates[0] if exact_candidates else None
        collision = _stats_player_override_collision(prop_player_id, (best_candidate or {}).get("stats_player_id"))
        can_verify = bool(best_candidate) and len(exact_candidates) == 1 and not collision and int(best_candidate["logs_sample_size"] or 0) > 0
        if provenance.get("match_method") in {"source_id", "manual_override"} and float(provenance.get("match_confidence") or 0) >= 1:
            status = "verified"
        elif provenance.get("match_method") == "ambiguous":
            status = "ambiguous"
        elif not provenance.get("matched"):
            status = "unmatched"
        elif float(provenance.get("match_confidence") or 0) < 0.85:
            status = "low_confidence"
        else:
            status = "reviewed"
        rows.append(
            {
                **player,
                "status": status,
                "current_match": {
                    "matched": provenance.get("matched"),
                    "match_method": provenance.get("match_method"),
                    "match_confidence": provenance.get("match_confidence"),
                    "stats_player_id": provenance.get("stats_player_id"),
                    "stats_player_name": provenance.get("stats_player_name"),
                    "stats_source_player_id": provenance.get("stats_source_player_id"),
                    "logs_sample_size": provenance.get("logs_sample_size") or 0,
                },
                "best_candidate": best_candidate,
                "candidate_count": len(exact_candidates),
                "can_verify": can_verify,
                "verification_reason": "safe_unique_logged_candidate"
                if can_verify
                else "collision"
                if collision
                else "requires_manual_review",
            }
        )
    actionable = [row for row in rows if row["status"] in {"low_confidence", "unmatched", "ambiguous"}]
    return {
        "summary": {
            "total_current_board_players": len(rows),
            "needs_review": len(actionable),
            "safe_to_verify": sum(1 for row in actionable if row.get("can_verify")),
            "verified": sum(1 for row in rows if row.get("status") == "verified"),
        },
        "rows": actionable,
        "all_rows": rows,
    }


def verify_identity_review(prop_player_id: int, verified_by: str | None = "settings") -> dict[str, Any]:
    queue = identity_review_queue()
    row = next((item for item in queue["all_rows"] if int(item["prop_player_id"]) == prop_player_id), None)
    if row is None:
        raise ValueError("Prop player is not on the current board.")
    if not row.get("can_verify"):
        raise ValueError(f"Identity row is not safe to verify: {row.get('verification_reason')}.")
    candidate = row.get("best_candidate") or {}
    stats_source_id = candidate.get("stats_source_id") or candidate.get("latest_source_player_id")
    if not stats_source_id:
        raise ValueError("Candidate is missing a source player ID.")
    return create_identity_override(
        prop_player_id=prop_player_id,
        prop_player_name=str(row.get("prop_player_name") or ""),
        prop_team_name=row.get("prop_team_name"),
        stats_source_id=str(stats_source_id),
        stats_player_id=int(candidate["stats_player_id"]),
        stats_player_name=candidate.get("stats_player_name"),
        verified_by=verified_by,
        notes="manual_verified_unique_name",
    )


def verify_safe_identity_reviews(verified_by: str | None = "daily_prep") -> dict[str, Any]:
    from .repair_summary import readiness_impact, readiness_snapshot

    before = readiness_snapshot()
    queue = identity_review_queue()
    verified: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for row in queue["rows"]:
        prop_player_id = int(row["prop_player_id"])
        if not row.get("can_verify"):
            skipped.append(
                {
                    "prop_player_id": prop_player_id,
                    "player_name": row.get("prop_player_name"),
                    "reason": row.get("verification_reason") or "requires_manual_review",
                }
            )
            continue
        try:
            verified.append(verify_identity_review(prop_player_id, verified_by=verified_by))
        except ValueError as exc:
            skipped.append(
                {
                    "prop_player_id": prop_player_id,
                    "player_name": row.get("prop_player_name"),
                    "reason": str(exc),
                }
            )
    return {
        "verified_count": len(verified),
        "skipped_count": len(skipped),
        "verified": verified,
        "skipped": skipped,
        "readiness_impact": readiness_impact(before),
        "warnings": [f"{len(skipped)} identity rows still require manual review."] if skipped else [],
    }


def verify_selected_identity_reviews(prop_player_ids: list[int], verified_by: str | None = "settings") -> dict[str, Any]:
    from .repair_summary import readiness_impact, readiness_snapshot

    before = readiness_snapshot()
    queue = identity_review_queue()
    rows = {int(row["prop_player_id"]): row for row in queue["all_rows"]}
    verified: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for prop_player_id in prop_player_ids:
        row = rows.get(int(prop_player_id))
        if row is None:
            skipped.append({"prop_player_id": prop_player_id, "reason": "Prop player is not on the current board."})
            continue
        if not row.get("can_verify"):
            skipped.append(
                {
                    "prop_player_id": prop_player_id,
                    "player_name": row.get("prop_player_name"),
                    "reason": row.get("verification_reason") or "requires_manual_review",
                }
            )
            continue
        try:
            verified.append(verify_identity_review(int(prop_player_id), verified_by=verified_by))
        except ValueError as exc:
            skipped.append(
                {
                    "prop_player_id": prop_player_id,
                    "player_name": row.get("prop_player_name"),
                    "reason": str(exc),
                }
            )
    return {
        "verified_count": len(verified),
        "skipped_count": len(skipped),
        "verified": verified,
        "skipped": skipped,
        "readiness_impact": readiness_impact(before),
        "warnings": [f"{len(skipped)} selected identity rows were not verified."] if skipped else [],
    }


def list_identity_overrides(active_only: bool = True) -> list[dict[str, Any]]:
    clause = "WHERE io.active = 1" if active_only else ""
    with connect() as conn:
        return rows_to_dicts(
            conn.execute(
                f"""
                SELECT io.*, p.name AS current_prop_player_name, sp.name AS current_stats_player_name,
                       t.name AS current_stats_team_name,
                       COUNT(pgl.id) AS logs_sample_size
                FROM identity_overrides io
                LEFT JOIN players p ON p.id = io.prop_player_id
                LEFT JOIN players sp ON sp.id = io.stats_player_id
                LEFT JOIN teams t ON t.id = sp.team_id
                LEFT JOIN player_game_logs pgl ON pgl.player_id = io.stats_player_id
                {clause}
                GROUP BY io.id
                ORDER BY io.updated_at DESC, io.id DESC
                """
            ).fetchall()
        )


def find_player_match(name: str, team_id: int | None = None) -> dict[str, Any]:
    normalized = normalize_name(name)
    with connect() as conn:
        params: list[Any] = [normalized]
        team_clause = ""
        if team_id is not None:
            team_clause = " AND (team_id = ? OR team_id IS NULL)"
            params.append(team_id)
        row = conn.execute(
            f"""
            SELECT id, name, team_id
            FROM players
            WHERE normalized_name = ? {team_clause}
            ORDER BY CASE WHEN team_id IS NULL THEN 1 ELSE 0 END, id
            LIMIT 1
            """,
            params,
        ).fetchone()
    if not row:
        return {"matched": False, "normalized_name": normalized, "missing_data": [f"No player match for {name}."]}
    return {
        "matched": True,
        "player_id": int(row["id"]),
        "player_name": row["name"],
        "team_id": row["team_id"],
        "normalized_name": normalized,
        "confidence": 0.9 if row["team_id"] else 0.75,
        "missing_data": [],
    }


def unmatched_prop_players() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT p.id, p.name
            FROM player_prop_snapshots pps
            JOIN players p ON p.id = pps.player_id
            LEFT JOIN player_game_logs pgl ON pgl.player_id = p.id
            WHERE pgl.id IS NULL
            ORDER BY p.name
            """
        ).fetchall()
    return [{"player_id": row["id"], "name": row["name"]} for row in rows]


def match_provenance(player_id: int) -> dict[str, Any]:
    with connect() as conn:
        override = conn.execute(
            """
            SELECT *
            FROM identity_overrides
            WHERE prop_player_id = ?
              AND active = 1
            ORDER BY id DESC
            LIMIT 1
            """,
            (player_id,),
        ).fetchone()
        if override:
            return {
                "matched": True,
                "match_method": "manual_override",
                "match_confidence": 1.0,
                "verified": True,
                "stats_player_id": override["stats_player_id"],
                "stats_player_name": override["stats_player_name"],
                "stats_source_player_id": override["stats_source_id"],
                "logs_sample_size": _logs_sample_size(override["stats_player_id"]),
                "notes": override["notes"],
            }
        direct = conn.execute(
            """
            SELECT pgl.player_id, pgl.source_player_id, COUNT(*) AS logs_sample_size
            FROM player_game_logs pgl
            WHERE pgl.player_id = ?
            GROUP BY pgl.player_id, pgl.source_player_id
            ORDER BY logs_sample_size DESC
            LIMIT 1
            """,
            (player_id,),
        ).fetchone()
        if direct:
            return {
                "matched": True,
                "match_method": "source_id",
                "match_confidence": 1.0,
                "verified": True,
                "stats_player_id": direct["player_id"],
                "stats_source_player_id": direct["source_player_id"],
                "logs_sample_size": direct["logs_sample_size"],
            }
        team_match = conn.execute(
            """
            SELECT pstat.id AS stats_player_id, pstat.name AS stats_player_name,
                   pgl.source_player_id, COUNT(*) AS logs_sample_size
            FROM players podds
            JOIN players pstat
              ON pstat.normalized_name = podds.normalized_name
             AND pstat.sport = podds.sport
             AND podds.team_id IS NOT NULL
             AND pstat.team_id = podds.team_id
            JOIN player_game_logs pgl ON pgl.player_id = pstat.id
            WHERE podds.id = ?
            GROUP BY pstat.id, pstat.name, pgl.source_player_id
            ORDER BY logs_sample_size DESC, pstat.id
            LIMIT 2
            """,
            (player_id,),
        ).fetchall()
        if len(team_match) == 1:
            row = team_match[0]
            return {
                "matched": True,
                "match_method": "team_name",
                "match_confidence": 0.92,
                "verified": False,
                "stats_player_id": row["stats_player_id"],
                "stats_player_name": row["stats_player_name"],
                "stats_source_player_id": row["source_player_id"],
                "logs_sample_size": row["logs_sample_size"],
            }
        fallback = conn.execute(
            """
            SELECT pstat.id AS stats_player_id, pstat.name AS stats_player_name,
                   pgl.source_player_id, COUNT(*) AS logs_sample_size
            FROM players podds
            JOIN players pstat
              ON pstat.normalized_name = podds.normalized_name
             AND pstat.sport = podds.sport
            JOIN player_game_logs pgl ON pgl.player_id = pstat.id
            WHERE podds.id = ?
            GROUP BY pstat.id, pstat.name, pgl.source_player_id
            ORDER BY logs_sample_size DESC, pstat.id
            """,
            (player_id,),
        ).fetchall()
    if len(fallback) > 1:
        return {
            "matched": False,
            "match_method": "ambiguous",
            "match_confidence": 0.0,
            "verified": False,
            "stats_player_id": None,
            "stats_source_player_id": None,
            "logs_sample_size": 0,
            "candidates": [
                {
                    "stats_player_id": row["stats_player_id"],
                    "stats_player_name": row["stats_player_name"],
                    "stats_source_player_id": row["source_player_id"],
                    "logs_sample_size": row["logs_sample_size"],
                }
                for row in fallback
            ],
        }
    if fallback:
        row = fallback[0]
        return {
            "matched": True,
            "match_method": "normalized_name",
            "match_confidence": 0.78,
            "verified": False,
            "stats_player_id": row["stats_player_id"],
            "stats_player_name": row["stats_player_name"],
            "stats_source_player_id": row["source_player_id"],
            "logs_sample_size": row["logs_sample_size"],
        }
    return {
        "matched": False,
        "match_method": "none",
        "match_confidence": 0.0,
        "verified": False,
        "stats_player_id": None,
        "stats_source_player_id": None,
        "logs_sample_size": 0,
    }


def _logs_sample_size(player_id: int | None) -> int:
    if player_id is None:
        return 0
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS count FROM player_game_logs WHERE player_id = ?", (player_id,)).fetchone()
    return int(row["count"] or 0)


def matching_status() -> dict[str, Any]:
    with connect() as conn:
        players = rows_to_dicts(
            conn.execute(
                """
                SELECT p.id, p.name, t.name AS team_name,
                       MAX(g.home_team || ' vs ' || g.away_team) AS matchup_hint,
                       COUNT(pps.id) AS prop_count
                FROM players p
                JOIN player_prop_snapshots pps ON pps.player_id = p.id
                LEFT JOIN teams t ON t.id = p.team_id
                LEFT JOIN games g ON g.id = pps.game_id
                GROUP BY p.id, p.name, t.name
                ORDER BY p.name
                """
            ).fetchall()
        )
    unmatched: list[dict[str, Any]] = []
    low_confidence: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    high_confidence = 0
    manual_overrides = 0
    source_id_matches = 0
    team_aware_matches = 0
    matched = 0
    for player in players:
        provenance = match_provenance(int(player["id"]))
        if provenance["match_method"] == "ambiguous":
            ambiguous.append(
                {
                    "player_id": player["id"],
                    "player_name": player["name"],
                    "prop_player_id": player["id"],
                    "prop_player_name": player["name"],
                    "prop_team": player.get("team_name"),
                    "matchup_hint": player.get("matchup_hint"),
                    "prop_count": player["prop_count"],
                    "candidates": provenance.get("candidates", []),
                    "reason": "ambiguous_normalized_name",
                }
            )
            continue
        if not provenance["matched"]:
            unmatched.append(
                {
                    "player_id": player["id"],
                    "player_name": player["name"],
                    "prop_player_id": player["id"],
                    "prop_player_name": player["name"],
                    "prop_team": player.get("team_name"),
                    "matchup_hint": player.get("matchup_hint"),
                    "prop_count": player["prop_count"],
                    "reason": "no_stat_player_match",
                }
            )
            continue
        matched += 1
        if float(provenance["match_confidence"]) >= 0.85:
            high_confidence += 1
        if provenance["match_method"] == "manual_override":
            manual_overrides += 1
        if provenance["match_method"] == "source_id":
            source_id_matches += 1
        if provenance["match_method"] == "team_name":
            team_aware_matches += 1
        if float(provenance["match_confidence"]) < 0.85:
            low_confidence.append(
                {
                    "player_id": player["id"],
                    "player_name": player["name"],
                    "prop_player_id": player["id"],
                    "prop_player_name": player["name"],
                    "prop_team": player.get("team_name"),
                    "matchup_hint": player.get("matchup_hint"),
                    "matched_player_id": provenance.get("stats_player_id"),
                    "matched_player_name": provenance.get("stats_player_name") or provenance.get("stats_player_id"),
                    "stats_source_player_id": provenance.get("stats_source_player_id"),
                    "matched_to": provenance.get("stats_player_name") or provenance.get("stats_player_id"),
                    "match_method": provenance["match_method"],
                    "match_confidence": provenance["match_confidence"],
                    "confidence": provenance["match_confidence"],
                    "logs_sample_size": provenance.get("logs_sample_size") or 0,
                    "prop_count": player["prop_count"],
                    "reason": provenance["match_method"],
                }
            )
    overrides = list_identity_overrides(active_only=True)
    summary = {
        "total_prop_players": len(players),
        "matched_players": matched,
        "high_confidence_matches": high_confidence,
        "unmatched_players": len(unmatched),
        "ambiguous_matches": len(ambiguous),
        "ambiguous_players": len(ambiguous),
        "low_confidence_matches": len(low_confidence),
        "manual_overrides": manual_overrides,
        "source_id_matches": source_id_matches,
        "team_aware_matches": team_aware_matches,
    }
    return {
        "summary": summary,
        "total_prop_players": len(players),
        "matched_players": matched,
        "high_confidence_matches": high_confidence,
        "unmatched_players": len(unmatched),
        "ambiguous_players": len(ambiguous),
        "ambiguous_matches": len(ambiguous),
        "low_confidence_matches": len(low_confidence),
        "manual_overrides": manual_overrides,
        "source_id_matches": source_id_matches,
        "team_aware_matches": team_aware_matches,
        "unmatched": unmatched[:100],
        "ambiguous": ambiguous[:100],
        "low_confidence": low_confidence[:100],
        "manual_override_rows": overrides[:100],
    }
