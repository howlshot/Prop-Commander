from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

from .config import get_settings


class _ClosingConnection(sqlite3.Connection):
    """A connection that closes itself when its ``with`` block ends.

    sqlite3's own ``__exit__`` commits or rolls back but deliberately leaves the
    connection open, and refcounting cannot reclaim it: a Connection holds its
    prepared-statement cache as a ``functools._lru_cache_wrapper``, and that
    wrapper holds the Connection back. The cycle means only the garbage
    collector can ever close the file, so descriptors pile up at one per
    ``connect()`` until it happens to run. A single game's ingest makes ~5,600
    of those calls and peaks near 400 live connections; under launchd's
    256-descriptor limit the capture lost that race and died mid-ingest, after
    the odds had already been paid for.

    Committing before closing is the whole trick. ``close()`` on its own
    discards the open transaction, and almost every write here relies on
    sqlite3's implicit commit rather than an explicit one - closing first would
    silently drop nearly every write in the application.

    One caveat: ``with conn:`` used as a nested transaction block would close the
    connection on exit. Nothing does that today; call ``conn.commit()`` if you
    ever need one.
    """

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    settings = get_settings()
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        upgrade_schema(conn)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [row_to_dict(row) or {} for row in rows]


def json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _normalize_name(value: str | None) -> str:
    if not value:
        return ""
    text = unicodedata.normalize("NFKD", value)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = re.sub(r"['’`]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column(conn: sqlite3.Connection, table: str, definition: str) -> None:
    column = definition.split()[0]
    if column not in _table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")


def upgrade_schema(conn: sqlite3.Connection) -> None:
    """Apply additive v0.2 schema updates to existing SQLite databases."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          version TEXT PRIMARY KEY,
          applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    for definition in (
        "created_at TEXT",
        "normalized_name TEXT",
        "source TEXT",
        "source_id TEXT",
        "updated_at TEXT",
        "team_assignment_method TEXT",
        "team_assignment_team_id INTEGER",
        "team_assignment_team_name TEXT",
        "team_assignment_confidence REAL",
        "team_assignment_warnings_json TEXT NOT NULL DEFAULT '[]'",
        "team_assignment_updated_at TEXT",
        "position_name TEXT",
        "position_abbreviation TEXT",
    ):
        _add_column(conn, "players", definition)
    for row in conn.execute("SELECT id, name FROM players WHERE normalized_name IS NULL OR normalized_name = ''").fetchall():
        conn.execute("UPDATE players SET normalized_name = ? WHERE id = ?", (_normalize_name(row["name"]), row["id"]))

    for definition in (
        "abbreviation TEXT",
        "normalized_name TEXT",
        "source TEXT",
        "source_id TEXT",
        "updated_at TEXT",
    ):
        _add_column(conn, "teams", definition)
    for row in conn.execute("SELECT id, name FROM teams WHERE normalized_name IS NULL OR normalized_name = ''").fetchall():
        conn.execute("UPDATE teams SET normalized_name = ? WHERE id = ?", (_normalize_name(row["name"]), row["id"]))

    for definition in (
        "sport TEXT NOT NULL DEFAULT 'WNBA'",
        "commence_time TEXT",
        "home_team TEXT",
        "away_team TEXT",
        "created_at TEXT",
        "updated_at TEXT",
        "game_date TEXT",
        "home_team_id INTEGER",
        "away_team_id INTEGER",
        "home_score INTEGER",
        "away_score INTEGER",
        "final_score TEXT",
    ):
        _add_column(conn, "games", definition)

    for definition in (
        "canonical_id INTEGER",
        "source_name TEXT",
        "confidence REAL",
        "match_method TEXT",
        "verified INTEGER NOT NULL DEFAULT 0",
        "verified_by TEXT",
        "verified_at TEXT",
        "notes TEXT",
        "updated_at TEXT",
    ):
        _add_column(conn, "entity_id_map", definition)

    for definition in (
        "minutes REAL",
        "points INTEGER",
        "rebounds INTEGER",
        "offensive_rebounds INTEGER",
        "defensive_rebounds INTEGER",
        "assists INTEGER",
        "steals INTEGER",
        "blocks INTEGER",
        "turnovers INTEGER",
        "personal_fouls INTEGER",
        "field_goals_made INTEGER",
        "field_goals_attempted INTEGER",
        "three_pointers_made INTEGER",
        "three_pointers_attempted INTEGER",
        "free_throws_made INTEGER",
        "free_throws_attempted INTEGER",
        "plus_minus REAL",
        "started INTEGER",
        "source TEXT",
        "source_updated_at TEXT",
        "ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP",
        "source_game_id TEXT",
        "source_player_id TEXT",
        "team_id INTEGER",
        "opponent_team_id INTEGER",
        "game_date TEXT",
        "home_away TEXT",
        "updated_at TEXT",
    ):
        _add_column(conn, "player_game_logs", definition)

    for definition in (
        "sync_run_id INTEGER",
    ):
        _add_column(conn, "player_prop_snapshots", definition)

    for definition in (
        "requests_last INTEGER",
        "estimated_credits INTEGER",
        "market_mode TEXT",
        "market_count INTEGER",
        "event_count INTEGER",
        "actual_credits INTEGER NOT NULL DEFAULT 0",
        "quota_used_before INTEGER",
        "quota_used_after INTEGER",
        "quota_remaining_before INTEGER",
        "quota_remaining_after INTEGER",
        "untracked_quota_gap INTEGER NOT NULL DEFAULT 0",
        "refresh_fingerprint TEXT",
        "duplicate_of_sync_run_id INTEGER",
        # How many specific events this run was aimed at. Zero means a full-slate
        # refresh, which supersedes what came before it; non-zero means the run
        # only bought the games it named, so it adds to the board rather than
        # replacing it. Without this the board could not tell the two apart and
        # every per-game capture silently discarded the previous one.
        "targeted_event_count INTEGER NOT NULL DEFAULT 0",
    ):
        _add_column(conn, "source_sync_runs", definition)

    for definition in (
        "raw_response_id INTEGER",
        "sync_run_id INTEGER",
    ):
        _add_column(conn, "game_odds_snapshots", definition)

    for definition in (
        "projected_median REAL",
        "fair_line REAL",
        "created_at TEXT",
        "projected_minutes REAL",
        "season_rate REAL",
        "last5_rate REAL",
        "last10_rate REAL",
        "probability_more REAL",
        "probability_less REAL",
        "drivers_json TEXT NOT NULL DEFAULT '[]'",
        "risks_json TEXT NOT NULL DEFAULT '[]'",
        "missing_data_json TEXT NOT NULL DEFAULT '[]'",
        "evidence_json TEXT NOT NULL DEFAULT '{}'",
        "raw_probability_more REAL",
        "raw_probability_less REAL",
        "empirical_probability_more REAL",
        "empirical_probability_less REAL",
        "calibrated_probability_more REAL",
        "calibrated_probability_less REAL",
        "probability_calibration_profile_id INTEGER",
        "as_of_time TEXT",
        "feature_cutoff_time TEXT",
        "feature_set_version TEXT",
        "source_sync_run_id INTEGER",
        "context_snapshot_json TEXT NOT NULL DEFAULT '{}'",
    ):
        _add_column(conn, "prop_projections", definition)

    for definition in (
        "closing_line_value REAL",
        "created_at TEXT",
        "projection_error REAL",
    ):
        _add_column(conn, "graded_results", definition)

    for definition in (
        "sport TEXT NOT NULL DEFAULT 'basketball'",
        "league TEXT NOT NULL DEFAULT 'WNBA'",
        "game_id INTEGER",
        "player_id INTEGER",
        "player_name TEXT",
        "team TEXT",
        "opponent TEXT",
        "prop_type TEXT",
        "market_label TEXT",
        "group_key TEXT",
        "watched_side TEXT",
        "watched_bookmaker TEXT",
        "watched_line_value REAL",
        "watched_prop_snapshot_id INTEGER",
        "created_from_sync_run_id INTEGER",
        "created_from_projection_id INTEGER",
        "created_from_recommendation_id INTEGER",
        "created_from_readiness_status TEXT",
        "created_from_availability_status TEXT",
        "created_from_recommendation_label TEXT",
        "created_from_probability REAL",
        "created_from_confidence INTEGER",
        "created_from_projected_mean REAL",
        "created_from_over_price INTEGER",
        "created_from_under_price INTEGER",
        "created_from_conviction_score REAL",
        "created_from_conviction_label TEXT",
        "created_from_market_vs_model_edge REAL",
        "created_from_model_probability REAL",
        "created_from_market_probability REAL",
        "created_from_availability_source TEXT",
        "created_from_availability_freshness TEXT",
        "created_from_availability_policy_default INTEGER NOT NULL DEFAULT 0",
        "created_from_top_signals_json TEXT NOT NULL DEFAULT '[]'",
        "created_from_known_gaps_json TEXT NOT NULL DEFAULT '[]'",
        "created_from_context_review_status TEXT",
        "created_from_context_warning_count INTEGER NOT NULL DEFAULT 0",
        "created_from_context_warnings_json TEXT NOT NULL DEFAULT '[]'",
        "created_from_context_sources_json TEXT NOT NULL DEFAULT '[]'",
        "evaluation_sample INTEGER NOT NULL DEFAULT 0",
        "notes TEXT",
        "status TEXT NOT NULL DEFAULT 'active'",
        "updated_at TEXT",
        "archived_at TEXT",
    ):
        _add_column(conn, "watchlist_items", definition)

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS game_source_links (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          odds_game_id INTEGER NOT NULL UNIQUE,
          espn_game_id INTEGER NOT NULL,
          odds_source_game_id TEXT,
          espn_source_game_id TEXT,
          game_date TEXT,
          home_team_name TEXT,
          away_team_name TEXT,
          match_method TEXT NOT NULL,
          confidence REAL NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(odds_game_id) REFERENCES games(id),
          FOREIGN KEY(espn_game_id) REFERENCES games(id),
          UNIQUE(odds_game_id, espn_game_id)
        );

        CREATE TABLE IF NOT EXISTS closing_line_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          group_key TEXT NOT NULL,
          game_id INTEGER NOT NULL,
          player_id INTEGER NOT NULL,
          prop_type TEXT NOT NULL,
          bookmaker TEXT NOT NULL,
          closing_prop_snapshot_id INTEGER,
          closing_sync_run_id INTEGER,
          closing_line_value REAL,
          closing_over_price INTEGER,
          closing_under_price INTEGER,
          closing_source_updated_at TEXT,
          game_start_time TEXT,
          selection_method TEXT NOT NULL,
          unavailable_reason TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(game_id) REFERENCES games(id),
          FOREIGN KEY(player_id) REFERENCES players(id),
          FOREIGN KEY(closing_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(closing_sync_run_id) REFERENCES source_sync_runs(id),
          UNIQUE(game_id, player_id, prop_type, bookmaker)
        );

        CREATE TABLE IF NOT EXISTS grading_skips (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER,
          odds_game_id INTEGER,
          espn_game_id INTEGER,
          reason TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(odds_game_id) REFERENCES games(id),
          FOREIGN KEY(espn_game_id) REFERENCES games(id)
        );

        CREATE TABLE IF NOT EXISTS identity_overrides (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          entity_type TEXT NOT NULL DEFAULT 'player',
          prop_player_id INTEGER,
          prop_source TEXT,
          prop_source_id TEXT,
          prop_player_name TEXT,
          prop_team_name TEXT,
          stats_source TEXT NOT NULL DEFAULT 'espn',
          stats_source_id TEXT NOT NULL,
          stats_player_id INTEGER,
          stats_player_name TEXT,
          confidence REAL NOT NULL DEFAULT 1.0,
          verified_by TEXT,
          notes TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_player_id) REFERENCES players(id),
          FOREIGN KEY(stats_player_id) REFERENCES players(id)
        );

        CREATE TABLE IF NOT EXISTS injury_reports (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source TEXT NOT NULL,
          source_report_id TEXT,
          report_date TEXT,
          fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          raw_text TEXT,
          raw_payload_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS player_status_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          player_id INTEGER,
          source TEXT NOT NULL,
          source_player_name TEXT NOT NULL,
          team_id INTEGER,
          team_name TEXT,
          status TEXT NOT NULL,
          injury_description TEXT,
          report_date TEXT,
          game_id INTEGER,
          source_game_id TEXT,
          fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          freshness_status TEXT NOT NULL DEFAULT 'missing',
          confidence REAL NOT NULL DEFAULT 0.0,
          raw_payload_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(player_id) REFERENCES players(id),
          FOREIGN KEY(team_id) REFERENCES teams(id),
          FOREIGN KEY(game_id) REFERENCES games(id)
        );

        CREATE TABLE IF NOT EXISTS availability_notes (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          player_id INTEGER,
          game_id INTEGER,
          note_type TEXT NOT NULL,
          note TEXT NOT NULL,
          severity TEXT NOT NULL DEFAULT 'info',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(player_id) REFERENCES players(id),
          FOREIGN KEY(game_id) REFERENCES games(id)
        );

        CREATE TABLE IF NOT EXISTS watchlist_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          watchlist_item_id INTEGER NOT NULL,
          event_type TEXT NOT NULL,
          event_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          sync_run_id INTEGER,
          prop_snapshot_id INTEGER,
          message TEXT NOT NULL,
          old_value TEXT,
          new_value TEXT,
          severity TEXT NOT NULL DEFAULT 'info',
          payload_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(watchlist_item_id) REFERENCES watchlist_items(id),
          FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id),
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          UNIQUE(watchlist_item_id, event_type, sync_run_id, old_value, new_value)
        );

        CREATE TABLE IF NOT EXISTS watchlist_offer_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          watchlist_item_id INTEGER NOT NULL,
          prop_snapshot_id INTEGER,
          sync_run_id INTEGER,
          bookmaker TEXT,
          line_value REAL,
          over_price INTEGER,
          under_price INTEGER,
          recommendation TEXT,
          recommended_side TEXT,
          probability REAL,
          confidence INTEGER,
          readiness_status TEXT,
          actionable INTEGER NOT NULL DEFAULT 0,
          source_updated_at TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(watchlist_item_id) REFERENCES watchlist_items(id),
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id),
          UNIQUE(watchlist_item_id, prop_snapshot_id, sync_run_id)
        );

        CREATE TABLE IF NOT EXISTS supplemental_source_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source TEXT NOT NULL,
          provider TEXT NOT NULL,
          status TEXT NOT NULL,
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT,
          fetched_events INTEGER NOT NULL DEFAULT 0,
          fetched_markets INTEGER NOT NULL DEFAULT 0,
          parsed_offers INTEGER NOT NULL DEFAULT 0,
          parse_failures INTEGER NOT NULL DEFAULT 0,
          warnings_json TEXT NOT NULL DEFAULT '[]',
          metadata_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS supplemental_prop_offers (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source TEXT NOT NULL,
          provider TEXT NOT NULL,
          sport TEXT NOT NULL DEFAULT 'basketball',
          league TEXT NOT NULL DEFAULT 'WNBA',
          source_event_id TEXT,
          source_market_id TEXT,
          source_selection_id TEXT,
          source_start_time TEXT,
          source_home_team TEXT,
          source_away_team TEXT,
          game_id INTEGER,
          player_id INTEGER,
          player_name TEXT,
          team_name TEXT,
          opponent_name TEXT,
          prop_type TEXT,
          market_label TEXT,
          line_value REAL,
          over_price INTEGER,
          under_price INTEGER,
          bookmaker TEXT,
          source_updated_at TEXT,
          fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          confidence REAL NOT NULL DEFAULT 0.0,
          parse_status TEXT NOT NULL DEFAULT 'parsed',
          raw_ref_id INTEGER,
          metadata_json TEXT NOT NULL DEFAULT '{}',
          promoted_to_prop_snapshot_id INTEGER,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(game_id) REFERENCES games(id),
          FOREIGN KEY(player_id) REFERENCES players(id),
          FOREIGN KEY(raw_ref_id) REFERENCES raw_api_responses(id),
          FOREIGN KEY(promoted_to_prop_snapshot_id) REFERENCES player_prop_snapshots(id)
        );

        CREATE TABLE IF NOT EXISTS source_coverage_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source TEXT NOT NULL,
          provider TEXT NOT NULL,
          cadence_slot TEXT NOT NULL DEFAULT 'manual',
          supplemental_run_id INTEGER,
          events_found INTEGER NOT NULL DEFAULT 0,
          prop_events_found INTEGER NOT NULL DEFAULT 0,
          offers_found INTEGER NOT NULL DEFAULT 0,
          matched_games INTEGER NOT NULL DEFAULT 0,
          matched_players INTEGER NOT NULL DEFAULT 0,
          game_overlap INTEGER NOT NULL DEFAULT 0,
          player_overlap INTEGER NOT NULL DEFAULT 0,
          market_overlap INTEGER NOT NULL DEFAULT 0,
          offer_overlap INTEGER NOT NULL DEFAULT 0,
          parse_failures INTEGER NOT NULL DEFAULT 0,
          markets_covered_json TEXT NOT NULL DEFAULT '{}',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          dry_run INTEGER NOT NULL DEFAULT 0,
          notes TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(supplemental_run_id) REFERENCES supplemental_source_runs(id)
        );

        CREATE TABLE IF NOT EXISTS scheduler_jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          job_name TEXT NOT NULL UNIQUE,
          label TEXT NOT NULL,
          description TEXT,
          enabled INTEGER NOT NULL DEFAULT 0,
          schedule_type TEXT NOT NULL DEFAULT 'manual',
          interval_minutes INTEGER,
          cron_expression TEXT,
          run_window_start TEXT,
          run_window_end TEXT,
          timezone TEXT NOT NULL DEFAULT 'America/Chicago',
          sport TEXT NOT NULL DEFAULT 'basketball',
          league TEXT NOT NULL DEFAULT 'WNBA',
          config_json TEXT NOT NULL DEFAULT '{}',
          last_run_at TEXT,
          next_run_at TEXT,
          last_status TEXT,
          last_error TEXT,
          last_warnings_json TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS scheduler_job_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          job_name TEXT NOT NULL,
          trigger_type TEXT NOT NULL DEFAULT 'manual',
          status TEXT NOT NULL,
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT,
          duration_ms INTEGER,
          summary_json TEXT NOT NULL DEFAULT '{}',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          error_message TEXT,
          quota_used INTEGER,
          quota_remaining INTEGER,
          dry_run INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS scheduler_locks (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          lock_name TEXT NOT NULL UNIQUE,
          acquired_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          expires_at TEXT NOT NULL,
          owner TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS notifications (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          level TEXT NOT NULL,
          category TEXT NOT NULL,
          title TEXT NOT NULL,
          message TEXT NOT NULL,
          source TEXT,
          related_job_run_id INTEGER,
          related_entity_type TEXT,
          related_entity_id INTEGER,
          action_label TEXT,
          action_href TEXT,
          read_at TEXT,
          dismissed_at TEXT,
          dedupe_key TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(related_job_run_id) REFERENCES scheduler_job_runs(id)
        );

        CREATE TABLE IF NOT EXISTS prop_conviction_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL,
          projection_id INTEGER,
          recommendation_id INTEGER,
          model_version TEXT,
          market_implied_probability REAL,
          model_probability REAL,
          probability_edge REAL,
          line_edge REAL,
          edge_score REAL,
          data_quality_score REAL,
          corroboration_score REAL,
          market_movement_score REAL,
          conviction_score REAL,
          conviction_label TEXT,
          model_side TEXT,
          readiness_status TEXT,
          availability_status TEXT,
          availability_source TEXT,
          availability_freshness TEXT,
          availability_policy_default INTEGER NOT NULL DEFAULT 0,
          caps_json TEXT NOT NULL DEFAULT '[]',
          signals_json TEXT NOT NULL DEFAULT '[]',
          known_gaps_json TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(projection_id) REFERENCES prop_projections(id),
          FOREIGN KEY(recommendation_id) REFERENCES recommendations(id)
        );

        CREATE TABLE IF NOT EXISTS calibration_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL,
          projection_id INTEGER,
          recommendation_id INTEGER,
          original_label TEXT,
          calibrated_label TEXT,
          original_confidence INTEGER,
          calibrated_confidence INTEGER,
          cap_reasons_json TEXT NOT NULL DEFAULT '[]',
          threshold_reason TEXT,
          payload_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(projection_id) REFERENCES prop_projections(id),
          FOREIGN KEY(recommendation_id) REFERENCES recommendations(id)
        );

        CREATE TABLE IF NOT EXISTS prediction_decisions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL UNIQUE,
          projection_id INTEGER NOT NULL,
          recommendation_id INTEGER NOT NULL,
          decision_key TEXT,
          model_version TEXT NOT NULL,
          decision_time TEXT NOT NULL,
          source TEXT,
          source_trust TEXT,
          source_sync_run_id INTEGER,
          raw_label TEXT,
          raw_side TEXT,
          raw_confidence INTEGER,
          label TEXT NOT NULL,
          side TEXT NOT NULL,
          confidence INTEGER NOT NULL,
          probability_more REAL,
          probability_less REAL,
          market_probability_more REAL,
          market_probability_less REAL,
          model_market_edge REAL,
          positive_market_edge INTEGER NOT NULL DEFAULT 0,
          calibration_json TEXT NOT NULL DEFAULT '{}',
          context_snapshot_json TEXT NOT NULL DEFAULT '{}',
          decision_snapshot_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(projection_id) REFERENCES prop_projections(id),
          FOREIGN KEY(recommendation_id) REFERENCES recommendations(id)
        );

        CREATE TABLE IF NOT EXISTS probability_calibration_profiles (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          model_version TEXT NOT NULL,
          scope_key TEXT NOT NULL,
          market_family TEXT,
          side TEXT,
          sample_count INTEGER NOT NULL DEFAULT 0,
          game_date_count INTEGER NOT NULL DEFAULT 0,
          knots_json TEXT NOT NULL DEFAULT '[]',
          summary_json TEXT NOT NULL DEFAULT '{}',
          trained_through TEXT,
          active INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS shadow_projection_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL,
          model_version TEXT NOT NULL,
          projected_mean REAL NOT NULL,
          probability_more REAL,
          probability_less REAL,
          confidence INTEGER,
          label TEXT,
          side TEXT,
          evidence_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
        );

        CREATE TABLE IF NOT EXISTS model_evaluation_samples (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          policy TEXT NOT NULL DEFAULT 't60',
          sample_mode TEXT NOT NULL,
          game_id INTEGER NOT NULL,
          player_id INTEGER NOT NULL,
          prop_type TEXT NOT NULL,
          model_version TEXT NOT NULL,
          prop_snapshot_id INTEGER NOT NULL,
          projection_id INTEGER,
          recommendation_id INTEGER,
          game_date TEXT,
          target_time TEXT NOT NULL,
          decision_time TEXT NOT NULL,
          as_of_time TEXT NOT NULL,
          distance_seconds INTEGER NOT NULL,
          selection_method TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(policy, sample_mode, game_id, player_id, prop_type, model_version),
          FOREIGN KEY(game_id) REFERENCES games(id),
          FOREIGN KEY(player_id) REFERENCES players(id),
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(projection_id) REFERENCES prop_projections(id),
          FOREIGN KEY(recommendation_id) REFERENCES recommendations(id)
        );

        CREATE TABLE IF NOT EXISTS context_refresh_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          status TEXT NOT NULL,
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT,
          game_ids_json TEXT NOT NULL DEFAULT '[]',
          include_ai INTEGER NOT NULL DEFAULT 0,
          dry_run INTEGER NOT NULL DEFAULT 0,
          games_checked INTEGER NOT NULL DEFAULT 0,
          players_checked INTEGER NOT NULL DEFAULT 0,
          affected_props INTEGER NOT NULL DEFAULT 0,
          ai_status TEXT,
          warnings_json TEXT NOT NULL DEFAULT '[]',
          metadata_json TEXT NOT NULL DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS context_player_updates (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          context_run_id INTEGER NOT NULL,
          game_id INTEGER,
          player_id INTEGER,
          player_name TEXT,
          team_name TEXT,
          status TEXT,
          freshness_status TEXT,
          source TEXT,
          policy_default INTEGER NOT NULL DEFAULT 0,
          unavailable INTEGER NOT NULL DEFAULT 0,
          role_context_json TEXT NOT NULL DEFAULT '{}',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(context_run_id) REFERENCES context_refresh_runs(id),
          FOREIGN KEY(game_id) REFERENCES games(id),
          FOREIGN KEY(player_id) REFERENCES players(id)
        );

        CREATE TABLE IF NOT EXISTS context_prop_impacts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          context_run_id INTEGER NOT NULL,
          prop_snapshot_id INTEGER,
          game_id INTEGER,
          player_id INTEGER,
          player_name TEXT,
          prop_type TEXT,
          impact_type TEXT NOT NULL,
          severity TEXT NOT NULL DEFAULT 'info',
          message TEXT NOT NULL,
          metadata_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(context_run_id) REFERENCES context_refresh_runs(id),
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(game_id) REFERENCES games(id),
          FOREIGN KEY(player_id) REFERENCES players(id)
        );

        CREATE TABLE IF NOT EXISTS hermes_edge_analyses (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL,
          group_id TEXT,
          watchlist_item_id INTEGER,
          prompt_version TEXT NOT NULL,
          inputs_hash TEXT NOT NULL,
          status TEXT NOT NULL,
          verdict TEXT,
          confidence TEXT,
          recommended_action TEXT,
          sources_checked_json TEXT NOT NULL DEFAULT '[]',
          supporting_context_json TEXT NOT NULL DEFAULT '[]',
          risk_context_json TEXT NOT NULL DEFAULT '[]',
          what_would_change_json TEXT NOT NULL DEFAULT '[]',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          raw_output_json TEXT NOT NULL DEFAULT '{}',
          error_message TEXT,
          cached_from_analysis_id INTEGER,
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT,
          duration_ms INTEGER,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(watchlist_item_id) REFERENCES watchlist_items(id),
          FOREIGN KEY(cached_from_analysis_id) REFERENCES hermes_edge_analyses(id)
        );

        CREATE INDEX IF NOT EXISTS idx_hermes_edge_analyses_prop
          ON hermes_edge_analyses(prop_snapshot_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_hermes_edge_analyses_inputs
          ON hermes_edge_analyses(inputs_hash, status, created_at DESC);

        CREATE TABLE IF NOT EXISTS operator_step_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          step TEXT NOT NULL,
          status TEXT NOT NULL,
          dry_run INTEGER NOT NULL DEFAULT 0,
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT,
          duration_ms INTEGER,
          summary_json TEXT NOT NULL DEFAULT '{}',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          error_message TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS projection_context_adjustment_profiles (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          model_version TEXT NOT NULL,
          factor TEXT NOT NULL,
          segment TEXT NOT NULL,
          market_family TEXT NOT NULL,
          sample_count INTEGER NOT NULL DEFAULT 0,
          game_date_count INTEGER NOT NULL DEFAULT 0,
          residual_mean REAL NOT NULL DEFAULT 0,
          shrinkage REAL NOT NULL DEFAULT 0,
          adjustment_percent REAL NOT NULL DEFAULT 0,
          active INTEGER NOT NULL DEFAULT 0,
          trained_through TEXT,
          summary_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_projection_context_profiles_lookup
          ON projection_context_adjustment_profiles(model_version, factor, segment, market_family, active, id);
        """
    )

    for definition in (
        "readiness_status TEXT",
        "availability_status TEXT",
        "availability_source TEXT",
        "availability_freshness TEXT",
        "availability_policy_default INTEGER NOT NULL DEFAULT 0",
    ):
        _add_column(conn, "prop_conviction_snapshots", definition)

    for definition in (
        "metadata_json TEXT NOT NULL DEFAULT '{}'",
    ):
        _add_column(conn, "supplemental_source_runs", definition)

    for definition in (
        "training_run_id INTEGER",
        "projected_median REAL",
        "lower_bound REAL",
        "upper_bound REAL",
        "probability_push REAL NOT NULL DEFAULT 0",
        "market_probability_more REAL",
        "market_probability_less REAL",
        "model_market_edge REAL",
        "distribution_json TEXT NOT NULL DEFAULT '{}'",
        "feature_snapshot_json TEXT NOT NULL DEFAULT '{}'",
        "as_of_time TEXT",
        "feature_set_version TEXT",
    ):
        _add_column(conn, "shadow_projection_snapshots", definition)

    for definition in (
        "eligibility_status TEXT NOT NULL DEFAULT 'early_pregame'",
        "pregame_eligible INTEGER NOT NULL DEFAULT 1",
        "t60_qualified INTEGER NOT NULL DEFAULT 0",
        "post_tip_seconds INTEGER",
        "minutes_to_tip REAL",
        "source_sync_run_id INTEGER",
        "context_run_id INTEGER",
        "context_review_status TEXT",
        "availability_status TEXT",
        "availability_source TEXT",
        "availability_freshness TEXT",
        "availability_policy_default INTEGER NOT NULL DEFAULT 0",
        "hermes_reviewed INTEGER NOT NULL DEFAULT 0",
        "bookmaker_count INTEGER NOT NULL DEFAULT 0",
        "offer_count INTEGER NOT NULL DEFAULT 0",
        "game_context_snapshot_json TEXT NOT NULL DEFAULT '{}'",
        "capture_metadata_json TEXT NOT NULL DEFAULT '{}'",
        "prediction_decision_id INTEGER",
        "decision_snapshot_json TEXT NOT NULL DEFAULT '{}'",
        "market_consensus_snapshot_id INTEGER",
        "evaluation_source_category TEXT NOT NULL DEFAULT 'retrospective'",
        "source_trust TEXT NOT NULL DEFAULT 'unknown'",
        "learning_eligible INTEGER NOT NULL DEFAULT 0",
        "cluster_family TEXT",
        "cluster_primary INTEGER NOT NULL DEFAULT 0",
        "cluster_primary_frozen_at TEXT",
        "selection_snapshot_json TEXT NOT NULL DEFAULT '{}'",
    ):
        _add_column(conn, "model_evaluation_samples", definition)
    conn.execute(
        """
        UPDATE model_evaluation_samples
        SET source_trust=CASE
              WHEN (SELECT source FROM player_prop_snapshots WHERE id=model_evaluation_samples.prop_snapshot_id)='the_odds_api'
                THEN 'primary'
              WHEN (SELECT source FROM player_prop_snapshots WHERE id=model_evaluation_samples.prop_snapshot_id)='bovada_experimental'
                THEN 'experimental'
              ELSE 'unknown'
            END,
            evaluation_source_category=CASE
              WHEN (SELECT source FROM player_prop_snapshots WHERE id=model_evaluation_samples.prop_snapshot_id)='bovada_experimental'
                THEN 'experimental_bovada_observational'
              WHEN sample_mode<>'prospective' THEN 'retrospective'
              WHEN eligibility_status='t60_qualified'
                AND (SELECT source FROM player_prop_snapshots WHERE id=model_evaluation_samples.prop_snapshot_id)='the_odds_api'
                THEN 'trusted_prospective_t60'
              WHEN eligibility_status='early_pregame'
                AND (SELECT source FROM player_prop_snapshots WHERE id=model_evaluation_samples.prop_snapshot_id)='the_odds_api'
                THEN 'trusted_early_pregame'
              WHEN eligibility_status='post_tip_ineligible' THEN 'posttip'
              ELSE 'missing_time'
            END
        WHERE learning_eligible=0
        """
    )

    for definition in (
        "decision_key TEXT",
        "source TEXT",
        "source_trust TEXT",
        "source_sync_run_id INTEGER",
    ):
        _add_column(conn, "prediction_decisions", definition)

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS prediction_decisions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL UNIQUE,
          projection_id INTEGER NOT NULL,
          recommendation_id INTEGER NOT NULL,
          decision_key TEXT,
          model_version TEXT NOT NULL,
          decision_time TEXT NOT NULL,
          source TEXT,
          source_trust TEXT,
          source_sync_run_id INTEGER,
          raw_label TEXT,
          raw_side TEXT,
          raw_confidence INTEGER,
          label TEXT NOT NULL,
          side TEXT NOT NULL,
          confidence INTEGER NOT NULL,
          probability_more REAL,
          probability_less REAL,
          market_probability_more REAL,
          market_probability_less REAL,
          model_market_edge REAL,
          positive_market_edge INTEGER NOT NULL DEFAULT 0,
          calibration_json TEXT NOT NULL DEFAULT '{}',
          context_snapshot_json TEXT NOT NULL DEFAULT '{}',
          decision_snapshot_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(projection_id) REFERENCES prop_projections(id),
          FOREIGN KEY(recommendation_id) REFERENCES recommendations(id)
        );
        CREATE INDEX IF NOT EXISTS idx_prediction_decisions_projection
          ON prediction_decisions(projection_id, recommendation_id);
        CREATE INDEX IF NOT EXISTS idx_prediction_decisions_time
          ON prediction_decisions(decision_time, model_version);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_prediction_decisions_key
          ON prediction_decisions(decision_key) WHERE decision_key IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_model_evaluation_learning
          ON model_evaluation_samples(
            learning_eligible, evaluation_source_category, cluster_primary, game_date
          );
        """
    )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS market_consensus_snapshots (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          prop_snapshot_id INTEGER NOT NULL UNIQUE,
          game_id INTEGER NOT NULL,
          player_id INTEGER NOT NULL,
          prop_type TEXT NOT NULL,
          source_sync_run_id INTEGER,
          as_of_time TEXT,
          main_prop_snapshot_id INTEGER,
          main_bookmaker TEXT,
          main_line REAL,
          main_over_price INTEGER,
          main_under_price INTEGER,
          median_line REAL,
          min_line REAL,
          max_line REAL,
          line_dispersion REAL,
          distinct_line_count INTEGER NOT NULL DEFAULT 0,
          bookmaker_count INTEGER NOT NULL DEFAULT 0,
          offer_count INTEGER NOT NULL DEFAULT 0,
          same_line_book_count INTEGER NOT NULL DEFAULT 0,
          consensus_probability_more REAL,
          consensus_probability_less REAL,
          best_more_prop_snapshot_id INTEGER,
          best_more_bookmaker TEXT,
          best_more_line REAL,
          best_more_price INTEGER,
          best_less_prop_snapshot_id INTEGER,
          best_less_bookmaker TEXT,
          best_less_line REAL,
          best_less_price INTEGER,
          excluded_bookmakers_json TEXT NOT NULL DEFAULT '[]',
          evidence_json TEXT NOT NULL DEFAULT '{}',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(game_id) REFERENCES games(id),
          FOREIGN KEY(player_id) REFERENCES players(id),
          FOREIGN KEY(source_sync_run_id) REFERENCES source_sync_runs(id),
          FOREIGN KEY(main_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(best_more_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
          FOREIGN KEY(best_less_prop_snapshot_id) REFERENCES player_prop_snapshots(id)
        );
        CREATE INDEX IF NOT EXISTS idx_market_consensus_group
          ON market_consensus_snapshots(game_id, player_id, prop_type, source_sync_run_id);
        CREATE INDEX IF NOT EXISTS idx_market_consensus_as_of
          ON market_consensus_snapshots(as_of_time);
        """
    )

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS model_training_runs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          model_version TEXT NOT NULL,
          feature_set_version TEXT NOT NULL,
          status TEXT NOT NULL,
          random_seed INTEGER NOT NULL,
          trained_through TEXT,
          row_count INTEGER NOT NULL DEFAULT 0,
          game_date_count INTEGER NOT NULL DEFAULT 0,
          heldout_game_date_count INTEGER NOT NULL DEFAULT 0,
          feature_schema_hash TEXT NOT NULL,
          artifact_path TEXT,
          artifact_sha256 TEXT,
          metrics_json TEXT NOT NULL DEFAULT '{}',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          finished_at TEXT,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS model_activation_state (
          model_version TEXT PRIMARY KEY,
          training_run_id INTEGER,
          active INTEGER NOT NULL DEFAULT 0,
          eligibility_json TEXT NOT NULL DEFAULT '{}',
          activated_at TEXT,
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          FOREIGN KEY(training_run_id) REFERENCES model_training_runs(id)
        );
        CREATE INDEX IF NOT EXISTS idx_model_training_runs_version
          ON model_training_runs(model_version, created_at DESC);
        """
    )

    for definition in (
        "source_start_time TEXT",
        "source_home_team TEXT",
        "source_away_team TEXT",
        "metadata_json TEXT NOT NULL DEFAULT '{}'",
        "supplemental_run_id INTEGER",
    ):
        _add_column(conn, "supplemental_prop_offers", definition)

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS board_source_activations (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          source TEXT NOT NULL,
          source_sync_run_id INTEGER NOT NULL,
          supplemental_run_id INTEGER,
          status TEXT NOT NULL DEFAULT 'active',
          trust_level TEXT NOT NULL DEFAULT 'experimental',
          provisional INTEGER NOT NULL DEFAULT 1,
          learning_eligible INTEGER NOT NULL DEFAULT 0,
          activated_by TEXT,
          activated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          deactivated_at TEXT,
          expires_at TEXT,
          metadata_json TEXT NOT NULL DEFAULT '{}',
          warnings_json TEXT NOT NULL DEFAULT '[]',
          FOREIGN KEY(source_sync_run_id) REFERENCES source_sync_runs(id),
          FOREIGN KEY(supplemental_run_id) REFERENCES supplemental_source_runs(id)
        );
        CREATE INDEX IF NOT EXISTS idx_board_source_activations_status
          ON board_source_activations(status, activated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_board_source_activations_run
          ON board_source_activations(source_sync_run_id, supplemental_run_id);
        CREATE INDEX IF NOT EXISTS idx_supplemental_offers_run
          ON supplemental_prop_offers(supplemental_run_id, source, fetched_at);
        """
    )

    for definition in (
        "active INTEGER NOT NULL DEFAULT 1",
        "deleted_at TEXT",
    ):
        _add_column(conn, "identity_overrides", definition)

    for definition in (
        "notes TEXT",
        "linked_by TEXT",
        "manual INTEGER NOT NULL DEFAULT 0",
        "deleted_at TEXT",
    ):
        _add_column(conn, "game_source_links", definition)

    for definition in (
        "expires_at TEXT",
        "expired_at TEXT",
        "note TEXT",
        "status_scope TEXT",
    ):
        _add_column(conn, "player_status_snapshots", definition)

    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_player_game_logs_player_date ON player_game_logs(player_id, game_date);
        CREATE INDEX IF NOT EXISTS idx_player_game_logs_game ON player_game_logs(game_id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_player_game_logs_source_player_game ON player_game_logs(source, source_game_id, source_player_id);
        CREATE INDEX IF NOT EXISTS idx_entity_id_map_source ON entity_id_map(entity_type, source, source_id);
        CREATE INDEX IF NOT EXISTS idx_entity_id_map_source_name ON entity_id_map(entity_type, source_name);
        CREATE INDEX IF NOT EXISTS idx_players_normalized_name ON players(normalized_name);
        CREATE INDEX IF NOT EXISTS idx_teams_source ON teams(source, source_id);
        CREATE INDEX IF NOT EXISTS idx_player_prop_snapshots_sync_run ON player_prop_snapshots(sync_run_id);
        CREATE INDEX IF NOT EXISTS idx_game_odds_snapshots_game_market ON game_odds_snapshots(game_id, market_key);
        CREATE INDEX IF NOT EXISTS idx_game_odds_snapshots_sync_run ON game_odds_snapshots(sync_run_id);
        CREATE INDEX IF NOT EXISTS idx_game_source_links_odds ON game_source_links(odds_game_id);
        CREATE INDEX IF NOT EXISTS idx_game_source_links_espn ON game_source_links(espn_game_id);
        CREATE INDEX IF NOT EXISTS idx_identity_overrides_prop_player ON identity_overrides(prop_player_id);
        CREATE INDEX IF NOT EXISTS idx_identity_overrides_stats_source ON identity_overrides(stats_source, stats_source_id);
        CREATE INDEX IF NOT EXISTS idx_identity_overrides_active ON identity_overrides(active, prop_player_id);
        CREATE INDEX IF NOT EXISTS idx_player_status_snapshots_player ON player_status_snapshots(player_id, report_date);
        CREATE INDEX IF NOT EXISTS idx_player_status_snapshots_game ON player_status_snapshots(game_id);
        CREATE INDEX IF NOT EXISTS idx_player_status_snapshots_expiry ON player_status_snapshots(expires_at, expired_at);
        CREATE INDEX IF NOT EXISTS idx_injury_reports_source_date ON injury_reports(source, report_date);
        CREATE INDEX IF NOT EXISTS idx_watchlist_items_status ON watchlist_items(status, group_key, watched_side, watched_bookmaker);
        CREATE INDEX IF NOT EXISTS idx_watchlist_events_item_time ON watchlist_events(watchlist_item_id, event_time);
        CREATE INDEX IF NOT EXISTS idx_watchlist_offer_snapshots_item ON watchlist_offer_snapshots(watchlist_item_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_closing_line_snapshots_group ON closing_line_snapshots(game_id, player_id, prop_type, bookmaker);
        CREATE INDEX IF NOT EXISTS idx_closing_line_snapshots_snapshot ON closing_line_snapshots(closing_prop_snapshot_id);
        CREATE INDEX IF NOT EXISTS idx_supplemental_runs_source ON supplemental_source_runs(source, provider, started_at);
        CREATE INDEX IF NOT EXISTS idx_supplemental_offers_source ON supplemental_prop_offers(source, provider, fetched_at);
        CREATE INDEX IF NOT EXISTS idx_supplemental_offers_match ON supplemental_prop_offers(game_id, player_id, prop_type);
        CREATE INDEX IF NOT EXISTS idx_source_coverage_snapshots_source ON source_coverage_snapshots(source, provider, created_at);
        CREATE INDEX IF NOT EXISTS idx_source_coverage_snapshots_slot ON source_coverage_snapshots(cadence_slot, created_at);
        CREATE INDEX IF NOT EXISTS idx_scheduler_jobs_name ON scheduler_jobs(job_name);
        CREATE INDEX IF NOT EXISTS idx_scheduler_job_runs_job_time ON scheduler_job_runs(job_name, started_at);
        CREATE INDEX IF NOT EXISTS idx_scheduler_job_runs_status ON scheduler_job_runs(status, started_at);
        CREATE INDEX IF NOT EXISTS idx_scheduler_locks_expiry ON scheduler_locks(expires_at);
        CREATE INDEX IF NOT EXISTS idx_notifications_visible ON notifications(dismissed_at, created_at);
        CREATE INDEX IF NOT EXISTS idx_notifications_unread ON notifications(read_at, dismissed_at);
        CREATE INDEX IF NOT EXISTS idx_notifications_dedupe ON notifications(dedupe_key, created_at);
        CREATE INDEX IF NOT EXISTS idx_prop_conviction_snapshots_prop ON prop_conviction_snapshots(prop_snapshot_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_prop_conviction_snapshots_label ON prop_conviction_snapshots(conviction_label, created_at);
        CREATE INDEX IF NOT EXISTS idx_probability_calibration_profiles_scope ON probability_calibration_profiles(model_version, scope_key, active, created_at);
        CREATE INDEX IF NOT EXISTS idx_shadow_projection_snapshots_prop ON shadow_projection_snapshots(prop_snapshot_id, model_version, created_at);
        CREATE INDEX IF NOT EXISTS idx_context_refresh_runs_started ON context_refresh_runs(started_at);
        CREATE INDEX IF NOT EXISTS idx_context_player_updates_run ON context_player_updates(context_run_id, game_id, player_id);
        CREATE INDEX IF NOT EXISTS idx_context_prop_impacts_run ON context_prop_impacts(context_run_id, game_id, player_id);
        CREATE INDEX IF NOT EXISTS idx_operator_step_runs_step_time ON operator_step_runs(step, started_at);
        CREATE INDEX IF NOT EXISTS idx_operator_step_runs_status_time ON operator_step_runs(status, started_at);
        CREATE INDEX IF NOT EXISTS idx_model_evaluation_samples_sync
          ON model_evaluation_samples(source_sync_run_id, game_id, t60_qualified, sample_mode);
        """
    )
    conn.execute(
        "INSERT OR IGNORE INTO schema_migrations(version) VALUES (?)",
        ("v0.2_stat_projection_schema",),
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS data_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  base_url TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS source_sync_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  sync_type TEXT NOT NULL,
  status TEXT NOT NULL,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  message TEXT,
  requests_used INTEGER DEFAULT 0,
  requests_remaining INTEGER,
  requests_last INTEGER,
  estimated_credits INTEGER,
  market_mode TEXT,
  market_count INTEGER,
  event_count INTEGER,
  metadata_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS raw_api_responses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sync_run_id INTEGER,
  source TEXT NOT NULL,
  endpoint TEXT NOT NULL,
  request_url_redacted TEXT NOT NULL,
  status_code INTEGER,
  response_headers_json TEXT NOT NULL DEFAULT '{}',
  quota_json TEXT NOT NULL DEFAULT '{}',
  response_body TEXT NOT NULL,
  source_updated_at TEXT,
  ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id)
);

CREATE TABLE IF NOT EXISTS entity_id_map (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_type TEXT NOT NULL,
  internal_id INTEGER NOT NULL,
  source TEXT NOT NULL,
  source_id TEXT NOT NULL,
  canonical_id INTEGER,
  source_name TEXT,
  confidence REAL,
  match_method TEXT,
  verified INTEGER NOT NULL DEFAULT 0,
  verified_by TEXT,
  verified_at TEXT,
  notes TEXT,
  updated_at TEXT,
  UNIQUE(entity_type, source, source_id)
);

CREATE TABLE IF NOT EXISTS teams (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  abbreviation TEXT,
  sport TEXT NOT NULL DEFAULT 'WNBA',
  UNIQUE(name, sport)
);

CREATE TABLE IF NOT EXISTS players (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  team_id INTEGER,
  sport TEXT NOT NULL DEFAULT 'WNBA',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  position_name TEXT,
  position_abbreviation TEXT,
  FOREIGN KEY(team_id) REFERENCES teams(id),
  UNIQUE(name, team_id, sport)
);

CREATE TABLE IF NOT EXISTS seasons (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sport TEXT NOT NULL,
  year INTEGER NOT NULL,
  UNIQUE(sport, year)
);

CREATE TABLE IF NOT EXISTS games (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_event_id TEXT NOT NULL,
  sport TEXT NOT NULL DEFAULT 'WNBA',
  commence_time TEXT,
  home_team TEXT,
  away_team TEXT,
  status TEXT NOT NULL DEFAULT 'scheduled',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(source, source_event_id)
);

CREATE TABLE IF NOT EXISTS bookmakers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  bookmaker_key TEXT NOT NULL,
  title TEXT NOT NULL,
  UNIQUE(source, bookmaker_key)
);

CREATE TABLE IF NOT EXISTS game_odds_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id INTEGER NOT NULL,
  bookmaker_id INTEGER,
  market_key TEXT NOT NULL,
  outcome_name TEXT NOT NULL,
  price INTEGER,
  point REAL,
  source_updated_at TEXT,
  raw_response_id INTEGER,
  sync_run_id INTEGER,
  ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(bookmaker_id) REFERENCES bookmakers(id),
  FOREIGN KEY(raw_response_id) REFERENCES raw_api_responses(id),
  FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id)
);

CREATE TABLE IF NOT EXISTS player_prop_markets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  market_key TEXT NOT NULL UNIQUE,
  market_label TEXT NOT NULL,
  market_tier TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS player_prop_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  bookmaker TEXT NOT NULL,
  game_id INTEGER NOT NULL,
  player_id INTEGER NOT NULL,
  prop_type TEXT NOT NULL,
  line_value REAL NOT NULL,
  over_price INTEGER,
  under_price INTEGER,
  market_key TEXT NOT NULL,
  source_updated_at TEXT,
  ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  raw_response_id INTEGER,
  sync_run_id INTEGER,
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(raw_response_id) REFERENCES raw_api_responses(id),
  FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id)
);

CREATE TABLE IF NOT EXISTS market_movements (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  previous_line REAL,
  current_line REAL,
  previous_price INTEGER,
  current_price INTEGER,
  detected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE TABLE IF NOT EXISTS model_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  version TEXT NOT NULL UNIQUE,
  description TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS projection_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  model_version TEXT NOT NULL,
  source_sync_run_id INTEGER,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  FOREIGN KEY(source_sync_run_id) REFERENCES source_sync_runs(id)
);

CREATE TABLE IF NOT EXISTS prop_projections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  model_version TEXT NOT NULL,
  projected_mean REAL NOT NULL,
  projected_median REAL,
  prob_over REAL NOT NULL,
  prob_under REAL NOT NULL,
  fair_line REAL,
  confidence INTEGER NOT NULL,
  inputs_hash TEXT NOT NULL,
  raw_probability_more REAL,
  raw_probability_less REAL,
  empirical_probability_more REAL,
  empirical_probability_less REAL,
  calibrated_probability_more REAL,
  calibrated_probability_less REAL,
  probability_calibration_profile_id INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE TABLE IF NOT EXISTS simulation_outputs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  projection_id INTEGER NOT NULL,
  distribution_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(projection_id) REFERENCES prop_projections(id)
);

CREATE TABLE IF NOT EXISTS confidence_scores (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  projection_id INTEGER NOT NULL,
  score INTEGER NOT NULL,
  factors_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(projection_id) REFERENCES prop_projections(id)
);

CREATE TABLE IF NOT EXISTS recommendations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  projection_id INTEGER NOT NULL,
  label TEXT NOT NULL,
  side TEXT NOT NULL,
  quick_reason TEXT NOT NULL,
  drivers_json TEXT NOT NULL DEFAULT '[]',
  risks_json TEXT NOT NULL DEFAULT '[]',
  ai_analysis_id INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(projection_id) REFERENCES prop_projections(id)
);

CREATE TABLE IF NOT EXISTS ai_fact_packets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  inputs_hash TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  packet_json TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE TABLE IF NOT EXISTS ai_analysis_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  fact_packet_id INTEGER NOT NULL,
  bridge_status TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(fact_packet_id) REFERENCES ai_fact_packets(id)
);

CREATE TABLE IF NOT EXISTS ai_outputs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  analysis_run_id INTEGER NOT NULL,
  inputs_hash TEXT NOT NULL,
  verdict TEXT,
  drivers_json TEXT NOT NULL DEFAULT '[]',
  risks_json TEXT NOT NULL DEFAULT '[]',
  change_triggers_json TEXT NOT NULL DEFAULT '[]',
  final_label TEXT,
  final_side TEXT,
  raw_text TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(analysis_run_id) REFERENCES ai_analysis_runs(id)
);

CREATE TABLE IF NOT EXISTS saved_props (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  note TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE TABLE IF NOT EXISTS watchlist_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  sport TEXT NOT NULL DEFAULT 'basketball',
  league TEXT NOT NULL DEFAULT 'WNBA',
  game_id INTEGER,
  player_id INTEGER,
  player_name TEXT,
  team TEXT,
  opponent TEXT,
  prop_type TEXT,
  market_label TEXT,
  group_key TEXT,
  watched_side TEXT,
  watched_bookmaker TEXT,
  watched_line_value REAL,
  watched_prop_snapshot_id INTEGER,
  created_from_sync_run_id INTEGER,
  created_from_projection_id INTEGER,
  created_from_recommendation_id INTEGER,
  created_from_readiness_status TEXT,
  created_from_availability_status TEXT,
  created_from_recommendation_label TEXT,
  created_from_probability REAL,
  created_from_confidence INTEGER,
  created_from_projected_mean REAL,
  created_from_over_price INTEGER,
  created_from_under_price INTEGER,
  notes TEXT,
  status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT,
  archived_at TEXT,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(watched_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(created_from_sync_run_id) REFERENCES source_sync_runs(id),
  FOREIGN KEY(created_from_projection_id) REFERENCES prop_projections(id),
  FOREIGN KEY(created_from_recommendation_id) REFERENCES recommendations(id)
);

CREATE TABLE IF NOT EXISTS watchlist_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  watchlist_item_id INTEGER NOT NULL,
  event_type TEXT NOT NULL,
  event_time TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  sync_run_id INTEGER,
  prop_snapshot_id INTEGER,
  message TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  severity TEXT NOT NULL DEFAULT 'info',
  payload_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(watchlist_item_id) REFERENCES watchlist_items(id),
  FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id),
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  UNIQUE(watchlist_item_id, event_type, sync_run_id, old_value, new_value)
);

CREATE TABLE IF NOT EXISTS watchlist_offer_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  watchlist_item_id INTEGER NOT NULL,
  prop_snapshot_id INTEGER,
  sync_run_id INTEGER,
  bookmaker TEXT,
  line_value REAL,
  over_price INTEGER,
  under_price INTEGER,
  recommendation TEXT,
  recommended_side TEXT,
  probability REAL,
  confidence INTEGER,
  readiness_status TEXT,
  actionable INTEGER NOT NULL DEFAULT 0,
  source_updated_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(watchlist_item_id) REFERENCES watchlist_items(id),
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(sync_run_id) REFERENCES source_sync_runs(id),
  UNIQUE(watchlist_item_id, prop_snapshot_id, sync_run_id)
);

CREATE TABLE IF NOT EXISTS outcomes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  actual_value REAL,
  result TEXT,
  closing_line REAL,
  closing_price INTEGER,
  graded_at TEXT,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE TABLE IF NOT EXISTS graded_results (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  recommendation_id INTEGER,
  outcome_id INTEGER,
  hit INTEGER,
  closing_line_value REAL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(recommendation_id) REFERENCES recommendations(id),
  FOREIGN KEY(outcome_id) REFERENCES outcomes(id)
);

CREATE TABLE IF NOT EXISTS game_source_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  odds_game_id INTEGER NOT NULL UNIQUE,
  espn_game_id INTEGER NOT NULL,
  odds_source_game_id TEXT,
  espn_source_game_id TEXT,
  game_date TEXT,
  home_team_name TEXT,
  away_team_name TEXT,
  match_method TEXT NOT NULL,
  confidence REAL NOT NULL,
  notes TEXT,
  linked_by TEXT,
  manual INTEGER NOT NULL DEFAULT 0,
  deleted_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(odds_game_id) REFERENCES games(id),
  FOREIGN KEY(espn_game_id) REFERENCES games(id),
  UNIQUE(odds_game_id, espn_game_id)
);

CREATE TABLE IF NOT EXISTS closing_line_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_key TEXT NOT NULL,
  game_id INTEGER NOT NULL,
  player_id INTEGER NOT NULL,
  prop_type TEXT NOT NULL,
  bookmaker TEXT NOT NULL,
  closing_prop_snapshot_id INTEGER,
  closing_sync_run_id INTEGER,
  closing_line_value REAL,
  closing_over_price INTEGER,
  closing_under_price INTEGER,
  closing_source_updated_at TEXT,
  game_start_time TEXT,
  selection_method TEXT NOT NULL,
  unavailable_reason TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(closing_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(closing_sync_run_id) REFERENCES source_sync_runs(id),
  UNIQUE(game_id, player_id, prop_type, bookmaker)
);

CREATE TABLE IF NOT EXISTS grading_skips (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER,
  odds_game_id INTEGER,
  espn_game_id INTEGER,
  reason TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(odds_game_id) REFERENCES games(id),
  FOREIGN KEY(espn_game_id) REFERENCES games(id)
);

CREATE TABLE IF NOT EXISTS supplemental_source_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  provider TEXT NOT NULL,
  status TEXT NOT NULL,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  fetched_events INTEGER NOT NULL DEFAULT 0,
  fetched_markets INTEGER NOT NULL DEFAULT 0,
  parsed_offers INTEGER NOT NULL DEFAULT 0,
  parse_failures INTEGER NOT NULL DEFAULT 0,
  warnings_json TEXT NOT NULL DEFAULT '[]',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS supplemental_prop_offers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  provider TEXT NOT NULL,
  sport TEXT NOT NULL DEFAULT 'basketball',
  league TEXT NOT NULL DEFAULT 'WNBA',
  source_event_id TEXT,
  source_market_id TEXT,
  source_selection_id TEXT,
  source_start_time TEXT,
  source_home_team TEXT,
  source_away_team TEXT,
  game_id INTEGER,
  player_id INTEGER,
  player_name TEXT,
  team_name TEXT,
  opponent_name TEXT,
  prop_type TEXT,
  market_label TEXT,
  line_value REAL,
  over_price INTEGER,
  under_price INTEGER,
  bookmaker TEXT,
  source_updated_at TEXT,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  confidence REAL NOT NULL DEFAULT 0.0,
  parse_status TEXT NOT NULL DEFAULT 'parsed',
  raw_ref_id INTEGER,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  supplemental_run_id INTEGER,
  promoted_to_prop_snapshot_id INTEGER,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(raw_ref_id) REFERENCES raw_api_responses(id),
  FOREIGN KEY(supplemental_run_id) REFERENCES supplemental_source_runs(id),
  FOREIGN KEY(promoted_to_prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE TABLE IF NOT EXISTS board_source_activations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_sync_run_id INTEGER NOT NULL,
  supplemental_run_id INTEGER,
  status TEXT NOT NULL DEFAULT 'active',
  trust_level TEXT NOT NULL DEFAULT 'experimental',
  provisional INTEGER NOT NULL DEFAULT 1,
  learning_eligible INTEGER NOT NULL DEFAULT 0,
  activated_by TEXT,
  activated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  deactivated_at TEXT,
  expires_at TEXT,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  warnings_json TEXT NOT NULL DEFAULT '[]',
  FOREIGN KEY(source_sync_run_id) REFERENCES source_sync_runs(id),
  FOREIGN KEY(supplemental_run_id) REFERENCES supplemental_source_runs(id)
);

CREATE TABLE IF NOT EXISTS source_coverage_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  provider TEXT NOT NULL,
  cadence_slot TEXT NOT NULL DEFAULT 'manual',
  supplemental_run_id INTEGER,
  events_found INTEGER NOT NULL DEFAULT 0,
  prop_events_found INTEGER NOT NULL DEFAULT 0,
  offers_found INTEGER NOT NULL DEFAULT 0,
  matched_games INTEGER NOT NULL DEFAULT 0,
  matched_players INTEGER NOT NULL DEFAULT 0,
  game_overlap INTEGER NOT NULL DEFAULT 0,
  player_overlap INTEGER NOT NULL DEFAULT 0,
  market_overlap INTEGER NOT NULL DEFAULT 0,
  offer_overlap INTEGER NOT NULL DEFAULT 0,
  parse_failures INTEGER NOT NULL DEFAULT 0,
  markets_covered_json TEXT NOT NULL DEFAULT '{}',
  warnings_json TEXT NOT NULL DEFAULT '[]',
  dry_run INTEGER NOT NULL DEFAULT 0,
  notes TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(supplemental_run_id) REFERENCES supplemental_source_runs(id)
);

CREATE TABLE IF NOT EXISTS scheduler_jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_name TEXT NOT NULL UNIQUE,
  label TEXT NOT NULL,
  description TEXT,
  enabled INTEGER NOT NULL DEFAULT 0,
  schedule_type TEXT NOT NULL DEFAULT 'manual',
  interval_minutes INTEGER,
  cron_expression TEXT,
  run_window_start TEXT,
  run_window_end TEXT,
  timezone TEXT NOT NULL DEFAULT 'America/Chicago',
  sport TEXT NOT NULL DEFAULT 'basketball',
  league TEXT NOT NULL DEFAULT 'WNBA',
  config_json TEXT NOT NULL DEFAULT '{}',
  last_run_at TEXT,
  next_run_at TEXT,
  last_status TEXT,
  last_error TEXT,
  last_warnings_json TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS scheduler_job_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_name TEXT NOT NULL,
  trigger_type TEXT NOT NULL DEFAULT 'manual',
  status TEXT NOT NULL,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  duration_ms INTEGER,
  summary_json TEXT NOT NULL DEFAULT '{}',
  warnings_json TEXT NOT NULL DEFAULT '[]',
  error_message TEXT,
  quota_used INTEGER,
  quota_remaining INTEGER,
  dry_run INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS scheduler_locks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lock_name TEXT NOT NULL UNIQUE,
  acquired_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  expires_at TEXT NOT NULL,
  owner TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  level TEXT NOT NULL,
  category TEXT NOT NULL,
  title TEXT NOT NULL,
  message TEXT NOT NULL,
  source TEXT,
  related_job_run_id INTEGER,
  related_entity_type TEXT,
  related_entity_id INTEGER,
  action_label TEXT,
  action_href TEXT,
  read_at TEXT,
  dismissed_at TEXT,
  dedupe_key TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(related_job_run_id) REFERENCES scheduler_job_runs(id)
);

CREATE TABLE IF NOT EXISTS identity_overrides (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_type TEXT NOT NULL DEFAULT 'player',
  prop_player_id INTEGER,
  prop_source TEXT,
  prop_source_id TEXT,
  prop_player_name TEXT,
  prop_team_name TEXT,
  stats_source TEXT NOT NULL DEFAULT 'espn',
  stats_source_id TEXT NOT NULL,
  stats_player_id INTEGER,
  stats_player_name TEXT,
  confidence REAL NOT NULL DEFAULT 1.0,
  verified_by TEXT,
  notes TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  deleted_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_player_id) REFERENCES players(id),
  FOREIGN KEY(stats_player_id) REFERENCES players(id)
);

CREATE TABLE IF NOT EXISTS injury_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_report_id TEXT,
  report_date TEXT,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  raw_text TEXT,
  raw_payload_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS player_status_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id INTEGER,
  source TEXT NOT NULL,
  source_player_name TEXT NOT NULL,
  team_id INTEGER,
  team_name TEXT,
  status TEXT NOT NULL,
  injury_description TEXT,
  report_date TEXT,
  game_id INTEGER,
  source_game_id TEXT,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  freshness_status TEXT NOT NULL DEFAULT 'missing',
  confidence REAL NOT NULL DEFAULT 0.0,
  expires_at TEXT,
  expired_at TEXT,
  note TEXT,
  raw_payload_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(team_id) REFERENCES teams(id),
  FOREIGN KEY(game_id) REFERENCES games(id)
);

CREATE TABLE IF NOT EXISTS availability_notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id INTEGER,
  game_id INTEGER,
  note_type TEXT NOT NULL,
  note TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'info',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(game_id) REFERENCES games(id)
);

CREATE TABLE IF NOT EXISTS backtest_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  model_version TEXT NOT NULL,
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  summary_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS calibration_buckets (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  model_version TEXT NOT NULL,
  label TEXT NOT NULL,
  confidence_min INTEGER NOT NULL,
  confidence_max INTEGER NOT NULL,
  total INTEGER NOT NULL DEFAULT 0,
  hits INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS probability_calibration_profiles (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  model_version TEXT NOT NULL,
  scope_key TEXT NOT NULL,
  market_family TEXT,
  side TEXT,
  sample_count INTEGER NOT NULL DEFAULT 0,
  game_date_count INTEGER NOT NULL DEFAULT 0,
  knots_json TEXT NOT NULL DEFAULT '[]',
  summary_json TEXT NOT NULL DEFAULT '{}',
  trained_through TEXT,
  active INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_probability_calibration_profiles_scope
  ON probability_calibration_profiles(model_version, scope_key, active, created_at);

CREATE TABLE IF NOT EXISTS shadow_projection_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL,
  model_version TEXT NOT NULL,
  training_run_id INTEGER,
  projected_mean REAL NOT NULL,
  projected_median REAL,
  lower_bound REAL,
  upper_bound REAL,
  probability_more REAL,
  probability_less REAL,
  probability_push REAL NOT NULL DEFAULT 0,
  market_probability_more REAL,
  market_probability_less REAL,
  model_market_edge REAL,
  confidence INTEGER,
  label TEXT,
  side TEXT,
  distribution_json TEXT NOT NULL DEFAULT '{}',
  feature_snapshot_json TEXT NOT NULL DEFAULT '{}',
  evidence_json TEXT NOT NULL DEFAULT '{}',
  as_of_time TEXT,
  feature_set_version TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE INDEX IF NOT EXISTS idx_shadow_projection_snapshots_prop
  ON shadow_projection_snapshots(prop_snapshot_id, model_version, created_at);

CREATE TABLE IF NOT EXISTS model_evaluation_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  policy TEXT NOT NULL DEFAULT 't60',
  sample_mode TEXT NOT NULL,
  game_id INTEGER NOT NULL,
  player_id INTEGER NOT NULL,
  prop_type TEXT NOT NULL,
  model_version TEXT NOT NULL,
  prop_snapshot_id INTEGER NOT NULL,
  projection_id INTEGER,
  recommendation_id INTEGER,
  game_date TEXT,
  target_time TEXT NOT NULL,
  decision_time TEXT NOT NULL,
  as_of_time TEXT NOT NULL,
  distance_seconds INTEGER NOT NULL,
  selection_method TEXT NOT NULL,
  eligibility_status TEXT NOT NULL DEFAULT 'early_pregame',
  pregame_eligible INTEGER NOT NULL DEFAULT 1,
  t60_qualified INTEGER NOT NULL DEFAULT 0,
  post_tip_seconds INTEGER,
  minutes_to_tip REAL,
  source_sync_run_id INTEGER,
  context_run_id INTEGER,
  context_review_status TEXT,
  availability_status TEXT,
  availability_source TEXT,
  availability_freshness TEXT,
  availability_policy_default INTEGER NOT NULL DEFAULT 0,
  hermes_reviewed INTEGER NOT NULL DEFAULT 0,
  bookmaker_count INTEGER NOT NULL DEFAULT 0,
  offer_count INTEGER NOT NULL DEFAULT 0,
  game_context_snapshot_json TEXT NOT NULL DEFAULT '{}',
  capture_metadata_json TEXT NOT NULL DEFAULT '{}',
  prediction_decision_id INTEGER,
  decision_snapshot_json TEXT NOT NULL DEFAULT '{}',
  market_consensus_snapshot_id INTEGER,
  evaluation_source_category TEXT NOT NULL DEFAULT 'retrospective',
  source_trust TEXT NOT NULL DEFAULT 'unknown',
  learning_eligible INTEGER NOT NULL DEFAULT 0,
  cluster_family TEXT,
  cluster_primary INTEGER NOT NULL DEFAULT 0,
  selection_snapshot_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(policy, sample_mode, game_id, player_id, prop_type, model_version),
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(projection_id) REFERENCES prop_projections(id),
  FOREIGN KEY(recommendation_id) REFERENCES recommendations(id)
);

CREATE TABLE IF NOT EXISTS market_consensus_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  prop_snapshot_id INTEGER NOT NULL UNIQUE,
  game_id INTEGER NOT NULL,
  player_id INTEGER NOT NULL,
  prop_type TEXT NOT NULL,
  source_sync_run_id INTEGER,
  as_of_time TEXT,
  main_prop_snapshot_id INTEGER,
  main_bookmaker TEXT,
  main_line REAL,
  main_over_price INTEGER,
  main_under_price INTEGER,
  median_line REAL,
  min_line REAL,
  max_line REAL,
  line_dispersion REAL,
  distinct_line_count INTEGER NOT NULL DEFAULT 0,
  bookmaker_count INTEGER NOT NULL DEFAULT 0,
  offer_count INTEGER NOT NULL DEFAULT 0,
  same_line_book_count INTEGER NOT NULL DEFAULT 0,
  consensus_probability_more REAL,
  consensus_probability_less REAL,
  best_more_prop_snapshot_id INTEGER,
  best_more_bookmaker TEXT,
  best_more_line REAL,
  best_more_price INTEGER,
  best_less_prop_snapshot_id INTEGER,
  best_less_bookmaker TEXT,
  best_less_line REAL,
  best_less_price INTEGER,
  excluded_bookmakers_json TEXT NOT NULL DEFAULT '[]',
  evidence_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(source_sync_run_id) REFERENCES source_sync_runs(id),
  FOREIGN KEY(main_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(best_more_prop_snapshot_id) REFERENCES player_prop_snapshots(id),
  FOREIGN KEY(best_less_prop_snapshot_id) REFERENCES player_prop_snapshots(id)
);

CREATE INDEX IF NOT EXISTS idx_market_consensus_group
  ON market_consensus_snapshots(game_id, player_id, prop_type, source_sync_run_id);
CREATE INDEX IF NOT EXISTS idx_market_consensus_as_of
  ON market_consensus_snapshots(as_of_time);

CREATE TABLE IF NOT EXISTS model_training_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  model_version TEXT NOT NULL,
  feature_set_version TEXT NOT NULL,
  status TEXT NOT NULL,
  random_seed INTEGER NOT NULL,
  trained_through TEXT,
  row_count INTEGER NOT NULL DEFAULT 0,
  game_date_count INTEGER NOT NULL DEFAULT 0,
  heldout_game_date_count INTEGER NOT NULL DEFAULT 0,
  feature_schema_hash TEXT NOT NULL,
  artifact_path TEXT,
  artifact_sha256 TEXT,
  metrics_json TEXT NOT NULL DEFAULT '{}',
  warnings_json TEXT NOT NULL DEFAULT '[]',
  started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS model_activation_state (
  model_version TEXT PRIMARY KEY,
  training_run_id INTEGER,
  active INTEGER NOT NULL DEFAULT 0,
  eligibility_json TEXT NOT NULL DEFAULT '{}',
  activated_at TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(training_run_id) REFERENCES model_training_runs(id)
);

CREATE INDEX IF NOT EXISTS idx_model_evaluation_samples_game
  ON model_evaluation_samples(game_id, policy, sample_mode);
CREATE INDEX IF NOT EXISTS idx_model_training_runs_version
  ON model_training_runs(model_version, created_at DESC);

CREATE TABLE IF NOT EXISTS player_game_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  player_id INTEGER NOT NULL,
  game_id INTEGER NOT NULL,
  minutes REAL,
  points INTEGER,
  rebounds INTEGER,
  offensive_rebounds INTEGER,
  defensive_rebounds INTEGER,
  assists INTEGER,
  steals INTEGER,
  blocks INTEGER,
  turnovers INTEGER,
  personal_fouls INTEGER,
  field_goals_made INTEGER,
  field_goals_attempted INTEGER,
  three_pointers_made INTEGER,
  three_pointers_attempted INTEGER,
  free_throws_made INTEGER,
  free_throws_attempted INTEGER,
  plus_minus REAL,
  started INTEGER,
  source TEXT,
  source_updated_at TEXT,
  ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(game_id) REFERENCES games(id)
);

CREATE TABLE IF NOT EXISTS team_game_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  team_id INTEGER,
  game_id INTEGER,
  stats_json TEXT NOT NULL DEFAULT '{}',
  source TEXT,
  source_updated_at TEXT,
  ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(team_id) REFERENCES teams(id),
  FOREIGN KEY(game_id) REFERENCES games(id)
);
"""
