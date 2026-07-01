from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from datetime import datetime, timezone
from typing import Any

from ..config import ROOT, get_settings
from ..db import connect, json_dumps, row_to_dict, rows_to_dicts
from .hermes_agent import hermes_status


HERMES_EDGE_PROMPT_VERSION = "hermes_focused_edge_v1"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        import json

        return json.loads(value)
    except Exception:
        return default


def _parse_json_stdout(stdout: str) -> dict[str, Any]:
    import json

    text = stdout.strip()
    if not text:
        raise ValueError("Hermes returned empty stdout.")
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Hermes response JSON must be an object.")
    return parsed


def _analysis_row(row: dict[str, Any] | None, *, cached: bool = False) -> dict[str, Any] | None:
    if not row:
        return None
    return {
        "id": row.get("id"),
        "prop_snapshot_id": row.get("prop_snapshot_id"),
        "group_id": row.get("group_id"),
        "watchlist_item_id": row.get("watchlist_item_id"),
        "prompt_version": row.get("prompt_version"),
        "inputs_hash": row.get("inputs_hash"),
        "status": row.get("status"),
        "verdict": row.get("verdict"),
        "confidence": row.get("confidence"),
        "recommended_action": row.get("recommended_action"),
        "sources_checked": _loads(row.get("sources_checked_json"), []),
        "supporting_context": _loads(row.get("supporting_context_json"), []),
        "risk_context": _loads(row.get("risk_context_json"), []),
        "what_would_change": _loads(row.get("what_would_change_json"), []),
        "warnings": _loads(row.get("warnings_json"), []),
        "raw_output": _loads(row.get("raw_output_json"), {}),
        "error_message": row.get("error_message"),
        "cached_from_analysis_id": row.get("cached_from_analysis_id"),
        "cached": cached or bool(row.get("cached_from_analysis_id")),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "duration_ms": row.get("duration_ms"),
        "created_at": row.get("created_at"),
    }


def compact_edge_analysis(row: dict[str, Any] | None) -> dict[str, Any] | None:
    analysis = _analysis_row(row)
    if not analysis:
        return None
    return {
        "id": analysis.get("id"),
        "prop_snapshot_id": analysis.get("prop_snapshot_id"),
        "status": analysis.get("status"),
        "verdict": analysis.get("verdict"),
        "confidence": analysis.get("confidence"),
        "recommended_action": analysis.get("recommended_action"),
        "source_count": len(analysis.get("sources_checked") or []),
        "supporting_count": len(analysis.get("supporting_context") or []),
        "risk_count": len(analysis.get("risk_context") or []),
        "warning_count": len(analysis.get("warnings") or []),
        "top_support": (analysis.get("supporting_context") or [{}])[0].get("claim")
        if analysis.get("supporting_context")
        else None,
        "top_risk": (analysis.get("risk_context") or [{}])[0].get("risk") if analysis.get("risk_context") else None,
        "warnings": (analysis.get("warnings") or [])[:3],
        "cached": analysis.get("cached"),
        "created_at": analysis.get("created_at"),
        "finished_at": analysis.get("finished_at"),
    }


def latest_edge_analysis(prop_snapshot_id: int) -> dict[str, Any] | None:
    try:
        with connect() as conn:
            row = row_to_dict(
                conn.execute(
                    """
                    SELECT *
                    FROM hermes_edge_analyses
                    WHERE prop_snapshot_id = ?
                    ORDER BY datetime(created_at) DESC, id DESC
                    LIMIT 1
                    """,
                    (prop_snapshot_id,),
                ).fetchone()
            )
    except sqlite3.OperationalError:
        return None
    return _analysis_row(row)


def latest_edge_analysis_compact(prop_snapshot_id: int | None) -> dict[str, Any] | None:
    if prop_snapshot_id is None:
        return None
    try:
        with connect() as conn:
            row = row_to_dict(
                conn.execute(
                    """
                    SELECT *
                    FROM hermes_edge_analyses
                    WHERE prop_snapshot_id = ?
                    ORDER BY datetime(created_at) DESC, id DESC
                    LIMIT 1
                    """,
                    (int(prop_snapshot_id),),
                ).fetchone()
            )
    except sqlite3.OperationalError:
        return None
    return compact_edge_analysis(row)


def list_edge_analyses(
    *,
    prop_snapshot_id: int | None = None,
    group_id: str | None = None,
    watchlist_item_id: int | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    clauses: list[str] = []
    params: list[Any] = []
    if prop_snapshot_id is not None:
        clauses.append("prop_snapshot_id = ?")
        params.append(prop_snapshot_id)
    if group_id:
        clauses.append("group_id = ?")
        params.append(group_id)
    if watchlist_item_id is not None:
        clauses.append("watchlist_item_id = ?")
        params.append(watchlist_item_id)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT *
                FROM hermes_edge_analyses
                {where}
                ORDER BY datetime(created_at) DESC, id DESC
                LIMIT ?
                """,
                (*params, max(1, min(int(limit), 100))),
            ).fetchall()
        )
    return {"analyses": [_analysis_row(row) for row in rows]}


def _prune_for_packet(evidence: dict[str, Any]) -> dict[str, Any]:
    packet = dict(evidence)
    packet.pop("hermes_edge_analysis", None)
    packet["recent_logs"] = list(packet.get("recent_logs") or [])[:5]
    if isinstance(packet.get("context_refresh"), dict):
        context = dict(packet["context_refresh"])
        context.pop("latest_run", None)
        packet["context_refresh"] = context
    return packet


def build_edge_packet(
    *,
    prop_snapshot_id: int,
    group_id: str | None = None,
    watchlist_item_id: int | None = None,
) -> dict[str, Any]:
    from .queries import prop_evidence

    evidence = prop_evidence(prop_snapshot_id)
    if evidence is None:
        raise ValueError("Prop not found.")
    packet = {
        "task": "focused_hermes_edge_analysis",
        "prompt_version": HERMES_EDGE_PROMPT_VERSION,
        "generated_at": _now(),
        "prop_snapshot_id": prop_snapshot_id,
        "group_id": group_id,
        "watchlist_item_id": watchlist_item_id,
        "evidence": _prune_for_packet(evidence),
        "questions_for_hermes": [
            "Is there source-backed late availability, teammate, role, matchup, or game-context risk for this exact prop?",
            "Do the source-backed facts support the model edge, conflict with it, or leave it unchanged?",
            "What would change the recommended handling before tip?",
        ],
        "rules": [
            "Return JSON only. No Markdown, code fences, or prose outside JSON.",
            "Use public source-backed evidence only.",
            "Do not require or prioritize WNBA official injury report or WNBA official game pages; they often block local automation.",
            "Prefer accessible public sources such as ESPN team injury pages, ESPN player pages, RotoWire WNBA injuries, team news, and reputable news/beat sources.",
            "No source_url plus snippet means no hard supporting or risk claim.",
            "Do not invent starting lineups, defender assignments, usage shifts, odds, or availability statuses.",
            "Do not set caution solely because a source is blocked or because no starter, defender, or usage-shift evidence was found.",
            "If source evidence is weak and no source-backed risk exists, return no_new_info or clean with warnings instead of speculation.",
            "Your output is advisory only and does not change Prop Commander projections, readiness, statuses, or watchlist rows.",
        ],
    }
    hash_packet = dict(packet)
    hash_packet.pop("generated_at", None)
    packet_json = json_dumps(hash_packet)
    return {
        "packet": packet,
        "inputs_hash": hashlib.sha256(packet_json.encode("utf-8")).hexdigest(),
    }


def _edge_prompt(packet: dict[str, Any]) -> str:
    settings = get_settings()
    compact = json_dumps(packet)
    if len(compact) > settings.hermes_max_prompt_chars:
        compact = compact[: settings.hermes_max_prompt_chars] + "...TRUNCATED"
    schema = {
        "status": "success|no_verified_update|failed",
        "verdict": "clean|caution|avoid|no_new_info",
        "confidence": "low|medium|high",
        "recommended_action": "watch|review_manually|skip|no_change",
        "sources_checked": [{"label": "source", "url": "https://...", "checked_at": "ISO timestamp"}],
        "supporting_context": [
            {"claim": "source-backed support", "source_url": "https://...", "snippet": "short quote", "confidence": "low|medium|high"}
        ],
        "risk_context": [
            {"risk": "source-backed risk", "source_url": "https://...", "snippet": "short quote", "confidence": "low|medium|high"}
        ],
        "what_would_change": ["specific condition that would change the read"],
        "warnings": [],
    }
    return (
        "You are Hermes performing a focused WNBA prop edge review for Prop Commander.\n"
        "Return JSON only. No Markdown, no code fences, no prose outside JSON.\n"
        "Analyze only this exact prop/offer using the provided packet plus public web/browser source checks when needed.\n"
        "Work fast. Check the highest-signal public sources for late availability, teammate absence, role risk, matchup context, and ready-edge warnings.\n"
        "Do not require or prioritize WNBA official injury report or WNBA official game pages; they often block local automation.\n"
        "Prefer accessible public sources such as ESPN team injury pages, ESPN player pages, RotoWire WNBA injuries, team news, and reputable news/beat sources.\n"
        "No source_url plus snippet means no hard support or risk claim.\n"
        "Do not invent starters, defender assignments, usage shifts, odds, or availability statuses.\n"
        "Do not set caution solely because a source is blocked or because no starter, defender, or usage-shift evidence was found.\n"
        "If you cannot verify anything useful and no source-backed risk exists, return verdict no_new_info with warnings or empty arrays.\n"
        "This is advisory only and must not imply the model changed.\n"
        f"Required schema example: {json_dumps(schema)}\n"
        f"Focused prop packet: {compact}\n"
    )


def _source_backed(row: dict[str, Any], text_key: str) -> bool:
    return bool(row.get("source_url") and row.get("snippet") and row.get(text_key))


def _non_actionable_warning(text: str) -> bool:
    value = text.lower()
    return (
        ("wnba" in value and ("access denied" in value or "blocked" in value))
        or ("official" in value and "access denied" in value)
        or ("no verified starters" in value)
        or ("no verified starter" in value)
        or ("defender assignment" in value and "not" in value)
        or ("usage" in value and "not verified" in value)
    )


def _validate_edge_output(payload: dict[str, Any]) -> dict[str, Any]:
    warnings = list(payload.get("warnings") or [])
    status = str(payload.get("status") or "success")
    verdict = str(payload.get("verdict") or "no_new_info").lower()
    if verdict not in {"clean", "caution", "avoid", "no_new_info"}:
        warnings.append(f"Unexpected Hermes verdict value: {verdict}")
        verdict = "no_new_info"
    confidence = str(payload.get("confidence") or "low").lower()
    if confidence not in {"low", "medium", "high"}:
        warnings.append(f"Unexpected Hermes confidence value: {confidence}")
        confidence = "low"
    action = str(payload.get("recommended_action") or "no_change").lower()
    if action not in {"watch", "review_manually", "skip", "no_change"}:
        warnings.append(f"Unexpected Hermes recommended_action value: {action}")
        action = "no_change"
    supporting = []
    for row in list(payload.get("supporting_context") or [])[:8]:
        if isinstance(row, dict) and _source_backed(row, "claim"):
            supporting.append(row)
        elif isinstance(row, dict):
            warnings.append(f"Dropped unsupported supporting claim: {row.get('claim') or row}")
    risks = []
    for row in list(payload.get("risk_context") or [])[:8]:
        if isinstance(row, dict) and _source_backed(row, "risk"):
            risks.append(row)
        elif isinstance(row, dict):
            warnings.append(f"Dropped unsupported risk claim: {row.get('risk') or row}")
    warnings = list(dict.fromkeys(str(warning) for warning in warnings))
    if verdict == "caution" and not risks and warnings and all(_non_actionable_warning(warning) for warning in warnings):
        verdict = "no_new_info"
        if action in {"review_manually", "skip"}:
            action = "no_change"
    return {
        "status": status,
        "verdict": verdict,
        "confidence": confidence,
        "recommended_action": action,
        "sources_checked": list(payload.get("sources_checked") or [])[:10],
        "supporting_context": supporting,
        "risk_context": risks,
        "what_would_change": list(payload.get("what_would_change") or [])[:8],
        "warnings": warnings,
        "raw": payload,
    }


def _insert_analysis(
    *,
    prop_snapshot_id: int,
    group_id: str | None,
    watchlist_item_id: int | None,
    inputs_hash: str,
    status: str,
    started_at: str,
    finished_at: str | None = None,
    duration_ms: int | None = None,
    verdict: str | None = None,
    confidence: str | None = None,
    recommended_action: str | None = None,
    sources_checked: list[Any] | None = None,
    supporting_context: list[Any] | None = None,
    risk_context: list[Any] | None = None,
    what_would_change: list[Any] | None = None,
    warnings: list[str] | None = None,
    raw_output: dict[str, Any] | None = None,
    error_message: str | None = None,
    cached_from_analysis_id: int | None = None,
) -> dict[str, Any]:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO hermes_edge_analyses(
              prop_snapshot_id, group_id, watchlist_item_id, prompt_version, inputs_hash,
              status, verdict, confidence, recommended_action, sources_checked_json,
              supporting_context_json, risk_context_json, what_would_change_json,
              warnings_json, raw_output_json, error_message, cached_from_analysis_id,
              started_at, finished_at, duration_ms
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prop_snapshot_id,
                group_id,
                watchlist_item_id,
                HERMES_EDGE_PROMPT_VERSION,
                inputs_hash,
                status,
                verdict,
                confidence,
                recommended_action,
                json_dumps(sources_checked or []),
                json_dumps(supporting_context or []),
                json_dumps(risk_context or []),
                json_dumps(what_would_change or []),
                json_dumps(warnings or []),
                json_dumps(raw_output or {}),
                error_message,
                cached_from_analysis_id,
                started_at,
                finished_at,
                duration_ms,
            ),
        )
        row = row_to_dict(conn.execute("SELECT * FROM hermes_edge_analyses WHERE id = ?", (int(cur.lastrowid),)).fetchone())
    return _analysis_row(row) or {}


async def run_edge_analysis(
    *,
    prop_snapshot_id: int,
    group_id: str | None = None,
    watchlist_item_id: int | None = None,
    dry_run: bool = False,
    force_refresh: bool = False,
) -> dict[str, Any]:
    settings = get_settings()
    built = build_edge_packet(prop_snapshot_id=prop_snapshot_id, group_id=group_id, watchlist_item_id=watchlist_item_id)
    inputs_hash = built["inputs_hash"]
    packet = built["packet"]
    if dry_run:
        return {
            "dry_run": True,
            "cached": False,
            "inputs_hash": inputs_hash,
            "prompt_version": HERMES_EDGE_PROMPT_VERSION,
            "packet": packet,
            "analysis": None,
            "warnings": [],
        }
    if not force_refresh:
        with connect() as conn:
            cached = row_to_dict(
                conn.execute(
                    """
                    SELECT *
                    FROM hermes_edge_analyses
                    WHERE inputs_hash = ? AND status = 'success'
                    ORDER BY datetime(created_at) DESC, id DESC
                    LIMIT 1
                    """,
                    (inputs_hash,),
                ).fetchone()
            )
        if cached:
            return {
                "dry_run": False,
                "cached": True,
                "inputs_hash": inputs_hash,
                "prompt_version": HERMES_EDGE_PROMPT_VERSION,
                "analysis": _analysis_row(cached, cached=True),
                "warnings": [],
            }
    status = await hermes_status()
    started = _now()
    if not settings.hermes_enabled:
        analysis = _insert_analysis(
            prop_snapshot_id=prop_snapshot_id,
            group_id=group_id,
            watchlist_item_id=watchlist_item_id,
            inputs_hash=inputs_hash,
            status="disabled",
            started_at=started,
            finished_at=_now(),
            warnings=["Hermes is disabled. Set HERMES_ENABLED=true to enable focused edge analysis."],
            error_message="Hermes disabled.",
        )
        return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
    if not status.get("available") or not status.get("resolved_bin"):
        detail = str(status.get("detail") or "Hermes is unavailable.")
        analysis = _insert_analysis(
            prop_snapshot_id=prop_snapshot_id,
            group_id=group_id,
            watchlist_item_id=watchlist_item_id,
            inputs_hash=inputs_hash,
            status="unavailable",
            started_at=started,
            finished_at=_now(),
            warnings=[detail],
            error_message=detail,
        )
        return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
    prompt = _edge_prompt(packet)
    start_dt = datetime.now(timezone.utc)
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
        finished = _now()
        duration_ms = int((datetime.now(timezone.utc) - start_dt).total_seconds() * 1000)
        stdout_text = stdout.decode("utf-8", errors="replace")
        stderr_text = stderr.decode("utf-8", errors="replace")
        if process.returncode:
            message = f"Hermes exited with code {process.returncode}: {stderr_text.strip() or stdout_text.strip()}"
            analysis = _insert_analysis(
                prop_snapshot_id=prop_snapshot_id,
                group_id=group_id,
                watchlist_item_id=watchlist_item_id,
                inputs_hash=inputs_hash,
                status="failed",
                started_at=started,
                finished_at=finished,
                duration_ms=duration_ms,
                warnings=[message],
                error_message=message[:2000],
                raw_output={"stdout": stdout_text[:4000], "stderr": stderr_text[:2000]},
            )
            return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
        try:
            output = _validate_edge_output(_parse_json_stdout(stdout_text))
        except Exception as exc:
            message = f"Hermes returned invalid JSON: {exc}"
            analysis = _insert_analysis(
                prop_snapshot_id=prop_snapshot_id,
                group_id=group_id,
                watchlist_item_id=watchlist_item_id,
                inputs_hash=inputs_hash,
                status="invalid_json",
                started_at=started,
                finished_at=finished,
                duration_ms=duration_ms,
                warnings=[message],
                error_message=message,
                raw_output={"stdout": stdout_text[:4000], "stderr": stderr_text[:2000]},
            )
            return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
        analysis = _insert_analysis(
            prop_snapshot_id=prop_snapshot_id,
            group_id=group_id,
            watchlist_item_id=watchlist_item_id,
            inputs_hash=inputs_hash,
            status="success",
            started_at=started,
            finished_at=finished,
            duration_ms=duration_ms,
            verdict=output["verdict"],
            confidence=output["confidence"],
            recommended_action=output["recommended_action"],
            sources_checked=output["sources_checked"],
            supporting_context=output["supporting_context"],
            risk_context=output["risk_context"],
            what_would_change=output["what_would_change"],
            warnings=output["warnings"],
            raw_output=output["raw"],
        )
        return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
    except asyncio.TimeoutError:
        message = f"Hermes focused edge analysis timed out after {settings.hermes_timeout_seconds} seconds."
        analysis = _insert_analysis(
            prop_snapshot_id=prop_snapshot_id,
            group_id=group_id,
            watchlist_item_id=watchlist_item_id,
            inputs_hash=inputs_hash,
            status="timeout",
            started_at=started,
            finished_at=_now(),
            duration_ms=int((datetime.now(timezone.utc) - start_dt).total_seconds() * 1000),
            warnings=[message],
            error_message=message,
        )
        return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
    except Exception as exc:
        message = f"Hermes focused edge analysis failed: {exc}"
        analysis = _insert_analysis(
            prop_snapshot_id=prop_snapshot_id,
            group_id=group_id,
            watchlist_item_id=watchlist_item_id,
            inputs_hash=inputs_hash,
            status="failed",
            started_at=started,
            finished_at=_now(),
            duration_ms=int((datetime.now(timezone.utc) - start_dt).total_seconds() * 1000),
            warnings=[message],
            error_message=message[:2000],
        )
        return {"dry_run": False, "cached": False, "inputs_hash": inputs_hash, "analysis": analysis, "warnings": analysis.get("warnings") or []}
