from __future__ import annotations

from typing import Any

from .closing_lines import closing_for


def normalize_side(side: str | None) -> str | None:
    text = str(side or "").upper()
    if text in {"MORE", "OVER"}:
        return "MORE"
    if text in {"LESS", "UNDER"}:
        return "LESS"
    return None


def side_adjusted_delta(side: str | None, watched_line: float | None, closing_line: float | None) -> float | None:
    side = normalize_side(side)
    if watched_line is None or closing_line is None or side is None:
        return None
    if side == "MORE":
        return float(closing_line) - float(watched_line)
    if side == "LESS":
        return float(watched_line) - float(closing_line)
    return None


def price_delta(side: str | None, watched_over: int | None, watched_under: int | None, closing_over: int | None, closing_under: int | None) -> int | None:
    side = normalize_side(side)
    if side == "MORE" and watched_over is not None and closing_over is not None:
        return int(closing_over) - int(watched_over)
    if side == "LESS" and watched_under is not None and closing_under is not None:
        return int(closing_under) - int(watched_under)
    return None


def clv_block(
    *,
    game_id: int | None,
    player_id: int | None,
    prop_type: str | None,
    side: str | None,
    watched_line: float | None,
    watched_bookmaker: str | None = None,
    watched_over_price: int | None = None,
    watched_under_price: int | None = None,
) -> dict[str, Any]:
    if not game_id or not player_id or not prop_type:
        return {"available": False, "missing_reason": "missing_identity", "warnings": ["Game, player, or prop type is missing."]}
    same_book = closing_for(int(game_id), int(player_id), str(prop_type), watched_bookmaker) if watched_bookmaker else None
    best_market = closing_for(int(game_id), int(player_id), str(prop_type), None)
    closing = same_book or best_market
    if not closing or closing.get("closing_line_value") is None:
        return {
            "available": False,
            "same_book_available": False,
            "missing_reason": (closing or {}).get("unavailable_reason") or "closing_line_unavailable",
            "warnings": ["Closing-line proxy is unavailable for this market."],
        }
    same_delta = (
        side_adjusted_delta(side, watched_line, same_book.get("closing_line_value")) if same_book and same_book.get("closing_line_value") is not None else None
    )
    best_delta = side_adjusted_delta(side, watched_line, closing.get("closing_line_value"))
    pdelta = price_delta(
        side,
        watched_over_price,
        watched_under_price,
        closing.get("closing_over_price"),
        closing.get("closing_under_price"),
    )
    beat = best_delta is not None and (best_delta > 0 or (best_delta == 0 and (pdelta or 0) > 0))
    return {
        "available": True,
        "same_book_available": bool(same_book and same_book.get("closing_prop_snapshot_id")),
        "same_book_line_delta": same_delta,
        "best_market_line_delta": best_delta,
        "side_adjusted_clv": same_delta if same_delta is not None else best_delta,
        "price_delta": pdelta,
        "beat_closing_line": beat,
        "closing_line": closing.get("closing_line_value"),
        "closing_bookmaker": closing.get("bookmaker"),
        "closing_snapshot_id": closing.get("closing_prop_snapshot_id"),
        "method": closing.get("selection_method"),
        "warnings": [] if same_book else ["Same-book closing line unavailable; using best available market proxy."],
    }
