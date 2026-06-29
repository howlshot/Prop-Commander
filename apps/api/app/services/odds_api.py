from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import httpx

from ..config import get_settings, redact_url
from ..db import connect, json_dumps
from ..markets import ALL_MARKETS, MAJOR_MARKETS, MARKET_LABELS
from .entity_matching import normalize_name
from .game_reconciliation import reconcile_games
from .prop_context import prop_context
from .projections import distribution_stub, project_prop


SOURCE = "the_odds_api"
GAME_MARKETS = ("h2h", "spreads", "totals")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _quota_from_headers(headers: httpx.Headers) -> dict[str, str | None]:
    return {
        "requests_used": headers.get("x-requests-used"),
        "requests_remaining": headers.get("x-requests-remaining"),
        "requests_last": headers.get("x-requests-last"),
    }


def _int_header(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _update_sync_quota(sync_run_id: int, headers: httpx.Headers) -> None:
    used = _int_header(headers.get("x-requests-used"))
    remaining = _int_header(headers.get("x-requests-remaining"))
    if used is None and remaining is None:
        return
    with connect() as conn:
        conn.execute(
            """
            UPDATE source_sync_runs
            SET requests_used = COALESCE(?, requests_used),
                requests_remaining = COALESCE(?, requests_remaining)
            WHERE id = ?
            """,
            (used, remaining, sync_run_id),
        )


def _safe_headers(headers: httpx.Headers) -> dict[str, str]:
    allow = {
        "content-type",
        "x-requests-used",
        "x-requests-remaining",
        "x-requests-last",
        "date",
    }
    return {key: value for key, value in headers.items() if key.lower() in allow}


def _insert_sync_run(sync_type: str) -> int:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO source_sync_runs(source, sync_type, status, metadata_json) VALUES (?, ?, ?, ?)",
            (SOURCE, sync_type, "running", "{}"),
        )
        return int(cur.lastrowid)


def _finish_sync_run(sync_run_id: int, status: str, message: str, metadata: dict[str, Any] | None = None) -> None:
    with connect() as conn:
        conn.execute(
            """
            UPDATE source_sync_runs
            SET status = ?, finished_at = CURRENT_TIMESTAMP, message = ?, metadata_json = ?
            WHERE id = ?
            """,
            (status, message, json_dumps(metadata or {}), sync_run_id),
        )


def _save_raw_response(
    sync_run_id: int,
    endpoint: str,
    request_url: str,
    response: httpx.Response,
) -> int:
    _update_sync_quota(sync_run_id, response.headers)
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO raw_api_responses(
              sync_run_id, source, endpoint, request_url_redacted, status_code,
              response_headers_json, quota_json, response_body, source_updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sync_run_id,
                SOURCE,
                endpoint,
                redact_url(request_url),
                response.status_code,
                json_dumps(_safe_headers(response.headers)),
                json_dumps(_quota_from_headers(response.headers)),
                response.text,
                response.headers.get("date"),
            ),
        )
        return int(cur.lastrowid)


def _upsert_game(event: dict[str, Any]) -> int:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(source, source_event_id, commence_time, home_team, away_team, updated_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(source, source_event_id)
            DO UPDATE SET commence_time=excluded.commence_time, home_team=excluded.home_team,
              away_team=excluded.away_team, updated_at=CURRENT_TIMESTAMP
            """,
            (
                SOURCE,
                event["id"],
                event.get("commence_time"),
                event.get("home_team"),
                event.get("away_team"),
            ),
        )
        row = conn.execute(
            "SELECT id FROM games WHERE source = ? AND source_event_id = ?",
            (SOURCE, event["id"]),
        ).fetchone()
        return int(row["id"])


def _upsert_player(name: str) -> int:
    normalized = normalize_name(name)
    with connect() as conn:
        row = conn.execute(
            """
            SELECT id
            FROM players
            WHERE normalized_name = ? AND sport = 'WNBA'
            ORDER BY CASE WHEN team_id IS NULL THEN 0 ELSE 1 END, id
            LIMIT 1
            """,
            (normalized,),
        ).fetchone()
        if row:
            return int(row["id"])
        conn.execute(
            "INSERT OR IGNORE INTO players(name, sport, normalized_name) VALUES (?, 'WNBA', ?)",
            (name, normalized),
        )
        row = conn.execute(
            "SELECT id FROM players WHERE normalized_name = ? AND sport = 'WNBA' AND team_id IS NULL",
            (normalized,),
        ).fetchone()
        return int(row["id"])


def _upsert_bookmaker(bookmaker: dict[str, Any]) -> int:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO bookmakers(source, bookmaker_key, title)
            VALUES (?, ?, ?)
            ON CONFLICT(source, bookmaker_key) DO UPDATE SET title=excluded.title
            """,
            (SOURCE, bookmaker.get("key"), bookmaker.get("title") or bookmaker.get("key")),
        )
        row = conn.execute(
            "SELECT id FROM bookmakers WHERE source = ? AND bookmaker_key = ?",
            (SOURCE, bookmaker.get("key")),
        ).fetchone()
        return int(row["id"])


def _seed_market_table() -> None:
    with connect() as conn:
        for market_key in ALL_MARKETS:
            tier = "major" if market_key in MAJOR_MARKETS else "secondary"
            conn.execute(
                """
                INSERT INTO player_prop_markets(market_key, market_label, market_tier)
                VALUES (?, ?, ?)
                ON CONFLICT(market_key) DO UPDATE SET market_label=excluded.market_label, market_tier=excluded.market_tier
                """,
                (market_key, MARKET_LABELS.get(market_key, market_key), tier),
            )


def _insert_projection(prop_snapshot_id: int) -> None:
    with connect() as conn:
        snapshot = conn.execute("SELECT * FROM player_prop_snapshots WHERE id = ?", (prop_snapshot_id,)).fetchone()
        if snapshot is None:
            return
        snapshot_dict = dict(snapshot)
        context = prop_context(snapshot_dict)
        projection = project_prop(snapshot_dict, context=context)
        cur = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over,
              prob_under, fair_line, confidence, inputs_hash, projected_minutes,
              season_rate, last5_rate, last10_rate, probability_more, probability_less,
              drivers_json, risks_json, missing_data_json, evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prop_snapshot_id,
                projection.model_version,
                projection.projected_mean,
                projection.projected_median,
                projection.prob_over,
                projection.prob_under,
                projection.fair_line,
                projection.confidence,
                projection.inputs_hash,
                projection.projected_minutes,
                projection.season_rate,
                projection.last5_rate,
                projection.last10_rate,
                projection.probability_more,
                projection.probability_less,
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
                json_dumps(projection.missing_data),
                json_dumps(projection.evidence),
            ),
        )
        projection_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO recommendations(projection_id, label, side, quick_reason, drivers_json, risks_json)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                projection_id,
                projection.label,
                projection.side,
                projection.quick_reason,
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
            ),
        )
        conn.execute(
            "INSERT INTO confidence_scores(projection_id, score, factors_json) VALUES (?, ?, ?)",
            (
                projection_id,
                projection.confidence,
                json_dumps({"model_version": projection.model_version, "noisy_market": snapshot["prop_type"] not in MAJOR_MARKETS}),
            ),
        )
        conn.execute(
            "INSERT INTO simulation_outputs(projection_id, distribution_json) VALUES (?, ?)",
            (projection_id, json_dumps(distribution_stub(projection.projected_mean, snapshot["line_value"], snapshot["prop_type"]))),
        )


def _normalize_event_odds(payload: dict[str, Any], raw_response_id: int, sync_run_id: int | None = None) -> int:
    event = {
        "id": payload["id"],
        "commence_time": payload.get("commence_time"),
        "home_team": payload.get("home_team"),
        "away_team": payload.get("away_team"),
    }
    game_id = _upsert_game(event)
    inserted = 0
    for bookmaker in payload.get("bookmakers", []):
        bookmaker_id = _upsert_bookmaker(bookmaker)
        bookmaker_title = bookmaker.get("title") or bookmaker.get("key") or "Unknown Book"
        for market in bookmaker.get("markets", []):
            market_key = market.get("key")
            if market_key not in ALL_MARKETS:
                continue
            grouped: dict[tuple[str, float], dict[str, Any]] = {}
            for outcome in market.get("outcomes", []):
                player_name = outcome.get("description") or outcome.get("name")
                point = outcome.get("point")
                if not player_name or point is None:
                    continue
                group = grouped.setdefault((player_name, float(point)), {"over": None, "under": None})
                outcome_name = str(outcome.get("name", "")).lower()
                if outcome_name == "over":
                    group["over"] = outcome.get("price")
                elif outcome_name == "under":
                    group["under"] = outcome.get("price")
            for (player_name, point), prices in grouped.items():
                player_id = _upsert_player(player_name)
                with connect() as conn:
                    cur = conn.execute(
                        """
                        INSERT INTO player_prop_snapshots(
                          source, bookmaker, game_id, player_id, prop_type, line_value, over_price,
                          under_price, market_key, source_updated_at, raw_response_id, sync_run_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            SOURCE,
                            bookmaker_title,
                            game_id,
                            player_id,
                            market_key,
                            point,
                            prices["over"],
                            prices["under"],
                            market_key,
                            market.get("last_update"),
                            raw_response_id,
                            sync_run_id,
                        ),
                    )
                    prop_snapshot_id = int(cur.lastrowid)
                _insert_projection(prop_snapshot_id)
                inserted += 1
    return inserted


def _normalize_game_odds(payload: dict[str, Any], raw_response_id: int, sync_run_id: int | None = None) -> int:
    event = {
        "id": payload["id"],
        "commence_time": payload.get("commence_time"),
        "home_team": payload.get("home_team"),
        "away_team": payload.get("away_team"),
    }
    game_id = _upsert_game(event)
    inserted = 0
    for bookmaker in payload.get("bookmakers", []):
        bookmaker_id = _upsert_bookmaker(bookmaker)
        for market in bookmaker.get("markets", []):
            market_key = market.get("key")
            if market_key not in GAME_MARKETS:
                continue
            for outcome in market.get("outcomes", []):
                outcome_name = outcome.get("name")
                if not outcome_name:
                    continue
                with connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO game_odds_snapshots(
                          game_id, bookmaker_id, market_key, outcome_name, price, point,
                          source_updated_at, raw_response_id, sync_run_id
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            game_id,
                            bookmaker_id,
                            market_key,
                            outcome_name,
                            outcome.get("price"),
                            outcome.get("point"),
                            market.get("last_update"),
                            raw_response_id,
                            sync_run_id,
                        ),
                    )
                inserted += 1
    return inserted


async def refresh_today() -> dict[str, Any]:
    settings = get_settings()
    if not settings.has_odds_key:
        raise RuntimeError("ODDS_API_KEY is missing. Add it to .env.local before refreshing data.")

    _seed_market_table()
    sync_run_id = _insert_sync_run("today")
    events_inserted = 0
    props_inserted = 0
    game_odds_inserted = 0
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            events_params = {"apiKey": settings.odds_api_key, "dateFormat": "iso"}
            events_url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events"
            events_response = await client.get(events_url, params=events_params)
            _save_raw_response(sync_run_id, "events", str(events_response.request.url), events_response)
            events_response.raise_for_status()
            events = events_response.json()
            for event in events:
                _upsert_game(event)
                events_inserted += 1

            markets = ",".join(ALL_MARKETS)
            for event in events:
                odds_url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events/{event['id']}/odds"
                odds_params = {
                    "apiKey": settings.odds_api_key,
                    "regions": "us",
                    "markets": markets,
                    "oddsFormat": "american",
                    "dateFormat": "iso",
                }
                response = await client.get(odds_url, params=odds_params)
                raw_id = _save_raw_response(sync_run_id, "event_odds", str(response.request.url), response)
                if response.status_code == 422:
                    continue
                response.raise_for_status()
                props_inserted += _normalize_event_odds(response.json(), raw_id, sync_run_id)

                game_odds_params = {
                    "apiKey": settings.odds_api_key,
                    "regions": "us",
                    "markets": ",".join(GAME_MARKETS),
                    "oddsFormat": "american",
                    "dateFormat": "iso",
                }
                game_odds_response = await client.get(odds_url, params=game_odds_params)
                game_raw_id = _save_raw_response(sync_run_id, "event_game_odds", str(game_odds_response.request.url), game_odds_response)
                if game_odds_response.status_code == 422:
                    continue
                game_odds_response.raise_for_status()
                game_odds_inserted += _normalize_game_odds(game_odds_response.json(), game_raw_id, sync_run_id)

        reconciliation = reconcile_games()
        _finish_sync_run(
            sync_run_id,
            "success",
            f"Pulled {events_inserted} events, {props_inserted} prop snapshots, and {game_odds_inserted} game odds rows.",
            {
                "events_inserted": events_inserted,
                "props_inserted": props_inserted,
                "game_odds_inserted": game_odds_inserted,
                "reconciliation": reconciliation,
            },
        )
        return {
            "sync_run_id": sync_run_id,
            "events_inserted": events_inserted,
            "props_inserted": props_inserted,
            "game_odds_inserted": game_odds_inserted,
            "reconciliation": reconciliation,
        }
    except Exception as exc:
        _finish_sync_run(sync_run_id, "failed", str(exc))
        raise


async def refresh_game(game_id: int) -> dict[str, Any]:
    settings = get_settings()
    if not settings.has_odds_key:
        raise RuntimeError("ODDS_API_KEY is missing. Add it to .env.local before refreshing data.")
    with connect() as conn:
        game = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if game is None:
        raise ValueError("Game not found.")

    sync_run_id = _insert_sync_run("game")
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            odds_url = f"{settings.odds_api_base_url}/v4/sports/{settings.odds_api_sport_key}/events/{game['source_event_id']}/odds"
            response = await client.get(
                odds_url,
                params={
                    "apiKey": settings.odds_api_key,
                    "regions": "us",
                    "markets": ",".join(ALL_MARKETS),
                    "oddsFormat": "american",
                    "dateFormat": "iso",
                },
            )
            raw_id = _save_raw_response(sync_run_id, "event_odds", str(response.request.url), response)
            response.raise_for_status()
            props_inserted = _normalize_event_odds(response.json(), raw_id, sync_run_id)
            game_odds_response = await client.get(
                odds_url,
                params={
                    "apiKey": settings.odds_api_key,
                    "regions": "us",
                    "markets": ",".join(GAME_MARKETS),
                    "oddsFormat": "american",
                    "dateFormat": "iso",
                },
            )
            game_raw_id = _save_raw_response(sync_run_id, "event_game_odds", str(game_odds_response.request.url), game_odds_response)
            game_odds_inserted = 0
            if game_odds_response.status_code != 422:
                game_odds_response.raise_for_status()
                game_odds_inserted = _normalize_game_odds(game_odds_response.json(), game_raw_id, sync_run_id)
        reconciliation = reconcile_games()
        _finish_sync_run(
            sync_run_id,
            "success",
            f"Pulled {props_inserted} prop snapshots and {game_odds_inserted} game odds rows.",
            {"props_inserted": props_inserted, "game_odds_inserted": game_odds_inserted, "reconciliation": reconciliation},
        )
        return {
            "sync_run_id": sync_run_id,
            "props_inserted": props_inserted,
            "game_odds_inserted": game_odds_inserted,
            "reconciliation": reconciliation,
        }
    except Exception as exc:
        _finish_sync_run(sync_run_id, "failed", str(exc))
        raise
