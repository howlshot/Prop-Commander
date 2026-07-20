from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .ai_bridge import bridge_status
from .hermes_agent import hermes_result_summary, latest_hermes_review_summary, run_hermes_context_review
from .injuries import UNAVAILABLE_STATUSES, UNRESOLVED_STATUSES, latest_availability, refresh_injuries
from .notifications import create_notification
from .prop_context import teammate_context_for_prop
from .queries import dashboard_grouped, prop_evidence
from .evaluation_integrity import refresh_evaluation_context_provenance


CONTEXT_PROMPT_VERSION = "pre_game_context_v0"


def _latest_context_run() -> dict[str, Any] | None:
    with connect() as conn:
        run = row_to_dict(
            conn.execute(
                """
                SELECT *
                FROM context_refresh_runs
                ORDER BY datetime(started_at) DESC, id DESC
                LIMIT 1
                """
            ).fetchone()
        )
        if not run:
            return None
        run["game_ids"] = _loads(run.pop("game_ids_json", None), [])
        run["warnings"] = _loads(run.pop("warnings_json", None), [])
        run["metadata"] = _loads(run.pop("metadata_json", None), {})
        run["player_updates"] = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM context_player_updates
                WHERE context_run_id = ?
                ORDER BY unavailable DESC, player_name ASC
                LIMIT 25
                """,
                (run["id"],),
            ).fetchall()
        )
        run["prop_impacts"] = rows_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM context_prop_impacts
                WHERE context_run_id = ?
                ORDER BY CASE severity WHEN 'danger' THEN 1 WHEN 'warning' THEN 2 ELSE 3 END, id ASC
                LIMIT 25
                """,
                (run["id"],),
            ).fetchall()
        )
    for row in run.get("player_updates") or []:
        row["role_context"] = _loads(row.pop("role_context_json", None), {})
        row["warnings"] = _loads(row.pop("warnings_json", None), [])
        row["policy_default"] = bool(row.get("policy_default"))
        row["unavailable"] = bool(row.get("unavailable"))
    for row in run.get("prop_impacts") or []:
        row["metadata"] = _loads(row.pop("metadata_json", None), {})
    return run


def context_status() -> dict[str, Any]:
    latest = _latest_context_run()
    return {
        "latestRun": latest,
        "hermes": latest_hermes_review_summary(),
        "freshnessPolicy": {
            "recommended": "Run before selecting ready edges and again 30-60 minutes before tip.",
            "staleAfterMinutes": 90,
        },
    }


def _loads(value: str | None, default: Any | None = None) -> Any:
    if value is None:
        return [] if default is None else default
    try:
        import json

        return json.loads(value)
    except Exception:
        return [] if default is None else default


def _board_markets(game_ids: list[int] | None = None) -> list[dict[str, Any]]:
    board = dashboard_grouped(include_secondary=False)
    markets = list(board.get("markets") or [])
    if game_ids:
        allowed = {int(game_id) for game_id in game_ids}
        markets = [market for market in markets if int(market.get("game_id") or 0) in allowed]
    return markets


def _current_players(markets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[int, int], dict[str, Any]] = {}
    for market in markets:
        player_id = int(market.get("player_id") or 0)
        game_id = int(market.get("game_id") or 0)
        if not player_id or not game_id:
            continue
        row = by_key.setdefault(
            (game_id, player_id),
            {
                "game_id": game_id,
                "player_id": player_id,
                "player_name": market.get("player_name"),
                "team_name": market.get("team"),
                "game": market.get("game") or {},
                "markets": [],
            },
        )
        row["markets"].append(
            {
                "group_id": market.get("group_id"),
                "prop_type": market.get("prop_type"),
                "market_label": market.get("market_label"),
                "best_offer": market.get("best_offer"),
                "readiness": market.get("readiness"),
                "conviction": market.get("conviction"),
            }
        )
    return list(by_key.values())


def _status_row(player: dict[str, Any]) -> dict[str, Any]:
    availability = latest_availability(int(player["player_id"]), int(player["game_id"]))
    warnings = list(availability.get("warnings") or [])
    if availability.get("freshness_status") == "policy_default":
        warnings.append("Availability is assumed available by policy, not verified from an injury report.")
    return {
        "game_id": player["game_id"],
        "player_id": player["player_id"],
        "player_name": player["player_name"],
        "team_name": player.get("team_name"),
        "status": availability.get("player_status"),
        "freshness_status": availability.get("freshness_status"),
        "source": availability.get("source"),
        "policy_default": bool(availability.get("policy_default")),
        "unavailable": availability.get("player_status") in UNAVAILABLE_STATUSES,
        "availability": availability,
        "warnings": warnings,
    }


def _role_impacts_for_player(player: dict[str, Any], status_rows: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    impacts: list[dict[str, Any]] = []
    for market in player.get("markets") or []:
        detail = {
            "player_id": player.get("player_id"),
            "game_id": player.get("game_id"),
            "prop_type": market.get("prop_type"),
        }
        teammate = teammate_context_for_prop(detail)
        out_teammates = teammate.get("out_teammates") or []
        unresolved = teammate.get("questionable_teammates") or []
        if out_teammates:
            names = ", ".join(str(row.get("player_name")) for row in out_teammates[:2])
            impacts.append(
                {
                    "impact_type": "teammate_unavailable",
                    "severity": "warning",
                    "message": f"Impact teammate unavailable: {names}. Role context may change; no exact usage shift is assumed.",
                    "market": market,
                    "teammate_context": teammate,
                }
            )
        if unresolved:
            names = ", ".join(str(row.get("player_name")) for row in unresolved[:2])
            impacts.append(
                {
                    "impact_type": "teammate_unresolved",
                    "severity": "warning",
                    "message": f"Impact teammate unresolved: {names}. Treat role context as uncertain.",
                    "market": market,
                    "teammate_context": teammate,
                }
            )
        own = status_rows.get(int(player["player_id"])) or {}
        if own.get("status") in UNAVAILABLE_STATUSES:
            impacts.append(
                {
                    "impact_type": "player_unavailable",
                    "severity": "danger",
                    "message": f"{player.get('player_name')} is {own.get('status')}; current props should be non-actionable.",
                    "market": market,
                    "teammate_context": teammate,
                }
            )
        elif own.get("status") in UNRESOLVED_STATUSES:
            impacts.append(
                {
                    "impact_type": "player_unresolved",
                    "severity": "warning",
                    "message": f"{player.get('player_name')} is {own.get('status')}; current props need manual review.",
                    "market": market,
                    "teammate_context": teammate,
                }
            )
    return impacts


def _ai_packet(players: list[dict[str, Any]], status_rows: list[dict[str, Any]], impacts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "task": "pre_game_context_review",
        "prompt_version": CONTEXT_PROMPT_VERSION,
        "sport": "WNBA",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "players_with_props": [
            {
                "game_id": row["game_id"],
                "player_id": row["player_id"],
                "player_name": row["player_name"],
                "team_name": row.get("team_name"),
                "market_count": len(row.get("markets") or []),
                "markets": [
                    {
                        "prop_type": market.get("prop_type"),
                        "label": (market.get("best_offer") or {}).get("recommendation"),
                        "side": (market.get("best_offer") or {}).get("recommended_side"),
                        "conviction": market.get("conviction"),
                    }
                    for market in (row.get("markets") or [])[:8]
                ],
            }
            for row in players[:50]
        ],
        "known_statuses": [
            {
                "player_id": row["player_id"],
                "player_name": row["player_name"],
                "status": row.get("status"),
                "freshness_status": row.get("freshness_status"),
                "source": row.get("source"),
                "policy_default": row.get("policy_default"),
                "warnings": row.get("warnings") or [],
            }
            for row in status_rows[:80]
        ],
        "role_shift_notes": [
            {
                "player_id": impact.get("player_id"),
                "player_name": impact.get("player_name"),
                "prop_type": impact.get("prop_type"),
                "impact_type": impact.get("impact_type"),
                "message": impact.get("message"),
            }
            for impact in impacts[:80]
        ],
        "questions_for_ai": [
            "Are there late injury or availability updates missing from the packet?",
            "Are any high-minute or high-usage teammates unavailable?",
            "Which ready edges should be downgraded to review because of context freshness?",
            "What specific context would change the recommendation?",
        ],
        "rules": [
            "Use only provided facts unless citing an external source in raw text.",
            "Do not invent injuries, starters, defender assignments, or usage shifts.",
            "AI findings are advisory notes and do not overwrite manual or official statuses.",
            "If the bridge cannot check live sources, say so explicitly.",
        ],
    }


def _normalize_text(value: Any) -> str:
    return " ".join(str(value or "").lower().replace(".", "").split())


def _matches_player(player: dict[str, Any], *, player_name: Any = None, team_name: Any = None) -> bool:
    expected_player = _normalize_text(player.get("player_name"))
    incoming_player = _normalize_text(player_name)
    if not expected_player or not incoming_player or expected_player != incoming_player:
        return False
    incoming_team = _normalize_text(team_name)
    expected_team = _normalize_text(player.get("team_name"))
    if incoming_team and expected_team and incoming_team != expected_team:
        return False
    return True


def _source_backed(row: dict[str, Any]) -> bool:
    return bool(str(row.get("source_url") or "").startswith("http") and str(row.get("snippet") or "").strip())


def _has_source_url(row: dict[str, Any]) -> bool:
    return str(row.get("source_url") or "").startswith("http")


def _is_blocked_official_wnba_noise(value: Any) -> bool:
    text = str(value or "").lower()
    if not text:
        return False
    mentions_wnba_official = "wnba" in text and ("official" in text or "injury report" in text or "wnba.com" in text)
    mentions_block = any(token in text for token in ["access denied", "blocked", "forbidden", "captcha", "403"])
    return mentions_wnba_official and mentions_block


def _drop_blocked_official_wnba_noise(values: list[Any]) -> list[Any]:
    return [value for value in values if not _is_blocked_official_wnba_noise(value)]


def _sanitize_hermes_result(players: list[dict[str, Any]], hermes_result: dict[str, Any]) -> dict[str, Any]:
    output = hermes_result.get("output")
    if not isinstance(output, dict):
        return hermes_result
    warnings = _drop_blocked_official_wnba_noise(list(hermes_result.get("warnings") or []))
    sanitized = dict(output)

    status_updates = []
    dropped_status = 0
    for update in output.get("status_updates") or []:
        if (
            isinstance(update, dict)
            and _source_backed(update)
            and any(_matches_player(player, player_name=update.get("player_name"), team_name=update.get("team_name")) for player in players)
        ):
            status_updates.append(update)
        else:
            dropped_status += 1

    role_notes = []
    dropped_roles = 0
    for note in output.get("role_shift_notes") or []:
        if (
            isinstance(note, dict)
            and _has_source_url(note)
            and any(_matches_player(player, player_name=note.get("affected_player_name"), team_name=note.get("team_name")) for player in players)
        ):
            role_notes.append(note)
        else:
            dropped_roles += 1

    edge_warnings = []
    dropped_warnings = 0
    for warning in output.get("ready_edge_warnings") or []:
        if (
            isinstance(warning, dict)
            and _has_source_url(warning)
            and any(_matches_player(player, player_name=warning.get("player_name")) for player in players)
        ):
            edge_warnings.append(warning)
        else:
            dropped_warnings += 1

    if dropped_status:
        warnings.append(f"Ignored {dropped_status} Hermes status update(s) that did not match current-board prop players or lacked source snippets.")
    if dropped_roles:
        warnings.append(f"Ignored {dropped_roles} Hermes role note(s) without a source URL or current-board affected player match.")
    if dropped_warnings:
        warnings.append(f"Ignored {dropped_warnings} Hermes ready-edge warning(s) without a source URL or current-board player match.")

    sanitized["status_updates"] = status_updates
    sanitized["role_shift_notes"] = role_notes
    sanitized["ready_edge_warnings"] = edge_warnings
    sanitized["warnings"] = list(dict.fromkeys([*_drop_blocked_official_wnba_noise(list(sanitized.get("warnings") or [])), *warnings]))
    return {**hermes_result, "warnings": warnings, "output": sanitized}


def _hermes_impacts(players: list[dict[str, Any]], hermes_result: dict[str, Any]) -> list[dict[str, Any]]:
    output = hermes_result.get("output") or {}
    if not isinstance(output, dict):
        return []
    impacts: list[dict[str, Any]] = []

    for update in output.get("status_updates") or []:
        if not isinstance(update, dict) or not _source_backed(update):
            continue
        status = _normalize_text(update.get("status")) or "unknown"
        for player in players:
            if not _matches_player(player, player_name=update.get("player_name"), team_name=update.get("team_name")):
                continue
            for market in player.get("markets") or []:
                severity = "danger" if status in UNAVAILABLE_STATUSES else "warning" if status in UNRESOLVED_STATUSES else "info"
                impacts.append(
                    {
                        "impact_type": "hermes_status_update",
                        "severity": severity,
                        "message": f"Hermes found source-backed {status} note for {player.get('player_name')}: {update.get('note') or update.get('snippet')}",
                        "market": market,
                        "source_url": update.get("source_url"),
                        "snippet": update.get("snippet"),
                        "confidence": update.get("confidence"),
                    }
                )

    for note in output.get("role_shift_notes") or []:
        if not isinstance(note, dict):
            continue
        for player in players:
            if not _matches_player(player, player_name=note.get("affected_player_name"), team_name=note.get("team_name")):
                continue
            props_to_review = set(str(value) for value in (note.get("props_to_review") or []))
            for market in player.get("markets") or []:
                if props_to_review and str(market.get("prop_type")) not in props_to_review:
                    continue
                impacts.append(
                    {
                        "impact_type": "hermes_role_shift",
                        "severity": "warning",
                        "message": f"Hermes role-context note: {note.get('reason') or 'Review current role context.'}",
                        "market": market,
                        "source_url": note.get("source_url"),
                        "confidence": note.get("confidence"),
                    }
                )

    for warning in output.get("ready_edge_warnings") or []:
        if not isinstance(warning, dict):
            continue
        for player in players:
            if not _matches_player(player, player_name=warning.get("player_name")):
                continue
            for market in player.get("markets") or []:
                if warning.get("prop_type") and str(market.get("prop_type")) != str(warning.get("prop_type")):
                    continue
                impacts.append(
                    {
                        "impact_type": "hermes_ready_edge_warning",
                        "severity": "warning",
                        "message": f"Hermes ready-edge warning: {warning.get('warning') or 'Review before watching.'}",
                        "market": market,
                        "source_url": warning.get("source_url"),
                    }
                )
    return impacts


async def _run_ai_review(packet: dict[str, Any]) -> dict[str, Any]:
    status = await bridge_status()
    if not status.get("available"):
        return {
            "available": False,
            "status": "unavailable",
            "warnings": ["Local Codex bridge unavailable; deterministic context refresh completed without AI review."],
            "output": None,
        }
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(f"{settings.codex_bridge_url}/pre-game-context", json=packet)
            response.raise_for_status()
            payload = response.json()
        return {"available": True, "status": "success", "warnings": [], "output": payload}
    except Exception as exc:
        return {
            "available": True,
            "status": "failed",
            "warnings": [f"AI context review failed: {exc}"],
            "output": None,
        }


def _insert_run(
    *,
    status: str,
    game_ids: list[int],
    include_ai: bool,
    dry_run: bool,
    games_checked: int,
    players_checked: int,
    affected_props: int,
    ai_status: str | None,
    warnings: list[str],
    metadata: dict[str, Any],
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO context_refresh_runs(
              status, finished_at, game_ids_json, include_ai, dry_run, games_checked,
              players_checked, affected_props, ai_status, warnings_json, metadata_json
            )
            VALUES (?, CURRENT_TIMESTAMP, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                status,
                json_dumps(game_ids),
                1 if include_ai else 0,
                1 if dry_run else 0,
                games_checked,
                players_checked,
                affected_props,
                ai_status,
                json_dumps(warnings),
                json_dumps(metadata),
            ),
        )
        return int(cur.lastrowid)


def _store_rows(run_id: int, status_rows: list[dict[str, Any]], impacts: list[dict[str, Any]]) -> None:
    with connect() as conn:
        for row in status_rows:
            conn.execute(
                """
                INSERT INTO context_player_updates(
                  context_run_id, game_id, player_id, player_name, team_name,
                  status, freshness_status, source, policy_default, unavailable,
                  role_context_json, warnings_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    row.get("game_id"),
                    row.get("player_id"),
                    row.get("player_name"),
                    row.get("team_name"),
                    row.get("status"),
                    row.get("freshness_status"),
                    row.get("source"),
                    1 if row.get("policy_default") else 0,
                    1 if row.get("unavailable") else 0,
                    json_dumps(row.get("role_context") or {}),
                    json_dumps(row.get("warnings") or []),
                ),
            )
        for impact in impacts:
            market = impact.get("market") or {}
            best = market.get("best_offer") or {}
            conn.execute(
                """
                INSERT INTO context_prop_impacts(
                  context_run_id, prop_snapshot_id, game_id, player_id, player_name,
                  prop_type, impact_type, severity, message, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    best.get("prop_snapshot_id"),
                    impact.get("game_id"),
                    impact.get("player_id"),
                    impact.get("player_name"),
                    market.get("prop_type"),
                    impact.get("impact_type"),
                    impact.get("severity") or "info",
                    impact.get("message") or "",
                    json_dumps(
                        {
                            "group_id": market.get("group_id"),
                            "market_label": market.get("market_label"),
                            "recommendation": best.get("recommendation"),
                            "recommended_side": best.get("recommended_side"),
                            "readiness": market.get("readiness"),
                            "conviction": market.get("conviction"),
                            "source_url": impact.get("source_url"),
                            "snippet": impact.get("snippet"),
                            "confidence": impact.get("confidence"),
                        }
                    ),
                ),
            )


def build_context_packet(game_ids: list[int] | None = None) -> dict[str, Any]:
    selected_game_ids = [int(game_id) for game_id in (game_ids or [])]
    markets = _board_markets(selected_game_ids or None)
    if not selected_game_ids:
        selected_game_ids = sorted({int(market["game_id"]) for market in markets if market.get("game_id")})
    players = _current_players(markets)
    status_rows = [_status_row(player) for player in players]
    status_by_player = {int(row["player_id"]): row for row in status_rows}
    impacts: list[dict[str, Any]] = []
    for player in players:
        for impact in _role_impacts_for_player(player, status_by_player):
            impact["game_id"] = player["game_id"]
            impact["player_id"] = player["player_id"]
            impact["player_name"] = player["player_name"]
            impacts.append(impact)
    return {
        "game_ids": selected_game_ids,
        "markets": markets,
        "players": players,
        "status_rows": status_rows,
        "impacts": impacts,
        "packet": _ai_packet(players, status_rows, impacts),
    }


async def pre_game_context_refresh(
    *,
    game_ids: list[int] | None = None,
    include_ai: bool = True,
    include_hermes: bool = False,
    dry_run: bool = False,
    refresh_injury_report: bool = False,
) -> dict[str, Any]:
    warnings: list[str] = []
    injury_result: dict[str, Any] | None = None
    if refresh_injury_report and not dry_run:
        injury_result = await refresh_injuries()
        warnings.extend(injury_result.get("warnings") or [])

    built = build_context_packet(game_ids)
    selected_game_ids = built["game_ids"]
    markets = built["markets"]
    players = built["players"]
    status_rows = built["status_rows"]
    impacts = built["impacts"]

    unavailable = [row for row in status_rows if row.get("status") in UNAVAILABLE_STATUSES]
    policy_default = [row for row in status_rows if row.get("policy_default")]
    stale = [row for row in status_rows if row.get("freshness_status") in {"stale", "missing"}]
    ai_packet = built["packet"]
    ai_result = await _run_ai_review(ai_packet) if include_ai else {"status": "skipped", "warnings": [], "output": None}
    warnings.extend(ai_result.get("warnings") or [])
    hermes_result = (
        await run_hermes_context_review(ai_packet)
        if include_hermes
        else {"status": "skipped", "warnings": [], "output": None, "available": None}
    )
    hermes_result = _sanitize_hermes_result(players, hermes_result)
    warnings.extend(hermes_result.get("warnings") or [])
    hermes_impacts = _hermes_impacts(players, hermes_result)
    for impact in hermes_impacts:
        market = impact.get("market") or {}
        for player in players:
            if any((player_market.get("group_id") == market.get("group_id")) for player_market in (player.get("markets") or [])):
                impact["game_id"] = player["game_id"]
                impact["player_id"] = player["player_id"]
                impact["player_name"] = player["player_name"]
                break
        impacts.append(impact)
    affected_props = len(impacts)

    metadata = {
        "injury_refresh": injury_result,
        "status_counts": {
            "players": len(status_rows),
            "unavailable": len(unavailable),
            "policy_default": len(policy_default),
            "stale_or_missing": len(stale),
        },
        "ai_packet_hash": hashlib.sha256(json_dumps(ai_packet).encode("utf-8")).hexdigest(),
        "ai_output": ai_result.get("output"),
        "hermes": {
            "status": hermes_result.get("status"),
            "available": hermes_result.get("available"),
            "prompt_version": hermes_result.get("prompt_version"),
            "output": hermes_result.get("output"),
            "warnings": hermes_result.get("warnings") or [],
        },
        "hermes_summary": hermes_result_summary(hermes_result),
    }
    run_id: int | None = None
    evaluation_provenance = {"updated": 0, "games": 0}
    if not dry_run:
        run_id = _insert_run(
            status="warning" if warnings else "success",
            game_ids=selected_game_ids,
            include_ai=include_ai,
            dry_run=dry_run,
            games_checked=len({int(market.get("game_id") or 0) for market in markets}),
            players_checked=len(players),
            affected_props=affected_props,
            ai_status=ai_result.get("status"),
            warnings=warnings,
            metadata=metadata,
        )
        _store_rows(run_id, status_rows, impacts)
        evaluation_provenance = refresh_evaluation_context_provenance(selected_game_ids)
        if unavailable:
            create_notification(
                level="warning",
                category="readiness",
                title="Unavailable players on current board",
                message=f"{len(unavailable)} current-board player(s) are out or inactive after context refresh.",
                source="pre_game_context",
                dedupe_key="pre_game_context:unavailable",
                dedupe_minutes=60,
            )
        if impacts:
            create_notification(
                level="info",
                category="readiness",
                title="Pre-game role context found",
                message=f"{len(impacts)} prop context note(s) were added for current board review.",
                source="pre_game_context",
                dedupe_key="pre_game_context:impacts",
                dedupe_minutes=60,
            )

    return {
        "run_id": run_id,
        "dry_run": dry_run,
        "status": "warning" if warnings else "success",
        "games_checked": len({int(market.get("game_id") or 0) for market in markets}),
        "players_checked": len(players),
        "markets_checked": len(markets),
        "affected_props": affected_props,
        "status_counts": metadata["status_counts"],
        "players_with_updated_status": status_rows,
        "unavailable_players": unavailable,
        "affected_teammates": [
            impact for impact in impacts if impact.get("impact_type") in {"teammate_unavailable", "teammate_unresolved"}
        ],
        "prop_impacts": impacts[:100],
        "ai": {
            "status": ai_result.get("status"),
            "available": ai_result.get("available"),
            "output": ai_result.get("output"),
            "packet_hash": metadata["ai_packet_hash"],
        },
        "hermes": {
            "status": hermes_result.get("status"),
            "available": hermes_result.get("available"),
            "output": hermes_result.get("output"),
            "packet_hash": metadata["ai_packet_hash"],
            "summary": metadata["hermes_summary"],
        },
        "warnings": warnings,
        "evaluation_provenance": evaluation_provenance,
        "next_action": _next_action(unavailable, impacts, policy_default, ai_result),
    }


def _next_action(
    unavailable: list[dict[str, Any]],
    impacts: list[dict[str, Any]],
    policy_default: list[dict[str, Any]],
    ai_result: dict[str, Any],
) -> str:
    if unavailable:
        return "Review unavailable player props before watching ready edges."
    if impacts:
        return "Review role-shift context on affected props, then select evaluation candidates."
    if ai_result.get("status") in {"failed", "unavailable"}:
        return "Start the local AI bridge if you want analyst notes; deterministic context is complete."
    if policy_default:
        return "Policy-default availability is active; review assumed-available chips before watching edges."
    return "Context refresh is clean; proceed to Ready Edges or conviction evaluation."


async def pre_game_ai_review(game_ids: list[int] | None = None, dry_run: bool = True) -> dict[str, Any]:
    return await pre_game_context_refresh(game_ids=game_ids, include_ai=True, dry_run=dry_run, refresh_injury_report=False)


async def pre_game_hermes_review(game_ids: list[int] | None = None, dry_run: bool = True) -> dict[str, Any]:
    return await pre_game_context_refresh(
        game_ids=game_ids,
        include_ai=False,
        include_hermes=True,
        dry_run=dry_run,
        refresh_injury_report=False,
    )


def context_for_prop(prop_snapshot_id: int) -> dict[str, Any]:
    evidence = prop_evidence(prop_snapshot_id)
    if not evidence:
        return {"latest_run": _latest_context_run(), "prop_impacts": []}
    game_id = int((evidence.get("game") or {}).get("id") or 0)
    player_id = int((evidence.get("player") or {}).get("id") or 0)
    latest = _latest_context_run()
    impacts: list[dict[str, Any]] = []
    if latest:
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
    return {"latest_run": latest, "prop_impacts": impacts}
