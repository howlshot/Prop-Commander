from __future__ import annotations

import re
import unicodedata
from typing import Any

from ..db import connect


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
        row = conn.execute(
            "SELECT id FROM players WHERE normalized_name = ? AND sport = 'WNBA' ORDER BY CASE WHEN team_id IS NULL THEN 1 ELSE 0 END, id LIMIT 1",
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
                  entity_type, internal_id, canonical_id, source, source_id, source_name, confidence, updated_at
                )
                VALUES ('player', ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (player_id, player_id, source, source_id, name, 1.0),
            )
        return player_id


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
