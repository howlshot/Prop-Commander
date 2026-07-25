from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .entity_matching import normalize_name


BOVADA_SOURCE = "bovada_experimental"
BOVADA_PROVIDER = "bovada"
MIN_PROMOTION_CONFIDENCE = 0.78


def _loads(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return default


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _latest_successful_bovada_run(conn: Any, supplemental_run_id: int | None = None) -> dict[str, Any] | None:
    if supplemental_run_id is not None:
        row = conn.execute(
            """
            SELECT * FROM supplemental_source_runs
            WHERE id=? AND source=? AND provider=? AND status='success'
            """,
            (supplemental_run_id, BOVADA_SOURCE, BOVADA_PROVIDER),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT * FROM supplemental_source_runs
            WHERE source=? AND provider=? AND status='success'
            ORDER BY id DESC LIMIT 1
            """,
            (BOVADA_SOURCE, BOVADA_PROVIDER),
        ).fetchone()
    return row_to_dict(row)


def _offer_is_safe(offer: dict[str, Any]) -> bool:
    confidence = float(offer.get("confidence") or 0)
    if confidence >= 0.85:
        return True
    if confidence < MIN_PROMOTION_CONFIDENCE:
        return False
    exact_name = normalize_name(offer.get("player_name")) == normalize_name(offer.get("canonical_player_name"))
    source_team = normalize_name(offer.get("team_name"))
    game_teams = {
        normalize_name(offer.get("game_home_team")),
        normalize_name(offer.get("game_away_team")),
    }
    return bool(exact_name and source_team and source_team in game_teams)


def _offers_for_run(conn: Any, run: dict[str, Any]) -> list[dict[str, Any]]:
    offers = rows_to_dicts(
        conn.execute(
            """
            WITH candidates AS (
              SELECT spo.*,p.name AS canonical_player_name,
                g.home_team AS game_home_team,g.away_team AS game_away_team
              FROM supplemental_prop_offers spo
              JOIN players p ON p.id=spo.player_id
              JOIN games g ON g.id=spo.game_id
              WHERE spo.source=? AND spo.provider=?
                AND (
                  spo.supplemental_run_id=?
                  OR (
                    spo.supplemental_run_id IS NULL
                    AND datetime(spo.fetched_at) >= datetime(?)
                    AND datetime(spo.fetched_at) <= datetime(?)
                  )
                )
                AND spo.parse_status='parsed'
                AND spo.game_id IS NOT NULL
                AND spo.player_id IS NOT NULL
                AND spo.prop_type IS NOT NULL
                AND spo.line_value IS NOT NULL
                AND spo.confidence >= ?
            ), latest AS (
              SELECT MAX(id) AS id
              FROM candidates
              GROUP BY game_id,player_id,prop_type,line_value,bookmaker
            )
            SELECT candidates.*
            FROM candidates
            JOIN latest ON latest.id=candidates.id
            ORDER BY candidates.source_start_time,candidates.game_id,candidates.player_id,candidates.prop_type
            """,
            (
                BOVADA_SOURCE,
                BOVADA_PROVIDER,
                int(run["id"]),
                run.get("started_at"),
                run.get("finished_at") or run.get("started_at"),
                MIN_PROMOTION_CONFIDENCE,
            ),
        ).fetchall()
    )
    return [offer for offer in offers if _offer_is_safe(offer)]


def _expiry_for_offers(offers: list[dict[str, Any]]) -> str | None:
    starts = [_parse_time(offer.get("source_start_time")) for offer in offers]
    valid = [start for start in starts if start is not None]
    if not valid:
        return None
    return (max(valid) + timedelta(hours=8)).isoformat()


def _activation_descriptor(row: dict[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {
            "active": False,
            "source": "the_odds_api",
            "label": "The Odds API",
            "trust_level": "primary",
            "provisional": False,
            "learning_eligible": True,
            "warnings": [],
        }
    return {
        "active": str(row.get("status") or "") == "active",
        "activation_id": row.get("id"),
        "source": row.get("source"),
        "label": "Bovada manual fallback" if row.get("source") == BOVADA_SOURCE else str(row.get("source")),
        "source_sync_run_id": row.get("source_sync_run_id"),
        "supplemental_run_id": row.get("supplemental_run_id"),
        "trust_level": row.get("trust_level") or "experimental",
        "provisional": bool(row.get("provisional")),
        "learning_eligible": bool(row.get("learning_eligible")),
        "activated_by": row.get("activated_by"),
        "activated_at": row.get("activated_at"),
        "deactivated_at": row.get("deactivated_at"),
        "expires_at": row.get("expires_at"),
        "metadata": _loads(row.get("metadata_json"), {}),
        "warnings": _loads(row.get("warnings_json"), []),
    }


def active_board_source_override() -> dict[str, Any] | None:
    with connect() as conn:
        row = row_to_dict(
            conn.execute(
                """
                SELECT bsa.*,ssr.status AS sync_status,ssr.finished_at AS sync_finished_at
                FROM board_source_activations bsa
                JOIN source_sync_runs ssr ON ssr.id=bsa.source_sync_run_id
                WHERE bsa.status='active' AND ssr.status='success'
                  AND (bsa.expires_at IS NULL OR datetime(bsa.expires_at) > datetime('now'))
                ORDER BY bsa.id DESC LIMIT 1
                """
            ).fetchone()
        )
    return row


def board_source_status() -> dict[str, Any]:
    active = active_board_source_override()
    with connect() as conn:
        latest = row_to_dict(
            conn.execute(
                """
                SELECT bsa.*,ssr.status AS sync_status,ssr.finished_at AS sync_finished_at
                FROM board_source_activations bsa
                JOIN source_sync_runs ssr ON ssr.id=bsa.source_sync_run_id
                ORDER BY bsa.id DESC LIMIT 1
                """
            ).fetchone()
        )
        latest_run = _latest_successful_bovada_run(conn)
    descriptor = _activation_descriptor(active)
    descriptor["latest_activation"] = _activation_descriptor(latest) if latest else None
    descriptor["latest_supplemental_run"] = latest_run
    if latest and not active and str(latest.get("status")) == "active":
        descriptor["expired"] = True
        descriptor["warnings"] = ["The latest manual fallback expired after its slate completed."]
    return descriptor


def _reactivate_existing(
    existing: dict[str, Any],
    *,
    run: dict[str, Any],
    offers: list[dict[str, Any]],
    activated_by: str,
) -> dict[str, Any]:
    expires_at = _expiry_for_offers(offers)
    metadata = {
        "manual": True,
        "source_trust": "experimental",
        "provisional": True,
        "learning_eligible": False,
        "supplemental_run_id": int(run["id"]),
        "reactivated_source_sync_run_id": int(existing["source_sync_run_id"]),
    }
    warnings = [
        "Bovada fallback lines are experimental and are excluded from trusted grading and model learning.",
        "Only one sportsbook is represented, so market consensus is limited.",
    ]
    with connect() as conn:
        conn.execute(
            "UPDATE board_source_activations SET status='inactive',deactivated_at=CURRENT_TIMESTAMP WHERE status='active'"
        )
        activation_id = int(
            conn.execute(
                """
                INSERT INTO board_source_activations(
                  source,source_sync_run_id,supplemental_run_id,status,trust_level,
                  provisional,learning_eligible,activated_by,expires_at,metadata_json,warnings_json
                ) VALUES (?, ?, ?, 'active', 'experimental', 1, 0, ?, ?, ?, ?)
                """,
                (
                    BOVADA_SOURCE,
                    int(existing["source_sync_run_id"]),
                    int(run["id"]),
                    activated_by,
                    expires_at,
                    json_dumps(metadata),
                    json_dumps(warnings),
                ),
            ).lastrowid
        )
    return {
        "status": "success",
        "duplicate": True,
        "activation_id": activation_id,
        "source_sync_run_id": int(existing["source_sync_run_id"]),
        "supplemental_run_id": int(run["id"]),
        "promoted_offers": len(offers),
        "warnings": warnings,
        "board_source": board_source_status(),
    }


def activate_bovada_fallback(
    *,
    supplemental_run_id: int | None = None,
    dry_run: bool = True,
    confirm_experimental: bool = False,
    activated_by: str = "local_owner",
    projection_builder: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    with connect() as conn:
        run = _latest_successful_bovada_run(conn, supplemental_run_id)
        if not run:
            raise ValueError("No successful Bovada supplemental run is available.")
        offers = _offers_for_run(conn, run)
        existing = row_to_dict(
            conn.execute(
                """
                SELECT bsa.*,ssr.status AS sync_status
                FROM board_source_activations bsa
                JOIN source_sync_runs ssr ON ssr.id=bsa.source_sync_run_id
                WHERE bsa.supplemental_run_id=? AND ssr.status='success'
                ORDER BY bsa.id DESC LIMIT 1
                """,
                (int(run["id"]),),
            ).fetchone()
        )
    if not offers:
        raise ValueError("The selected Bovada run has no safely matched offers to promote.")

    game_ids = sorted({int(offer["game_id"]) for offer in offers})
    player_ids = {int(offer["player_id"]) for offer in offers}
    markets = sorted({str(offer["prop_type"]) for offer in offers})
    plan = {
        "supplemental_run_id": int(run["id"]),
        "events": len(game_ids),
        "offers": len(offers),
        "players": len(player_ids),
        "markets": markets,
        "game_ids": game_ids,
        "expires_at": _expiry_for_offers(offers),
        "source_trust": "experimental",
        "provisional": True,
        "learning_eligible": False,
        "estimated_paid_credits": 0,
        "source_offers": int(run.get("parsed_offers") or 0),
        "offers_excluded_by_safety": max(0, int(run.get("parsed_offers") or 0) - len(offers)),
    }
    warnings = [
        "Bovada fallback lines are experimental and are excluded from trusted grading and model learning.",
        "Only one sportsbook is represented, so market consensus is limited.",
    ]
    if plan["offers_excluded_by_safety"]:
        warnings.append(
            f"{plan['offers_excluded_by_safety']} supplemental offers were excluded by identity/game safety checks."
        )
    if dry_run:
        return {"status": "dry_run", "dry_run": True, "plan": plan, "warnings": warnings}
    if not confirm_experimental:
        raise ValueError("confirm_experimental=true is required to activate a Bovada fallback board.")
    if existing:
        return _reactivate_existing(existing, run=run, offers=offers, activated_by=activated_by)

    metadata = {
        **plan,
        "manual": True,
        "source_trust": "experimental",
        "provisional": True,
        "learning_eligible": False,
    }
    with connect() as conn:
        sync_run_id = int(
            conn.execute(
                """
                INSERT INTO source_sync_runs(
                  source,sync_type,status,message,market_mode,market_count,event_count,
                  actual_credits,estimated_credits,metadata_json
                ) VALUES (?, 'manual_fallback', 'running', ?, 'bovada_fallback', ?, ?, 0, 0, ?)
                """,
                (
                    BOVADA_SOURCE,
                    "Promoting a manually approved Bovada supplemental run.",
                    len(markets),
                    len(game_ids),
                    json_dumps(metadata),
                ),
            ).lastrowid
        )
        snapshot_ids: list[int] = []
        for offer in offers:
            snapshot_id = int(
                conn.execute(
                    """
                    INSERT INTO player_prop_snapshots(
                      source,bookmaker,game_id,player_id,prop_type,line_value,over_price,
                      under_price,market_key,source_updated_at,raw_response_id,sync_run_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        BOVADA_SOURCE,
                        offer.get("bookmaker") or "Bovada",
                        int(offer["game_id"]),
                        int(offer["player_id"]),
                        offer["prop_type"],
                        float(offer["line_value"]),
                        offer.get("over_price"),
                        offer.get("under_price"),
                        offer["prop_type"],
                        offer.get("source_updated_at"),
                        offer.get("raw_ref_id"),
                        sync_run_id,
                    ),
                ).lastrowid
            )
            snapshot_ids.append(snapshot_id)
            conn.execute(
                """
                UPDATE supplemental_prop_offers
                SET supplemental_run_id=?,promoted_to_prop_snapshot_id=?,updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (int(run["id"]), snapshot_id, int(offer["id"])),
            )

    if projection_builder is None:
        from .odds_api import _insert_projection

        projection_builder = _insert_projection
    try:
        for snapshot_id in snapshot_ids:
            projection_builder(snapshot_id)
        from .market_baseline import compute_market_consensus_for_sync

        compute_market_consensus_for_sync(sync_run_id)
    except Exception as exc:
        with connect() as conn:
            conn.execute(
                """
                UPDATE source_sync_runs
                SET status='failed',finished_at=CURRENT_TIMESTAMP,message=?
                WHERE id=?
                """,
                (f"Bovada fallback projection failed: {exc}", sync_run_id),
            )
        raise RuntimeError(f"Bovada fallback projection failed: {exc}") from exc

    with connect() as conn:
        conn.execute(
            """
            UPDATE source_sync_runs
            SET status='success',finished_at=CURRENT_TIMESTAMP,message=?
            WHERE id=?
            """,
            (f"Activated {len(snapshot_ids)} provisional Bovada offers.", sync_run_id),
        )
        conn.execute(
            "UPDATE board_source_activations SET status='inactive',deactivated_at=CURRENT_TIMESTAMP WHERE status='active'"
        )
        activation_id = int(
            conn.execute(
                """
                INSERT INTO board_source_activations(
                  source,source_sync_run_id,supplemental_run_id,status,trust_level,
                  provisional,learning_eligible,activated_by,expires_at,metadata_json,warnings_json
                ) VALUES (?, ?, ?, 'active', 'experimental', 1, 0, ?, ?, ?, ?)
                """,
                (
                    BOVADA_SOURCE,
                    sync_run_id,
                    int(run["id"]),
                    activated_by,
                    plan["expires_at"],
                    json_dumps(metadata),
                    json_dumps(warnings),
                ),
            ).lastrowid
        )
    return {
        "status": "success",
        "dry_run": False,
        "duplicate": False,
        "activation_id": activation_id,
        "source_sync_run_id": sync_run_id,
        "supplemental_run_id": int(run["id"]),
        "promoted_offers": len(snapshot_ids),
        "games": len(game_ids),
        "players": len(player_ids),
        "markets": markets,
        "warnings": warnings,
        "board_source": board_source_status(),
    }


def deactivate_bovada_fallback(*, deactivated_by: str = "local_owner") -> dict[str, Any]:
    with connect() as conn:
        active = rows_to_dicts(
            conn.execute("SELECT * FROM board_source_activations WHERE status='active' ORDER BY id").fetchall()
        )
        conn.execute(
            """
            UPDATE board_source_activations
            SET status='inactive',deactivated_at=CURRENT_TIMESTAMP,
                metadata_json=json_set(COALESCE(metadata_json,'{}'),'$.deactivated_by',?)
            WHERE status='active'
            """,
            (deactivated_by,),
        )
    return {
        "status": "success",
        "deactivated_count": len(active),
        "board_source": board_source_status(),
    }
