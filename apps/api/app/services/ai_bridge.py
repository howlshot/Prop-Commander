from __future__ import annotations

import json
from typing import Any

import httpx

from ..config import get_settings
from ..db import connect, json_dumps
from .queries import prop_detail, prop_evidence


PROMPT_VERSION = "prop_commander_v0"


async def bridge_status() -> dict[str, Any]:
    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(f"{settings.codex_bridge_url}/status")
            response.raise_for_status()
            data = response.json()
            return {"available": True, "url": settings.codex_bridge_url, "detail": data}
    except Exception:
        return {"available": False, "url": settings.codex_bridge_url, "detail": "Bridge unavailable"}


def build_fact_packet(prop_snapshot_id: int) -> dict[str, Any]:
    evidence = prop_evidence(prop_snapshot_id)
    if evidence is None:
        raise ValueError("Prop not found.")
    projection = evidence["projection"]
    market = evidence["market"]
    player = evidence["player"]
    game = evidence["game"]
    return {
        "task": "explain_prop_analysis",
        "sport": "WNBA",
        "player": player,
        "game": game,
        "prop_type": market["prop_type"],
        "market_label": market["market_label"],
        "line": market["line_value"],
        "book": market["bookmaker"],
        "market": market,
        "projection": projection,
        "minutes": evidence["minutes"],
        "rates": evidence["rates"],
        "recent_logs": evidence["recent_logs"],
        "drivers": evidence["drivers"],
        "risks": evidence["risks"],
        "missing_data": evidence["missing_data"],
        "formula": evidence["formula"],
        "data_freshness": {
            "props": market["ingested_at"],
            "source_updated_at": market["source_updated_at"],
        },
        "rules": [
            "Use only provided facts.",
            "Do not invent injuries, defender assignments, or prop lines.",
            "Mention uncertainty when data is missing or the fallback model is active.",
            "If a value is absent from this packet, say it is unavailable instead of filling it in.",
        ],
    }


def _cached_output(inputs_hash: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT ao.*, aar.status, aar.bridge_status, aar.error
            FROM ai_outputs ao
            JOIN ai_analysis_runs aar ON aar.id = ao.analysis_run_id
            WHERE ao.inputs_hash = ?
            ORDER BY ao.id DESC
            LIMIT 1
            """,
            (inputs_hash,),
        ).fetchone()
    if row is None:
        return None
    data = dict(row)
    for key in ("drivers_json", "risks_json", "change_triggers_json"):
        try:
            data[key.replace("_json", "")] = json.loads(data.pop(key))
        except Exception:
            data[key.replace("_json", "")] = []
    return data


async def analyze_prop(prop_snapshot_id: int) -> dict[str, Any]:
    detail = prop_detail(prop_snapshot_id)
    if detail is None:
        raise ValueError("Prop not found.")
    inputs_hash = detail["inputs_hash"]
    cached = _cached_output(inputs_hash)
    if cached:
        return {"cached": True, "output": cached}

    packet = build_fact_packet(prop_snapshot_id)
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO ai_fact_packets(prop_snapshot_id, inputs_hash, prompt_version, packet_json)
            VALUES (?, ?, ?, ?)
            """,
            (prop_snapshot_id, inputs_hash, PROMPT_VERSION, json_dumps(packet)),
        )
        fact_packet_id = int(cur.lastrowid)

    status = await bridge_status()
    if not status["available"]:
        with connect() as conn:
            run = conn.execute(
                """
                INSERT INTO ai_analysis_runs(fact_packet_id, bridge_status, status, error)
                VALUES (?, ?, ?, ?)
                """,
                (fact_packet_id, "unavailable", "failed", "Local Codex bridge unavailable."),
            )
            run_id = int(run.lastrowid)
            conn.execute(
                """
                INSERT INTO ai_outputs(
                  analysis_run_id, inputs_hash, verdict, drivers_json, risks_json,
                  change_triggers_json, final_label, final_side, raw_text
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    inputs_hash,
                    "AI bridge unavailable; showing deterministic model output only.",
                    json_dumps(packet["drivers"]),
                    json_dumps(packet["risks"]),
                    json_dumps(["Start the local Codex bridge and rerun analysis."]),
                    detail["label"],
                    detail["side"],
                    "Local Codex bridge unavailable.",
                ),
            )
        return {"cached": False, "output": _cached_output(inputs_hash)}

    settings = get_settings()
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(f"{settings.codex_bridge_url}/analyze-prop", json=packet)
            response.raise_for_status()
            payload = response.json()
        with connect() as conn:
            run = conn.execute(
                """
                INSERT INTO ai_analysis_runs(fact_packet_id, bridge_status, status)
                VALUES (?, ?, ?)
                """,
                (fact_packet_id, "available", "success"),
            )
            run_id = int(run.lastrowid)
            conn.execute(
                """
                INSERT INTO ai_outputs(
                  analysis_run_id, inputs_hash, verdict, drivers_json, risks_json,
                  change_triggers_json, final_label, final_side, raw_text
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    inputs_hash,
                    payload.get("verdict"),
                    json_dumps(payload.get("drivers", [])),
                    json_dumps(payload.get("risks", [])),
                    json_dumps(payload.get("change_triggers", [])),
                    payload.get("final_label", detail["label"]),
                    payload.get("final_side", detail["side"]),
                    payload.get("raw_text") or json.dumps(payload),
                ),
            )
    except Exception as exc:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO ai_analysis_runs(fact_packet_id, bridge_status, status, error)
                VALUES (?, ?, ?, ?)
                """,
                (fact_packet_id, "available", "failed", str(exc)),
            )
        raise
    return {"cached": False, "output": _cached_output(inputs_hash)}
