from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


# Memoized because connect() calls get_settings() on every one of the ~5,600
# database opens a single game's ingest performs, and each call re-read this
# file from disk. Only the file read is cached - get_settings() still consults
# os.environ every time, so tests that point PROP_COMMANDER_DB at a temp
# database keep working. Caching get_settings() itself instead would freeze the
# first test's database for the whole session (measured: 164 of 350 tests fail).
# Call load_dotenv.cache_clear() if a test ever needs the file re-read.
@lru_cache(maxsize=1)
def load_dotenv() -> None:
    for name in (".env.local", ".env"):
        path = ROOT / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def redact_url(url: str) -> str:
    marker = "apiKey="
    if marker not in url:
        return url
    before, after = url.split(marker, 1)
    suffix = ""
    if "&" in after:
        _, suffix = after.split("&", 1)
        suffix = "&" + suffix
    return f"{before}{marker}REDACTED{suffix}"


@dataclass(frozen=True)
class Settings:
    odds_api_key: str
    odds_api_base_url: str
    odds_api_sport_key: str
    odds_refresh_default_mode: str
    odds_include_h2h_default: bool
    odds_min_requests_remaining: int
    odds_allow_all_mode: bool
    odds_daily_credit_budget: int | None
    odds_excluded_bookmakers: tuple[str, ...]
    experimental_bovada_enabled: bool
    bovada_base_url: str
    bovada_request_timeout_seconds: int
    bovada_max_events_per_probe: int
    bovada_min_seconds_between_requests: float
    scheduler_enabled: bool
    scheduler_mode: str
    scheduler_timezone: str
    scheduler_run_on_startup: bool
    scheduler_min_odds_requests_remaining: int
    scheduler_daily_odds_request_budget: int | None
    scheduler_enable_bovada_captures: bool
    scheduler_enable_hermes_reviews: bool
    db_path: Path
    codex_bridge_url: str
    hermes_enabled: bool
    hermes_bin: str
    hermes_timeout_seconds: int
    hermes_toolsets: str
    hermes_max_prompt_chars: int
    hermes_require_json: bool
    hermes_schedule_max_games: int
    hermes_review_before_tip_minutes: int
    injury_report_url: str
    injury_source: str
    availability_default_policy: str
    context_freshness_minutes: int

    @property
    def has_odds_key(self) -> bool:
        return bool(self.odds_api_key)


def get_settings() -> Settings:
    load_dotenv()
    db_value = os.getenv("PROP_COMMANDER_DB", "data/app.db")
    db_path = Path(db_value)
    if not db_path.is_absolute():
        db_path = ROOT / db_path
    daily_budget = os.getenv("ODDS_DAILY_CREDIT_BUDGET")
    scheduler_budget = os.getenv("SCHEDULER_DAILY_ODDS_REQUEST_BUDGET")
    excluded_books = tuple(
        value.strip()
        for value in os.getenv("ODDS_EXCLUDED_BOOKMAKERS", "BetRivers").split(",")
        if value.strip()
    )
    return Settings(
        odds_api_key=os.getenv("ODDS_API_KEY", ""),
        odds_api_base_url=os.getenv("ODDS_API_BASE_URL", "https://api.the-odds-api.com").rstrip("/"),
        odds_api_sport_key=os.getenv("ODDS_API_SPORT_KEY", "basketball_wnba"),
        odds_refresh_default_mode=os.getenv("ODDS_REFRESH_DEFAULT_MODE", "core"),
        odds_include_h2h_default=os.getenv("ODDS_INCLUDE_H2H_DEFAULT", "false").lower() in {"1", "true", "yes", "on"},
        odds_min_requests_remaining=int(os.getenv("ODDS_MIN_REQUESTS_REMAINING", "50") or "50"),
        odds_allow_all_mode=os.getenv("ODDS_ALLOW_ALL_MODE", "false").lower() in {"1", "true", "yes", "on"},
        odds_daily_credit_budget=int(daily_budget) if daily_budget and daily_budget.isdigit() else None,
        odds_excluded_bookmakers=excluded_books,
        experimental_bovada_enabled=os.getenv("EXPERIMENTAL_BOVADA_ENABLED", "false").lower() in {"1", "true", "yes", "on"},
        bovada_base_url=os.getenv("BOVADA_BASE_URL", "https://www.bovada.lv").rstrip("/"),
        bovada_request_timeout_seconds=int(os.getenv("BOVADA_REQUEST_TIMEOUT_SECONDS", "15") or "15"),
        bovada_max_events_per_probe=int(os.getenv("BOVADA_MAX_EVENTS_PER_PROBE", "12") or "12"),
        bovada_min_seconds_between_requests=float(os.getenv("BOVADA_MIN_SECONDS_BETWEEN_REQUESTS", "2") or "2"),
        scheduler_enabled=os.getenv("SCHEDULER_ENABLED", "false").lower() in {"1", "true", "yes", "on"},
        scheduler_mode=os.getenv("SCHEDULER_MODE", "conservative"),
        scheduler_timezone=os.getenv("SCHEDULER_TIMEZONE", "America/Chicago"),
        scheduler_run_on_startup=os.getenv("SCHEDULER_RUN_ON_STARTUP", "false").lower() in {"1", "true", "yes", "on"},
        scheduler_min_odds_requests_remaining=int(os.getenv("SCHEDULER_MIN_ODDS_REQUESTS_REMAINING", "50") or "50"),
        scheduler_daily_odds_request_budget=int(scheduler_budget) if scheduler_budget and scheduler_budget.isdigit() else None,
        scheduler_enable_bovada_captures=os.getenv("SCHEDULER_ENABLE_BOVADA_CAPTURES", "false").lower() in {"1", "true", "yes", "on"},
        scheduler_enable_hermes_reviews=os.getenv("SCHEDULER_ENABLE_HERMES_REVIEWS", "false").lower() in {"1", "true", "yes", "on"},
        db_path=db_path,
        codex_bridge_url=os.getenv("CODEX_BRIDGE_URL", "http://127.0.0.1:8765").rstrip("/"),
        hermes_enabled=os.getenv("HERMES_ENABLED", "false").lower() in {"1", "true", "yes", "on"},
        hermes_bin=os.getenv("HERMES_BIN", str(Path.home() / ".local" / "bin" / "hermes")),
        hermes_timeout_seconds=int(os.getenv("HERMES_TIMEOUT_SECONDS", "180") or "180"),
        hermes_toolsets=os.getenv("HERMES_TOOLSETS", "web,browser"),
        hermes_max_prompt_chars=int(os.getenv("HERMES_MAX_PROMPT_CHARS", "24000") or "24000"),
        hermes_require_json=os.getenv("HERMES_REQUIRE_JSON", "true").lower() in {"1", "true", "yes", "on"},
        hermes_schedule_max_games=int(os.getenv("HERMES_SCHEDULE_MAX_GAMES", "6") or "6"),
        hermes_review_before_tip_minutes=int(os.getenv("HERMES_REVIEW_BEFORE_TIP_MINUTES", "90") or "90"),
        injury_report_url=os.getenv("WNBA_INJURY_REPORT_URL", "https://www.wnba.com/wnba-injury-report"),
        # ESPN by default: the official page renders client-side, so scraping it
        # returns a shell with no statuses in it.
        injury_source=os.getenv("INJURY_SOURCE", "espn").strip().lower(),
        availability_default_policy=os.getenv("AVAILABILITY_DEFAULT_POLICY", "assume_available_unless_listed"),
        context_freshness_minutes=int(os.getenv("CONTEXT_FRESHNESS_MINUTES", "180") or "180"),
    )
