from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import ROOT, get_settings
from ..db import connect, json_dumps, row_to_dict


HERMES_PROMPT_VERSION = "hermes_pre_game_context_v1"


def _hermes_path() -> str | None:
    configured = get_settings().hermes_bin
    if Path(configured).exists():
        return configured
    return shutil.which(configured)


async def _run_command(args: list[str], timeout: int = 8) -> tuple[int, str, str]:
    process = await asyncio.create_subprocess_exec(
        *args,
        cwd=str(ROOT),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    return process.returncode or 0, stdout.decode("utf-8", errors="replace"), stderr.decode("utf-8", errors="replace")


def _parse_status_text(text: str) -> dict[str, str | None]:
    lower_lines = [line.strip() for line in text.splitlines() if line.strip()]
    result: dict[str, str | None] = {"provider": None, "model": None}
    for line in lower_lines:
        normalized = line.lstrip(" │◆├─└┌┐┘┬┴┼─").strip()
        lower = normalized.lower()
        if lower.startswith("provider:"):
            result["provider"] = normalized.split(":", 1)[1].strip() or None
        if lower.startswith("model:"):
            result["model"] = normalized.split(":", 1)[1].strip() or None
        if "active provider/model" in normalized and ":" in line:
            value = line.split(":", 1)[1].strip()
            if "/" in value:
                provider, model = value.split("/", 1)
                result["provider"] = provider.strip() or result["provider"]
                result["model"] = model.strip() or result["model"]
    return result


async def hermes_status() -> dict[str, Any]:
    settings = get_settings()
    path = _hermes_path()
    base = {
        "enabled": settings.hermes_enabled,
        "available": False,
        "configured_bin": settings.hermes_bin,
        "resolved_bin": path,
        "toolsets": settings.hermes_toolsets,
        "timeout_seconds": settings.hermes_timeout_seconds,
        "require_json": settings.hermes_require_json,
        "provider": None,
        "model": None,
        "version": None,
        "detail": None,
        "latest_review": latest_hermes_review_summary(),
    }
    if not settings.hermes_enabled:
        return {**base, "status": "disabled", "detail": "Set HERMES_ENABLED=true to enable local Hermes reviews."}
    if not path:
        return {**base, "status": "unavailable", "detail": "Hermes binary was not found."}
    try:
        code, stdout, stderr = await _run_command([path, "--version"], timeout=5)
        version = stdout.strip() or stderr.strip() or None
        status_code, status_stdout, status_stderr = await _run_command([path, "status"], timeout=8)
        parsed = _parse_status_text(status_stdout)
        return {
            **base,
            "available": code == 0 and status_code == 0,
            "status": "available" if code == 0 and status_code == 0 else "unavailable",
            "version": version,
            "provider": parsed.get("provider"),
            "model": parsed.get("model"),
            "detail": status_stdout.strip() or status_stderr.strip() or "Hermes status checked.",
        }
    except Exception as exc:
        return {**base, "status": "unavailable", "detail": f"Hermes status check failed: {exc}"}


def _review_prompt(packet: dict[str, Any]) -> str:
    settings = get_settings()
    packet = _compact_context_packet(packet)
    packet_json = json_dumps(packet)
    if len(packet_json) > settings.hermes_max_prompt_chars:
        packet_json = packet_json[: settings.hermes_max_prompt_chars] + "...TRUNCATED"
    schema = {
        "status": "success",
        "confidence": "low|medium|high",
        "sources_checked": [{"label": "source name", "url": "https://...", "checked_at": "ISO timestamp"}],
        "status_updates": [
            {
                "player_name": "Player",
                "team_name": "Team",
                "status": "out|questionable|doubtful|available|unknown",
                "confidence": "low|medium|high",
                "source_url": "https://...",
                "snippet": "short source-backed text",
                "note": "why this matters",
            }
        ],
        "role_shift_notes": [
            {
                "affected_player_name": "Player",
                "team_name": "Team",
                "reason": "High-usage teammate listed out.",
                "confidence": "low|medium|high",
                "source_url": "https://...",
                "props_to_review": ["player_points"],
            }
        ],
        "ready_edge_warnings": [
            {
                "player_name": "Player",
                "prop_type": "player_points",
                "warning": "Late context makes this edge need review.",
                "source_url": "https://...",
            }
        ],
        "warnings": [],
    }
    return (
        "You are Hermes reviewing Prop Commander WNBA pre-game context.\n"
        "Return JSON only. No Markdown, no code fences, no prose outside JSON.\n"
        "Work fast. Check only the highest-signal public sources needed for this packet, then return.\n"
        "If you cannot verify a late update quickly, return empty arrays plus a warning instead of continuing to browse.\n"
        "Limit sources_checked, status_updates, role_shift_notes, and ready_edge_warnings to at most 8 items each.\n"
        "Use public source-backed evidence only. Do not invent injuries, starters, defender assignments, usage shifts, or odds.\n"
        "Do not check, require, or prioritize the WNBA official injury report or WNBA official game pages; they often block local automation.\n"
        "Prefer accessible public sources such as ESPN team/player injury pages, RotoWire WNBA injuries, team news, and reputable news or beat sources.\n"
        "If you cannot verify a fact from a source, put it in warnings or omit it.\n"
        "No source-backed snippet means no hard status update.\n"
        "Do not set caution or warnings solely because the WNBA official site is blocked; use other public sources or return no verified update found.\n"
        "Your output is advisory and will not overwrite manual or official statuses.\n"
        f"Required schema example: {json_dumps(schema)}\n"
        f"Context packet: {packet_json}\n"
    )


def _compact_context_packet(packet: dict[str, Any]) -> dict[str, Any]:
    players = list(packet.get("players_with_props") or [])
    known_statuses = list(packet.get("known_statuses") or [])
    role_notes = list(packet.get("role_shift_notes") or [])

    priority_players: list[dict[str, Any]] = []
    for player in players:
        markets = list(player.get("markets") or [])
        actionable = [
            market
            for market in markets
            if str(market.get("label") or "").upper() in {"PLAY", "LEAN"}
            or str(((market.get("conviction") or {}).get("label") if isinstance(market.get("conviction"), dict) else "")).lower()
            in {"strong_play", "play", "lean"}
        ]
        if actionable:
            priority_players.append({**player, "markets": actionable[:4]})
    selected = priority_players[:16] or players[:16]
    selected_ids = {row.get("player_id") for row in selected}

    return {
        "task": packet.get("task"),
        "prompt_version": packet.get("prompt_version"),
        "sport": packet.get("sport"),
        "generated_at": packet.get("generated_at"),
        "players_with_props": selected,
        "known_statuses": [row for row in known_statuses if row.get("player_id") in selected_ids][:24],
        "role_shift_notes": role_notes[:24],
        "questions_for_ai": packet.get("questions_for_ai"),
        "rules": [
            *(packet.get("rules") or []),
            "Prioritize current injury/availability and obvious teammate absence context for PLAY/LEAN candidates.",
            "Do not check, require, or prioritize the WNBA official injury report or WNBA official game pages; they often block local automation.",
            "Prefer ESPN, RotoWire, team news, and reputable news/beat sources for injury and role context.",
            "Do not treat a blocked WNBA official source as an actionable risk by itself.",
            "Return no verified update found in warnings if public sources do not provide a clear update.",
        ],
    }


def _parse_json_stdout(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    if not text:
        raise ValueError("Hermes returned empty stdout.")
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Hermes response JSON must be an object.")
    return parsed


def hermes_result_summary(result: dict[str, Any] | None) -> dict[str, Any]:
    result = result or {}
    output = result.get("output") or {}
    if not isinstance(output, dict):
        output = {}
    status_updates = list(output.get("status_updates") or [])
    role_notes = list(output.get("role_shift_notes") or [])
    edge_warnings = list(output.get("ready_edge_warnings") or [])
    sources = list(output.get("sources_checked") or [])
    warnings = list(dict.fromkeys([*(result.get("warnings") or []), *(output.get("warnings") or [])]))
    status = str(result.get("status") or "skipped")
    return {
        "status": status,
        "available": result.get("available"),
        "success": status == "success",
        "sources_checked_count": len(sources),
        "status_update_count": len(status_updates),
        "role_note_count": len(role_notes),
        "ready_edge_warning_count": len(edge_warnings),
        "warning_count": len(warnings),
        "warnings": warnings,
        "last_successful_review_time": result.get("finished_at") if status == "success" else None,
    }


def latest_hermes_review_summary() -> dict[str, Any] | None:
    try:
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT id, status, started_at, finished_at, metadata_json
                FROM context_refresh_runs
                ORDER BY datetime(started_at) DESC, id DESC
                LIMIT 25
                """
            ).fetchall()
    except Exception:
        return None
    latest: dict[str, Any] | None = None
    last_success: str | None = None
    for row in rows:
        data = row_to_dict(row) or {}
        try:
            metadata = json.loads(data.get("metadata_json") or "{}")
        except Exception:
            metadata = {}
        hermes = metadata.get("hermes")
        summary = metadata.get("hermes_summary")
        if not hermes and not summary:
            continue
        summary = dict(summary or hermes_result_summary(hermes if isinstance(hermes, dict) else {}))
        summary["context_run_id"] = data.get("id")
        summary["started_at"] = data.get("started_at")
        summary["finished_at"] = data.get("finished_at")
        if summary.get("success") and not last_success:
            last_success = data.get("finished_at") or data.get("started_at")
        latest = latest or summary
    if latest and last_success:
        latest["last_successful_review_time"] = last_success
    return latest


def _validate_output(payload: dict[str, Any]) -> dict[str, Any]:
    warnings = list(payload.get("warnings") or [])
    status = str(payload.get("status") or "success")
    confidence = str(payload.get("confidence") or "low").lower()
    if confidence not in {"low", "medium", "high"}:
        warnings.append(f"Unexpected Hermes confidence value: {confidence}")
        confidence = "low"
    return {
        "status": status,
        "confidence": confidence,
        "sources_checked": list(payload.get("sources_checked") or []),
        "status_updates": list(payload.get("status_updates") or []),
        "role_shift_notes": list(payload.get("role_shift_notes") or []),
        "ready_edge_warnings": list(payload.get("ready_edge_warnings") or []),
        "warnings": warnings,
        "raw": payload,
    }


async def run_hermes_context_review(packet: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    status = await hermes_status()
    if not settings.hermes_enabled:
        return {
            "available": False,
            "status": "disabled",
            "warnings": ["Hermes is disabled. Set HERMES_ENABLED=true to enable local analyst review."],
            "output": None,
            "prompt_version": HERMES_PROMPT_VERSION,
        }
    if not status.get("available") or not status.get("resolved_bin"):
        return {
            "available": False,
            "status": "unavailable",
            "warnings": [str(status.get("detail") or "Hermes is unavailable.")],
            "output": None,
            "prompt_version": HERMES_PROMPT_VERSION,
        }
    prompt = _review_prompt(packet)
    started = datetime.now(timezone.utc).isoformat()
    try:
        process = await asyncio.create_subprocess_exec(
            str(status["resolved_bin"]),
            "--oneshot",
            prompt,
            "--toolsets",
            settings.hermes_toolsets,
            cwd=str(ROOT),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=settings.hermes_timeout_seconds)
        stdout_text = stdout.decode("utf-8", errors="replace")
        stderr_text = stderr.decode("utf-8", errors="replace")
        if process.returncode:
            return {
                "available": True,
                "status": "failed",
                "warnings": [f"Hermes exited with code {process.returncode}: {stderr_text.strip() or stdout_text.strip()}"],
                "output": None,
                "prompt_version": HERMES_PROMPT_VERSION,
                "started_at": started,
            }
        try:
            output = _validate_output(_parse_json_stdout(stdout_text))
        except Exception as exc:
            return {
                "available": True,
                "status": "invalid_json",
                "warnings": [f"Hermes returned invalid JSON: {exc}"],
                "output": None,
                "raw_stdout": stdout_text[:4000],
                "raw_stderr": stderr_text[:2000],
                "prompt_version": HERMES_PROMPT_VERSION,
                "started_at": started,
            }
        return {
            "available": True,
            "status": "success",
            "warnings": output.get("warnings") or [],
            "output": output,
            "prompt_version": HERMES_PROMPT_VERSION,
            "started_at": started,
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }
    except asyncio.TimeoutError:
        return {
            "available": True,
            "status": "timeout",
            "warnings": [f"Hermes context review timed out after {settings.hermes_timeout_seconds} seconds."],
            "output": None,
            "prompt_version": HERMES_PROMPT_VERSION,
            "started_at": started,
        }
    except Exception as exc:
        return {
            "available": True,
            "status": "failed",
            "warnings": [f"Hermes context review failed: {exc}"],
            "output": None,
            "prompt_version": HERMES_PROMPT_VERSION,
            "started_at": started,
        }
