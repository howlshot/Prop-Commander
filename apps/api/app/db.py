from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .config import get_settings


def connect() -> sqlite3.Connection:
    settings = get_settings()
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [row_to_dict(row) or {} for row in rows]


def json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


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
  ingested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(bookmaker_id) REFERENCES bookmakers(id)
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
  FOREIGN KEY(game_id) REFERENCES games(id),
  FOREIGN KEY(player_id) REFERENCES players(id),
  FOREIGN KEY(raw_response_id) REFERENCES raw_api_responses(id)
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
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(prop_snapshot_id) REFERENCES player_prop_snapshots(id)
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

