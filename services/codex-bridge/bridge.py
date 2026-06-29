from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel


app = FastAPI(title="Prop Commander Local Bridge", version="0.1.0")


class AnalyzePacket(BaseModel):
    task: str
    sport: str
    player: str
    opponent: str
    prop_type: str
    market_label: str
    line: float
    book: str
    projection: dict[str, Any]
    drivers: list[str]
    risks: list[str]
    rules: list[str]


@app.get("/status")
def status() -> dict[str, Any]:
    return {
        "available": True,
        "mode": "local_fact_packet_template",
        "bind": "127.0.0.1",
        "note": "Template bridge is ready; Codex-login runner can replace the analyzer behind this API.",
    }


@app.post("/analyze-prop")
def analyze_prop(packet: AnalyzePacket) -> dict[str, Any]:
    projection = packet.projection
    label = str(projection.get("recommendation", "PASS"))
    side = str(projection.get("side", "NONE"))
    confidence = projection.get("confidence", "-")
    verdict = (
        f"{label} {side} on {packet.player} {packet.market_label} {packet.line} at {packet.book}; "
        f"confidence is {confidence}/100 and the explanation is limited to the supplied fact packet."
    )
    return {
        "verdict": verdict,
        "drivers": packet.drivers,
        "risks": packet.risks or ["No explicit risk flags were supplied, but v0 still uses proxy inputs."],
        "change_triggers": [
            "A materially different line or price.",
            "A new injury or availability update.",
            "A richer historical-stat model changing the projected mean.",
        ],
        "final_label": label,
        "final_side": side,
        "raw_text": verdict,
    }

