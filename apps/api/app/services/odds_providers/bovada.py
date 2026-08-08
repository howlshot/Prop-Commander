from __future__ import annotations

import json
import re
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from ...config import get_settings
from ...db import connect, json_dumps, rows_to_dicts
from ..entity_matching import normalize_name
from .base import ProviderProbeResult


SOURCE = "bovada_experimental"
PROVIDER = "bovada"
BOOKMAKER = "Bovada"

TEAM_BY_ABBR = {
    "ATL": "Atlanta Dream",
    "CHI": "Chicago Sky",
    "CON": "Connecticut Sun",
    "DAL": "Dallas Wings",
    "GSV": "Golden State Valkyries",
    "IND": "Indiana Fever",
    "LVA": "Las Vegas Aces",
    "LAS": "Los Angeles Sparks",
    "LA": "Los Angeles Sparks",
    "LASP": "Los Angeles Sparks",
    "MIN": "Minnesota Lynx",
    "NYL": "New York Liberty",
    "NY": "New York Liberty",
    "PHO": "Phoenix Mercury",
    "PHX": "Phoenix Mercury",
    "POR": "Portland Fire",
    "SEA": "Seattle Storm",
    "TOR": "Toronto Tempo",
    "WAS": "Washington Mystics",
    "WSH": "Washington Mystics",
}

MARKET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("player_points_rebounds_assists", re.compile(r"^Total Points, Rebounds and Assists - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_points_assists", re.compile(r"^Total Points and Assists - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_points_rebounds", re.compile(r"^Total Points and Rebounds - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_rebounds_assists", re.compile(r"^Total Rebounds and Assists - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_threes", re.compile(r"^Total Made 3 Points Shots - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_points", re.compile(r"^Total Points - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_rebounds", re.compile(r"^Total Rebounds - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
    ("player_assists", re.compile(r"^Total Assists - (?P<player>.+?) \((?P<team>[^)]+)\)$")),
)


@dataclass(frozen=True)
class ParsedOffer:
    source_event_id: str
    source_market_id: str
    source_selection_id: str
    source_start_time: str | None
    source_home_team: str | None
    source_away_team: str | None
    source_updated_at: str | None
    game_id: int | None
    player_id: int | None
    player_name: str
    team_name: str | None
    opponent_name: str | None
    prop_type: str
    market_label: str
    line_value: float
    over_price: int | None
    under_price: int | None
    confidence: float
    parse_status: str
    metadata: dict[str, Any]


class BovadaExperimentalProvider:
    source_name = SOURCE
    trusted_level = "experimental"
    supports_game_odds = True
    supports_player_props = True
    supports_watchlist_only = False

    def __init__(
        self,
        *,
        fetcher: Callable[[str, int], tuple[int, str, dict[str, str]]] | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self._fetcher = fetcher or self._fetch_url
        self._sleeper = sleeper or time.sleep

    def coverage(self) -> dict[str, Any]:
        settings = get_settings()
        with connect() as conn:
            run = conn.execute(
                """
                SELECT *
                FROM supplemental_source_runs
                WHERE source = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (self.source_name,),
            ).fetchone()
            offers = conn.execute(
                """
                SELECT
                  COUNT(*) AS offers,
                  COUNT(DISTINCT source_event_id) AS events,
                  COUNT(DISTINCT prop_type) AS markets,
                  COUNT(DISTINCT CASE WHEN game_id IS NOT NULL THEN source_event_id END) AS matched_events,
                  COUNT(DISTINCT CASE WHEN player_id IS NOT NULL THEN player_id END) AS matched_players,
                  SUM(CASE WHEN parse_status != 'parsed' THEN 1 ELSE 0 END) AS parse_failures,
                  MAX(fetched_at) AS latest_offer_at
                FROM supplemental_prop_offers
                WHERE source = ?
                """,
                (self.source_name,),
            ).fetchone()
            by_market = rows_to_dicts(
                conn.execute(
                    """
                    SELECT prop_type, COUNT(*) AS offers
                    FROM supplemental_prop_offers
                    WHERE source = ? AND prop_type IS NOT NULL
                    GROUP BY prop_type
                    ORDER BY offers DESC, prop_type
                    """,
                    (self.source_name,),
                ).fetchall()
            )
            seven_day = conn.execute(
                """
                SELECT
                  COUNT(*) AS probes,
                  AVG(fetched_events) AS avg_events_found,
                  AVG(COALESCE(json_extract(metadata_json, '$.events_with_player_props'), 0)) AS avg_events_with_player_props,
                  AVG(COALESCE(json_extract(metadata_json, '$.major_markets_covered'), 0)) AS avg_major_markets_covered,
                  SUM(parsed_offers) AS parsed_offers,
                  SUM(parse_failures) AS parse_failures
                FROM supplemental_source_runs
                WHERE source = ?
                  AND datetime(started_at) >= datetime('now', '-7 days')
                """,
                (self.source_name,),
            ).fetchone()
        offers_dict = dict(offers) if offers else {}
        run_dict = dict(run) if run else None
        metadata = _loads(run_dict.get("metadata_json") if run_dict else None, {})
        warnings = _loads(run_dict.get("warnings_json") if run_dict else None, [])
        if not settings.experimental_bovada_enabled:
            warnings = [*warnings, "Bovada experimental provider is disabled."]
        return {
            "source": self.source_name,
            "trusted_level": self.trusted_level,
            "enabled": settings.experimental_bovada_enabled,
            "last_run": run_dict,
            "events": int(offers_dict.get("events") or 0),
            "markets": int(offers_dict.get("markets") or 0),
            "offers": int(offers_dict.get("offers") or 0),
            "matched_events": int(offers_dict.get("matched_events") or 0),
            "matched_players": int(offers_dict.get("matched_players") or 0),
            "parse_failures": int(offers_dict.get("parse_failures") or 0),
            "latest_offer_at": offers_dict.get("latest_offer_at"),
            "events_with_game_lines": int(metadata.get("events_with_game_lines") or 0),
            "events_with_player_props": int(metadata.get("events_with_player_props") or 0),
            "offers_by_market": by_market,
            "seven_day": dict(seven_day) if seven_day else {},
            "stale": False,
            "warnings": warnings,
        }

    async def probe(
        self,
        *,
        sport: str = "wnba",
        dry_run: bool = False,
        max_events: int | None = None,
        detail_events_only: bool = False,
        store_raw: bool = True,
    ) -> ProviderProbeResult:
        settings = get_settings()
        if sport.lower() != "wnba":
            return ProviderProbeResult(
                enabled=settings.experimental_bovada_enabled,
                status="unsupported_sport",
                warnings=["Bovada experimental provider currently supports WNBA only."],
                metadata={"sport": sport, "dry_run": dry_run},
            )
        if not settings.experimental_bovada_enabled:
            return ProviderProbeResult(
                enabled=False,
                status="disabled",
                warnings=["Set EXPERIMENTAL_BOVADA_ENABLED=true to run a conservative public-source probe."],
                metadata={"sport": sport, "dry_run": dry_run},
            )

        started_at = datetime.now(timezone.utc).isoformat()
        warnings: list[str] = []
        parse_failures = 0
        raw_responses_stored = 0
        fetched_markets = 0
        raw_refs: dict[str, int | None] = {}
        max_events = max(0, min(int(max_events or settings.bovada_max_events_per_probe), settings.bovada_max_events_per_probe))
        league_url = _league_url(settings.bovada_base_url)
        try:
            status_code, league_body, headers = self._fetcher(league_url, settings.bovada_request_timeout_seconds)
            league_payload = json.loads(league_body)
        except Exception as exc:
            warnings.append(f"Bovada league fetch failed: {exc}")
            self._record_run(
                dry_run=dry_run,
                started_at=started_at,
                status="failed",
                fetched_events=0,
                fetched_markets=0,
                parsed_offers=0,
                parse_failures=1,
                warnings=warnings,
                metadata={"sport": sport, "url": league_url},
            )
            return ProviderProbeResult(enabled=True, status="failed", warnings=warnings, metadata={"sport": sport})

        league_events = _events_from_payload(league_payload)
        selected_events = league_events[:max_events]
        if store_raw and not dry_run:
            raw_refs[league_url] = _store_raw(league_url, status_code, headers, league_body, None)
            raw_responses_stored += 1

        offers: list[ParsedOffer] = []
        events_with_game_lines = 0
        events_with_player_props = 0
        matched_games: set[int] = set()
        matched_players: set[int] = set()

        for index, event in enumerate(selected_events):
            if index and settings.bovada_min_seconds_between_requests > 0:
                self._sleeper(settings.bovada_min_seconds_between_requests)
            detail_url = _event_url(settings.bovada_base_url, event)
            if not detail_url:
                warnings.append(f"Skipped Bovada event without detail link: {event.get('description') or event.get('id')}")
                continue
            try:
                status_code, detail_body, headers = self._fetcher(detail_url, settings.bovada_request_timeout_seconds)
                detail_payload = json.loads(detail_body)
            except Exception as exc:
                warnings.append(f"Bovada event fetch failed for {event.get('description') or event.get('id')}: {exc}")
                parse_failures += 1
                continue
            raw_ref_id = None
            if store_raw and not dry_run:
                raw_ref_id = _store_raw(detail_url, status_code, headers, detail_body, _iso_from_ms(event.get("lastModified")))
                raw_refs[detail_url] = raw_ref_id
                raw_responses_stored += 1
            for detail_event in _events_from_payload(detail_payload):
                groups = detail_event.get("displayGroups") or []
                fetched_markets += sum(len(group.get("markets") or []) for group in groups)
                if _has_game_lines(groups):
                    events_with_game_lines += 1
                parsed, failures = _parse_event(detail_event, raw_ref_id=raw_ref_id)
                parse_failures += failures
                if parsed:
                    events_with_player_props += 1
                offers.extend(parsed)
                matched_games.update(int(offer.game_id) for offer in parsed if offer.game_id)
                matched_players.update(int(offer.player_id) for offer in parsed if offer.player_id)

        major_markets = {offer.prop_type for offer in offers}
        metadata = {
            "sport": sport,
            "dry_run": dry_run,
            "detail_events_only": detail_events_only,
            "store_raw": store_raw,
            "max_events": max_events,
            "events_with_game_lines": events_with_game_lines,
            "events_with_player_props": events_with_player_props,
            "major_markets_covered": len(major_markets),
            "offers_by_market": _counts_by_key([offer.prop_type for offer in offers]),
            "matched_games": len(matched_games),
            "matched_players": len(matched_players),
            "raw_urls_stored": list(raw_refs.keys()),
        }
        status = "success" if offers else "no_coverage"
        if not offers:
            warnings.append("Bovada returned WNBA events but no safely parseable player prop offers.")
        if not dry_run:
            self._write_results(
                started_at=started_at,
                status=status,
                fetched_events=len(selected_events),
                fetched_markets=fetched_markets,
                offers=offers,
                parse_failures=parse_failures,
                warnings=warnings,
                metadata=metadata,
            )

        return ProviderProbeResult(
            enabled=True,
            status="dry_run" if dry_run else status,
            events_found=len(selected_events),
            markets_found=fetched_markets,
            offers_found=len(offers),
            raw_responses_stored=raw_responses_stored,
            warnings=warnings,
            metadata=metadata,
        )

    def _fetch_url(self, url: str, timeout: int) -> tuple[int, str, dict[str, str]]:
        # Identifies itself honestly rather than posing as a browser. This module
        # is off by default and probes at a couple of requests per minute; a host
        # that would rather not serve it should be able to tell what it is and
        # decline. The ESPN client in this repo makes the same argument in the
        # opposite direction - a spoofed string is a lie, and there it also got
        # blocked - and it would be incoherent to be honest with the league and
        # not with a sportsbook.
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "PropCommander/1.1 (+https://github.com/howlshot/Prop-Commander)"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read().decode("utf-8"), dict(response.headers.items())

    def _record_run(
        self,
        *,
        dry_run: bool,
        started_at: str,
        status: str,
        fetched_events: int,
        fetched_markets: int,
        parsed_offers: int,
        parse_failures: int,
        warnings: list[str],
        metadata: dict[str, Any],
    ) -> None:
        if dry_run:
            return
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO supplemental_source_runs(
                  source, provider, status, started_at, finished_at, fetched_events,
                  fetched_markets, parsed_offers, parse_failures, warnings_json, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.source_name,
                    PROVIDER,
                    status,
                    started_at,
                    datetime.now(timezone.utc).isoformat(),
                    fetched_events,
                    fetched_markets,
                    parsed_offers,
                    parse_failures,
                    json_dumps(warnings),
                    json_dumps(metadata),
                ),
            )

    def _write_results(
        self,
        *,
        started_at: str,
        status: str,
        fetched_events: int,
        fetched_markets: int,
        offers: list[ParsedOffer],
        parse_failures: int,
        warnings: list[str],
        metadata: dict[str, Any],
    ) -> None:
        with connect() as conn:
            run_id = int(
                conn.execute(
                """
                INSERT INTO supplemental_source_runs(
                  source, provider, status, started_at, finished_at, fetched_events,
                  fetched_markets, parsed_offers, parse_failures, warnings_json, metadata_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.source_name,
                    PROVIDER,
                    status,
                    started_at,
                    datetime.now(timezone.utc).isoformat(),
                    fetched_events,
                    fetched_markets,
                    len(offers),
                    parse_failures,
                    json_dumps(warnings),
                    json_dumps(metadata),
                ),
                ).lastrowid
            )
            for offer in offers:
                conn.execute(
                    """
                    INSERT INTO supplemental_prop_offers(
                      source, provider, sport, league, source_event_id, source_market_id,
                      source_selection_id, source_start_time, source_home_team, source_away_team,
                      game_id, player_id, player_name, team_name, opponent_name, prop_type,
                      market_label, line_value, over_price, under_price, bookmaker,
                      source_updated_at, confidence, parse_status, raw_ref_id, metadata_json,
                      supplemental_run_id,
                      updated_at
                    )
                    VALUES (?, ?, 'basketball', 'WNBA', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        self.source_name,
                        PROVIDER,
                        offer.source_event_id,
                        offer.source_market_id,
                        offer.source_selection_id,
                        offer.source_start_time,
                        offer.source_home_team,
                        offer.source_away_team,
                        offer.game_id,
                        offer.player_id,
                        offer.player_name,
                        offer.team_name,
                        offer.opponent_name,
                        offer.prop_type,
                        offer.market_label,
                        offer.line_value,
                        offer.over_price,
                        offer.under_price,
                        BOOKMAKER,
                        offer.source_updated_at,
                        offer.confidence,
                        offer.parse_status,
                        offer.metadata.get("raw_ref_id"),
                        json_dumps(offer.metadata),
                        run_id,
                    ),
                )


def _league_url(base_url: str) -> str:
    return f"{base_url}/services/sports/event/coupon/events/A/description/basketball/wnba?marketFilterId=def&preMatchOnly=true&eventsLimit=50&lang=en"


def _event_url(base_url: str, event: dict[str, Any]) -> str | None:
    link = event.get("link")
    if not link:
        return None
    return f"{base_url}/services/sports/event/coupon/events/A/description{link}?lang=en"


def _events_from_payload(payload: Any) -> list[dict[str, Any]]:
    root = payload[0] if isinstance(payload, list) and payload else payload
    if not isinstance(root, dict):
        return []
    return [event for event in root.get("events") or [] if isinstance(event, dict)]


def _parse_event(event: dict[str, Any], *, raw_ref_id: int | None) -> tuple[list[ParsedOffer], int]:
    source_event_id = str(event.get("id") or "")
    home_team, away_team = _event_teams(event)
    start_time = _iso_from_ms(event.get("startTime"))
    source_updated_at = _iso_from_ms(event.get("lastModified"))
    game_id = _match_game(home_team, away_team, start_time)
    offers: list[ParsedOffer] = []
    failures = 0
    for group in event.get("displayGroups") or []:
        for market in group.get("markets") or []:
            parsed = _parse_market(
                event=event,
                market=market,
                source_event_id=source_event_id,
                home_team=home_team,
                away_team=away_team,
                start_time=start_time,
                source_updated_at=source_updated_at,
                game_id=game_id,
                raw_ref_id=raw_ref_id,
            )
            if parsed:
                offers.append(parsed)
            elif _looks_like_supported_player_market(market):
                failures += 1
    return offers, failures


def _parse_market(
    *,
    event: dict[str, Any],
    market: dict[str, Any],
    source_event_id: str,
    home_team: str | None,
    away_team: str | None,
    start_time: str | None,
    source_updated_at: str | None,
    game_id: int | None,
    raw_ref_id: int | None,
) -> ParsedOffer | None:
    if str(market.get("status") or "").upper() != "O":
        return None
    description = str(market.get("description") or "")
    prop_type, player_name, team_name = _market_identity(description)
    if not prop_type or not player_name:
        return None
    outcomes = market.get("outcomes") or []
    over = _outcome(outcomes, "O")
    under = _outcome(outcomes, "U")
    if not over or not under:
        return None
    line = _float((over.get("price") or {}).get("handicap")) or _float((under.get("price") or {}).get("handicap"))
    if line is None:
        return None
    over_price = _int((over.get("price") or {}).get("american"))
    under_price = _int((under.get("price") or {}).get("american"))
    player_id, match_confidence = _match_player(player_name, team_name)
    source_selection_id = f"{over.get('id') or ''}:{under.get('id') or ''}".strip(":")
    opponent = _opponent(team_name, home_team, away_team)
    confidence = min(match_confidence, 0.95 if game_id else 0.65)
    return ParsedOffer(
        source_event_id=source_event_id,
        source_market_id=str(market.get("id") or ""),
        source_selection_id=source_selection_id,
        source_start_time=start_time,
        source_home_team=home_team,
        source_away_team=away_team,
        source_updated_at=source_updated_at,
        game_id=game_id,
        player_id=player_id,
        player_name=player_name,
        team_name=team_name,
        opponent_name=opponent,
        prop_type=prop_type,
        market_label=description,
        line_value=line,
        over_price=over_price,
        under_price=under_price,
        confidence=confidence,
        parse_status="parsed",
        metadata={
            "raw_ref_id": raw_ref_id,
            "event_description": event.get("description"),
            "description_key": market.get("descriptionKey"),
            "group_market_type_id": market.get("marketTypeId"),
            "team_abbreviation": _team_abbreviation(description),
            "match_confidence": match_confidence,
        },
    )


def _market_identity(description: str) -> tuple[str | None, str | None, str | None]:
    for prop_type, pattern in MARKET_PATTERNS:
        match = pattern.match(description)
        if not match:
            continue
        player = match.group("player").strip()
        abbr = match.group("team").strip().upper()
        return prop_type, player, TEAM_BY_ABBR.get(abbr, abbr)
    return None, None, None


def _team_abbreviation(description: str) -> str | None:
    match = re.search(r"\(([^)]+)\)\s*$", description)
    return match.group(1).strip().upper() if match else None


def _outcome(outcomes: list[dict[str, Any]], outcome_type: str) -> dict[str, Any] | None:
    for outcome in outcomes:
        if str(outcome.get("status") or "").upper() != "O":
            continue
        if str(outcome.get("type") or "").upper() == outcome_type:
            return outcome
        if str(outcome.get("description") or "").lower().startswith("over" if outcome_type == "O" else "under"):
            return outcome
    return None


def _event_teams(event: dict[str, Any]) -> tuple[str | None, str | None]:
    home = None
    away = None
    for competitor in event.get("competitors") or []:
        name = competitor.get("name") or competitor.get("shortName")
        if competitor.get("home"):
            home = name
        else:
            away = name
    return home, away


def _opponent(team_name: str | None, home_team: str | None, away_team: str | None) -> str | None:
    team_key = normalize_name(team_name)
    if team_key and normalize_name(home_team) == team_key:
        return away_team
    if team_key and normalize_name(away_team) == team_key:
        return home_team
    return None


def _match_game(home_team: str | None, away_team: str | None, start_time: str | None) -> int | None:
    if not home_team or not away_team:
        return None
    start_date = (start_time or "")[:10]
    home_key = normalize_name(home_team)
    away_key = normalize_name(away_team)
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, source, home_team, away_team, commence_time
            FROM games
            WHERE sport = 'WNBA'
              AND (? = '' OR substr(COALESCE(commence_time, ''), 1, 10) = ?)
            """,
            (start_date, start_date),
        ).fetchall()
    matches = [
        row
        for row in rows
        if normalize_name(row["home_team"]) == home_key and normalize_name(row["away_team"]) == away_key
    ]
    trusted_matches = [row for row in matches if row["source"] == "the_odds_api"]
    if len(trusted_matches) == 1:
        return int(trusted_matches[0]["id"])
    if len(matches) == 1:
        return int(matches[0]["id"])
    return None


def _match_player(player_name: str, team_name: str | None) -> tuple[int | None, float]:
    player_key = normalize_name(player_name)
    team_key = normalize_name(team_name)
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT p.id, p.name, t.name AS team_name
            FROM players p
            LEFT JOIN teams t ON t.id = p.team_id
            WHERE p.normalized_name = ? AND p.sport = 'WNBA'
            ORDER BY CASE WHEN t.normalized_name = ? THEN 0 WHEN p.team_id IS NULL THEN 1 ELSE 2 END, p.id
            """,
            (player_key, team_key),
        ).fetchall()
    if not rows:
        return None, 0.45
    exact_team = [row for row in rows if normalize_name(row["team_name"]) == team_key and team_key]
    if len(exact_team) == 1:
        return int(exact_team[0]["id"]), 0.92
    if len(rows) == 1:
        return int(rows[0]["id"]), 0.78
    return None, 0.4


def _has_game_lines(groups: list[dict[str, Any]]) -> bool:
    for group in groups:
        if group.get("description") != "Game Lines":
            continue
        names = {str(market.get("description") or "").lower() for market in group.get("markets") or []}
        if {"point spread", "total"} & names:
            return True
    return False


def _looks_like_supported_player_market(market: dict[str, Any]) -> bool:
    description = str(market.get("description") or "")
    return any(pattern.match(description) for _, pattern in MARKET_PATTERNS)


def _store_raw(url: str, status_code: int, headers: dict[str, str], body: str, source_updated_at: str | None) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO raw_api_responses(
              sync_run_id, source, endpoint, request_url_redacted, status_code,
              response_headers_json, quota_json, response_body, source_updated_at
            )
            VALUES (NULL, ?, ?, ?, ?, ?, '{}', ?, ?)
            """,
            (SOURCE, "bovada_public_json", url, status_code, json_dumps(headers), body, source_updated_at),
        )
        return int(cur.lastrowid)


def _iso_from_ms(value: Any) -> str | None:
    try:
        if value is None:
            return None
        return datetime.fromtimestamp(float(value) / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _int(value: Any) -> int | None:
    try:
        if value is None or value == "":
            return None
        return int(str(value).replace("+", ""))
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _counts_by_key(values: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return counts


def _loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback
