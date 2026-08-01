#!/usr/bin/env python
"""Collapse duplicate player rows onto one canonical row per person.

Ingests created a fresh player row instead of reusing the existing one, so a
single player accumulated dozens of rows: 59% of the table was duplicates and one
name held 41 rows. Only one row per name ever carried game logs, which is why
projections still worked - they fall back to a name lookup - but anything keying
off the prop's own player id silently found nothing. That is what stopped the
absence adjustment from ever firing.

The canonical row is the one with the most game logs, then the lowest id. Every
table referencing a player is repointed before the duplicates are deleted.

    python scripts/dedupe_players.py            dry run, shows what would change
    python scripts/dedupe_players.py --apply    do it, after backing up

Refuses to merge a name where more than one row carries game logs: that would be
two different people sharing a name, and merging them would corrupt both.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get("PROP_COMMANDER_DB", ROOT / "data" / "app.db"))

# Every column in the schema that points at players.id.
REFERENCES: tuple[tuple[str, str], ...] = (
    ("player_prop_snapshots", "player_id"),
    ("player_game_logs", "player_id"),
    ("player_status_snapshots", "player_id"),
    ("closing_line_snapshots", "player_id"),
    ("supplemental_prop_offers", "player_id"),
    ("context_player_updates", "player_id"),
    ("context_prop_impacts", "player_id"),
    ("model_evaluation_samples", "player_id"),
    ("market_consensus_snapshots", "player_id"),
    ("watchlist_items", "player_id"),
    ("identity_overrides", "prop_player_id"),
    ("entity_id_map", "internal_id"),
    ("entity_id_map", "canonical_id"),
)


def _groups(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT normalized_name, COUNT(*) AS c FROM players
        WHERE normalized_name IS NOT NULL AND normalized_name <> ''
        GROUP BY normalized_name HAVING c > 1
        ORDER BY c DESC
        """
    ).fetchall()
    out = []
    for row in rows:
        members = conn.execute(
            """
            SELECT p.id,
              (SELECT COUNT(*) FROM player_game_logs l WHERE l.player_id = p.id) AS logs
            FROM players p WHERE p.normalized_name = ?
            ORDER BY logs DESC, p.id
            """,
            (row["normalized_name"],),
        ).fetchall()
        out.append(
            {
                "name": row["normalized_name"],
                "canonical": int(members[0]["id"]),
                "canonical_logs": int(members[0]["logs"]),
                "duplicates": [int(m["id"]) for m in members[1:]],
                "with_logs": sum(1 for m in members if int(m["logs"]) > 0),
            }
        )
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write the changes (a backup is taken first)")
    args = parser.parse_args()

    if not DB.exists():
        print(f"No database at {DB}")
        return 1
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    groups = _groups(conn)
    if not groups:
        print("No duplicate player rows. Nothing to do.")
        return 0

    ambiguous = [g for g in groups if g["with_logs"] > 1]
    if ambiguous:
        print("Refusing to run: these names have game logs on more than one row, which means")
        print("they are probably different people. Resolve them by hand first.\n")
        for g in ambiguous:
            print(f"  {g['name']}  ({g['with_logs']} rows carry logs)")
        return 1

    total_dupes = sum(len(g["duplicates"]) for g in groups)
    print(f"{len(groups)} names to collapse, {total_dupes} duplicate rows to remove.\n")
    moves: dict[str, int] = {}
    for table, column in REFERENCES:
        moved = 0
        for g in groups:
            if not g["duplicates"]:
                continue
            placeholders = ",".join("?" for _ in g["duplicates"])
            moved += conn.execute(
                f"SELECT COUNT(*) FROM '{table}' WHERE {column} IN ({placeholders})", g["duplicates"]
            ).fetchone()[0]
        if moved:
            moves[f"{table}.{column}"] = moved
    for key, count in sorted(moves.items(), key=lambda kv: -kv[1]):
        print(f"  repoint {key:44s} {count:6d} rows")

    print("\n  sample of what gets kept:")
    for g in groups[:5]:
        print(f"    {g['name'][:26]:26s} keep id={g['canonical']:5d} ({g['canonical_logs']} logs), drop {len(g['duplicates'])}")

    if not args.apply:
        print("\nDry run. Nothing changed. Re-run with --apply to write it.")
        return 0

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = DB.with_name(f"{DB.stem}.backup-{stamp}{DB.suffix}")
    print(f"\nBacking up to {backup.name} ...", flush=True)
    conn.close()
    shutil.copy2(DB, backup)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # Foreign keys stay off for the repoint: rows are moved to a row that already
    # exists, and the duplicates are only deleted once nothing points at them.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        repointed = 0
        for table, column in REFERENCES:
            for g in groups:
                if not g["duplicates"]:
                    continue
                placeholders = ",".join("?" for _ in g["duplicates"])
                cur = conn.execute(
                    f"UPDATE '{table}' SET {column}=? WHERE {column} IN ({placeholders})",
                    (g["canonical"], *g["duplicates"]),
                )
                repointed += cur.rowcount or 0
        deleted = 0
        for g in groups:
            if not g["duplicates"]:
                continue
            placeholders = ",".join("?" for _ in g["duplicates"])
            cur = conn.execute(f"DELETE FROM players WHERE id IN ({placeholders})", g["duplicates"])
            deleted += cur.rowcount or 0
        conn.execute("COMMIT")
    except Exception as exc:
        conn.execute("ROLLBACK")
        print(f"\nFailed and rolled back: {exc}")
        print(f"The database is unchanged. Backup remains at {backup.name}.")
        return 1

    remaining = conn.execute(
        """
        SELECT COUNT(*) FROM (SELECT COUNT(*) c FROM players
        WHERE normalized_name IS NOT NULL AND normalized_name <> ''
        GROUP BY normalized_name HAVING c > 1)
        """
    ).fetchone()[0]
    orphans = 0
    for table, column in REFERENCES:
        orphans += conn.execute(
            f"SELECT COUNT(*) FROM '{table}' t WHERE t.{column} IS NOT NULL "
            f"AND NOT EXISTS (SELECT 1 FROM players p WHERE p.id = t.{column})"
        ).fetchone()[0]
    print(f"  repointed {repointed} references, deleted {deleted} duplicate rows")
    print(f"  duplicate names remaining: {remaining}")
    print(f"  dangling player references: {orphans}")
    conn.close()
    if remaining or orphans:
        print(f"\nVerification failed. Restore with: cp {backup.name} {DB.name}")
        return 1
    print(f"\nDone. Backup kept at {backup.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
