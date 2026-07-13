from __future__ import annotations

from pathlib import Path

import pytest

from app.db import connect, init_db, json_dumps
from app.services.entity_matching import create_identity_override, ensure_player, ensure_team, match_provenance, matching_status
from app.services.injuries import injuries_status, latest_availability, manual_status, normalize_status, parse_official_report
from app.services.projections import project_prop
from app.services.queries import prop_evidence, settings_status
from app.services.team_context import implied_totals, pace_proxy, team_context


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_path = tmp_path / "prop_commander_v03.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(db_path))
    init_db()
    return db_path


def _game(source: str = "the_odds_api", home: str = "Home", away: str = "Away") -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO games(source, source_event_id, sport, game_date, commence_time, home_team, away_team, status)
            VALUES (?, ?, 'WNBA', '2026-06-01', '2026-06-01T00:00:00Z', ?, ?, 'scheduled')
            """,
            (source, f"{source}-{home}-{away}", home, away),
        )
        return int(cur.lastrowid)


def _prop(player_id: int, game_id: int, line: float = 10.5) -> int:
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value, over_price, under_price, market_key
            )
            VALUES ('the_odds_api', 'Test Book', ?, ?, 'player_points', ?, -110, -110, 'player_points')
            """,
            (game_id, player_id, line),
        )
        prop_id = int(cur.lastrowid)
        projection = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over, prob_under,
              fair_line, confidence, inputs_hash, evidence_json
            )
            VALUES (?, 'player_history_v1', 12, 12, 0.6, 0.4, 12, 70, ?, '{}')
            """,
            (prop_id, f"hash-{prop_id}"),
        )
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason) VALUES (?, 'PLAY', 'MORE', 'test')",
            (int(projection.lastrowid),),
        )
        return prop_id


def _player_log(player_id: int, game_id: int, team_id: int, opponent_id: int, points: int = 20) -> None:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO player_game_logs(
              player_id, game_id, source, source_game_id, source_player_id, game_date, team_id, opponent_team_id,
              minutes, points, rebounds, assists, turnovers, steals, blocks, field_goals_attempted,
              three_pointers_attempted, free_throws_attempted, offensive_rebounds, personal_fouls
            )
            VALUES (?, ?, 'espn', ?, ?, '2026-05-30', ?, ?, 30, ?, 5, 4, 2, 1, 1, 14, 5, 3, 1, 2)
            """,
            (player_id, game_id, f"game-{game_id}", f"player-{player_id}", team_id, opponent_id, points),
        )


def test_v03_schema_additions_initialize(temp_db: Path) -> None:
    with connect() as conn:
        tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        entity_columns = {row["name"] for row in conn.execute("PRAGMA table_info(entity_id_map)").fetchall()}
    assert {"identity_overrides", "injury_reports", "player_status_snapshots", "availability_notes"}.issubset(tables)
    assert {"match_method", "verified", "verified_by", "verified_at", "notes"}.issubset(entity_columns)


def test_status_normalization_parser_manual_and_latest_availability(temp_db: Path) -> None:
    assert normalize_status("Game Time Decision") == "questionable"
    assert normalize_status("Out") == "out"
    parsed, warnings = parse_official_report("New York Liberty  Test Player  Questionable  ankle")
    assert warnings == []
    assert parsed[0]["status"] == "questionable"
    row = manual_status({"player_name": "Test Player", "team_name": "New York Liberty", "status": "Out", "note": "ankle"})
    availability = latest_availability(int(row["player_id"]))
    assert availability["player_status"] == "out"
    assert availability["injury_description"] == "ankle"
    assert availability["freshness_status"] == "fresh"
    assert availability["warnings"]


def test_official_parser_rejects_navigation_account_text(temp_db: Path) -> None:
    parsed, warnings = parse_official_report("User Logged Out")
    assert parsed == []
    assert warnings

    with connect() as conn:
        conn.execute(
            """
            INSERT INTO injury_reports(source, source_report_id, raw_text, raw_payload_json)
            VALUES ('wnba_official', 'unsafe', 'User Logged Out', ?)
            """,
            (json_dumps({"parsed_rows": 1, "teams_covered": ["New York Liberty"], "coverage_confidence": 0.8}),),
        )
    report = injuries_status()["latestReport"]
    assert report["parser_status"] == "unsafe_shape"
    assert report["parsed_status_count"] == 0
    assert report["warning_count"] >= 1
    assert report["coverage"]["teams_covered"] == []
    assert report["coverage"]["coverage_confidence"] == 0.0


def test_identity_matching_source_team_name_ambiguous_and_manual_override(temp_db: Path) -> None:
    team_id = ensure_team("espn", "ny", "New York Liberty")
    game_id = _game(home="New York Liberty")
    prop_player = ensure_player("the_odds_api", "odds-1", "Match Player", team_id=team_id)
    espn_player = ensure_player("espn", "espn-1", "Match Player", team_id=team_id)
    _player_log(espn_player, game_id, team_id, ensure_team("espn", "lv", "Las Vegas Aces"))
    assert match_provenance(prop_player)["match_method"] in {"source_id", "team_name"}

    with connect() as conn:
        prop_name_only = int(
            conn.execute(
                "INSERT INTO players(name, sport, normalized_name, source, source_id) VALUES ('Name Only', 'WNBA', 'name only', 'the_odds_api', 'odds-2')"
            ).lastrowid
        )
        espn_name_only = int(
            conn.execute(
                "INSERT INTO players(name, sport, normalized_name, source, source_id) VALUES ('Name Only', 'WNBA', 'name only', 'espn', 'espn-2')"
            ).lastrowid
        )
    _player_log(espn_name_only, game_id, team_id, ensure_team("espn", "sea", "Seattle Storm"))
    assert match_provenance(prop_name_only)["match_method"] == "normalized_name"

    with connect() as conn:
        ambiguous = int(
            conn.execute(
                "INSERT INTO players(name, sport, normalized_name, source, source_id) VALUES ('Ambiguous Player', 'WNBA', 'ambiguous player', 'the_odds_api', 'odds-3')"
            ).lastrowid
        )
    a1 = ensure_player("espn", "amb-1", "Ambiguous Player", team_id=team_id)
    a2 = ensure_player("espn", "amb-2", "Ambiguous Player", team_id=ensure_team("espn", "chi", "Chicago Sky"))
    _player_log(a1, game_id, team_id, 999)
    _player_log(a2, game_id, ensure_team("espn", "chi2", "Chicago Sky 2"), 998)
    assert match_provenance(ambiguous)["match_method"] == "ambiguous"

    override = create_identity_override(ambiguous, "Ambiguous Player", None, "amb-1", stats_player_id=a1)
    assert override["id"]
    _prop(ambiguous, game_id)
    assert match_provenance(ambiguous)["match_method"] == "manual_override"
    status = matching_status()
    assert status["manual_overrides"] == 1


def test_team_context_pace_proxy_and_implied_totals(temp_db: Path) -> None:
    assert pace_proxy({"field_goals_attempted": 70, "turnovers": 12, "free_throws_attempted": 20, "offensive_rebounds": 8}) == pytest.approx(82.8)
    implied = implied_totals(160, -6, "Home", "Away")
    assert implied["home_team_implied_total"] == 83
    assert implied["away_team_implied_total"] == 77
    team_id = ensure_team("espn", "ny", "New York Liberty")
    opp_id = ensure_team("espn", "lv", "Las Vegas Aces")
    game_id = _game(home="New York Liberty", away="Las Vegas Aces")
    player_id = ensure_player("espn", "p1", "Team Context Player", team_id=team_id)
    opp_player_id = ensure_player("espn", "p2", "Opponent Player", team_id=opp_id)
    _player_log(player_id, game_id, team_id, opp_id, points=18)
    _player_log(opp_player_id, game_id, opp_id, team_id, points=22)
    context = team_context(team_id)
    assert context["points_scored"] == 18
    assert context["points_allowed"] == 22


def test_projection_context_for_out_player_is_not_actionable(temp_db: Path) -> None:
    projection = project_prop(
        {"player_id": 1, "prop_type": "player_points", "line_value": 10.5, "over_price": -110, "under_price": -110, "bookmaker": "Test"},
        context={
            "availability": {"player_status": "out", "freshness_status": "fresh"},
            "teammate_context": {"notes": [], "confidence_adjustment": 0},
            "opponent_context": {"notes": [], "confidence_adjustment": 0},
            "game_context": {},
            "context_adjustments": {"confidence": -60, "notes": [], "risks": ["Player is out; prop is not actionable."]},
        },
    )
    assert projection.label == "AVOID"
    assert projection.side == "NONE"
    assert "not actionable" in " ".join(projection.risks).lower()


def test_prop_evidence_includes_v03_context_blocks_and_settings(temp_db: Path) -> None:
    team_id = ensure_team("espn", "ny", "New York Liberty")
    opp_id = ensure_team("espn", "lv", "Las Vegas Aces")
    game_id = _game(home="New York Liberty", away="Las Vegas Aces")
    player_id = ensure_player("the_odds_api", "odds-player", "Evidence Player", team_id=team_id)
    _player_log(player_id, game_id, team_id, opp_id)
    manual_status({"player_name": "Evidence Player", "team": "New York Liberty", "status": "Questionable"})
    prop_id = _prop(player_id, game_id)
    evidence = prop_evidence(prop_id)
    assert evidence is not None
    assert evidence["availability"]["player_status"] == "questionable"
    assert "teammate_context" in evidence
    assert "opponent_context" in evidence
    assert "game_context" in evidence
    assert "context_adjustments" in evidence
    status = settings_status(True, {"available": False})
    assert "injuries" in status
    assert "context" in status
