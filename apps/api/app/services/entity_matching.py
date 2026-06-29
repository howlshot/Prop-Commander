from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..db import connect, rows_to_dicts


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
              stats_player_id, stats_player_name, verified_by, notes
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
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
                SELECT p.id, p.name, COUNT(pps.id) AS prop_count
                FROM players p
                JOIN player_prop_snapshots pps ON pps.player_id = p.id
                GROUP BY p.id, p.name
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
                    "matched_to": provenance.get("stats_player_name") or provenance.get("stats_player_id"),
                    "confidence": provenance["match_confidence"],
                    "prop_count": player["prop_count"],
                    "reason": provenance["match_method"],
                }
            )
    return {
        "total_prop_players": len(players),
        "matched_players": matched,
        "high_confidence_matches": high_confidence,
        "unmatched_players": len(unmatched),
        "ambiguous_players": len(ambiguous),
        "low_confidence_matches": len(low_confidence),
        "manual_overrides": manual_overrides,
        "source_id_matches": source_id_matches,
        "team_aware_matches": team_aware_matches,
        "unmatched": unmatched[:100],
        "ambiguous": ambiguous[:100],
        "low_confidence": low_confidence[:100],
    }
