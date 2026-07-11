from __future__ import annotations

import hashlib
from pathlib import Path

import joblib
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.db import connect, init_db
from app.main import app
from app.services.entity_matching import ensure_player
from app.services.model_v4_quality import v4_validation
from app.services.projection_v4 import (
    FEATURE_COLUMNS,
    MODEL_VERSION,
    _fit_models,
    _current_features,
    _load_artifact,
    _matrix,
    _position_flags,
    _predict_models,
    build_training_dataset,
    project_v4_shadow,
    rebuild_v4,
    store_v4_shadow,
)


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "v4.db"
    monkeypatch.setenv("PROP_COMMANDER_DB", str(path))
    monkeypatch.setenv("MODEL_ARTIFACT_DIR", str(tmp_path / "models"))
    init_db()
    return path


def _logs(player_id: int, count: int = 7) -> None:
    with connect() as conn:
        for index in range(count):
            date = f"2026-06-{index + 1:02d}"
            game_id = int(
                conn.execute(
                    "INSERT INTO games(source,source_event_id,sport,game_date,status) VALUES ('espn',?,'WNBA',?,'final')",
                    (f"game-{index}", date),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO player_game_logs(
                  player_id,game_id,source,source_game_id,source_player_id,game_date,
                  minutes,points,rebounds,assists,turnovers,steals,blocks,
                  field_goals_attempted,free_throws_attempted,three_pointers_attempted,three_pointers_made,started
                ) VALUES (?,?,'espn',?,?,?,30,?,?,?,?,?,?,?,?,?,?,1)
                """,
                (player_id, game_id, f"game-{index}", f"player-{player_id}", date, 10 + index, 4, 3, 2, 1, 0, 8, 2, 4, 1),
            )


def test_training_dataset_is_as_of_and_excludes_target_game(temp_db: Path) -> None:
    player_id = ensure_player("espn", "v4-player", "V4 Player")
    _logs(player_id)
    dataset = build_training_dataset()
    rows = [row for row in dataset["rows"] if row["player_id"] == player_id]
    assert [row["game_date"] for row in rows] == ["2026-06-06", "2026-06-07"]
    assert rows[0]["features"]["history_games"] == 5
    assert rows[0]["targets"]["points"] == 15
    assert rows[0]["features"]["points_per_min_season"] < rows[0]["targets"]["points"] / 30


def test_rebuild_dry_run_writes_no_training_rows(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {
            "game_date": f"2026-06-{index // 10 + 1:02d}",
            "features": {column: 1.0 for column in FEATURE_COLUMNS},
            "targets": {"minutes": 30.0, "points": 10.0, "rebounds": 4.0, "assists": 3.0, "turnovers": 2.0, "steals": 1.0, "blocks": 1.0, "field_goals_attempted": 8.0, "free_throws_attempted": 2.0, "three_pointers_attempted": 4.0},
            "baseline": {"minutes": 30.0, "points": 10.0, "rebounds": 4.0, "assists": 3.0, "turnovers": 2.0, "steals": 1.0, "blocks": 1.0, "field_goals_attempted": 8.0, "free_throws_attempted": 2.0, "three_pointers_attempted": 4.0},
        }
        for index in range(200)
    ]
    monkeypatch.setattr("app.services.projection_v4.build_training_dataset", lambda: {"rows": rows, "row_count": 200, "game_dates": [f"2026-06-{i:02d}" for i in range(1, 21)], "feature_columns": list(FEATURE_COLUMNS), "feature_schema_hash": "hash"})
    monkeypatch.setattr("app.services.projection_v4._walk_forward", lambda _rows: {"prediction_count": 100, "heldout_game_dates": ["2026-06-20"], "heldout_game_date_count": 20, "targets": {}, "aggregate_component_mae": {"v4": 1.0, "v3": 1.1}})
    result = rebuild_v4(dry_run=True)
    assert result["status"] == "validated"
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM model_training_runs").fetchone()[0] == 0


class _ConstantModel:
    def __init__(self, value: float):
        self.value = value

    def predict(self, _x):
        return np.asarray([self.value])


def test_v4_distribution_tracks_push_and_market_edge(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    models = {key: _ConstantModel(30 if key.startswith("minutes") else 0) for key in ("minutes", "minutes_q10", "minutes_q50", "minutes_q90", "points", "rebounds", "assists", "turnovers", "steals", "blocks", "field_goals_attempted", "free_throws_attempted", "three_pointers_attempted")}
    models["points"] = _ConstantModel(10)
    artifact = {"models": models, "residuals": [{key: 0 for key in ("minutes", "points", "rebounds", "assists", "turnovers", "steals", "blocks", "field_goals_attempted", "free_throws_attempted", "three_pointers_attempted")}], "trained_through": "2026-07-01"}
    monkeypatch.setattr("app.services.projection_v4._load_artifact", lambda run=None: (artifact, {"id": 1}))
    monkeypatch.setattr("app.services.projection_v4._current_features", lambda snapshot, context: ({column: 1.0 for column in FEATURE_COLUMNS}, []))
    result = project_v4_shadow({"id": 1, "player_id": 1, "prop_type": "player_points", "line_value": 10, "over_price": -110, "under_price": -110}, {"projection_provenance": {"as_of": "2026-07-01T00:00:00Z"}})
    assert result is not None
    assert result["probability_push"] == 1
    assert result["probability_more"] == 0
    assert result["probability_less"] == 0


def test_v4_quantiles_are_ordered_and_combo_residuals_stay_correlated(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    models = {key: _ConstantModel(30 if key.startswith("minutes") else 0) for key in ("minutes", "minutes_q10", "minutes_q50", "minutes_q90", "points", "rebounds", "assists", "turnovers", "steals", "blocks", "field_goals_attempted", "free_throws_attempted", "three_pointers_attempted")}
    models["minutes_q10"] = _ConstantModel(38)
    models["minutes_q50"] = _ConstantModel(30)
    models["minutes_q90"] = _ConstantModel(34)
    models["points"] = _ConstantModel(10)
    models["rebounds"] = _ConstantModel(10)
    residuals = [
        {key: (5 if key in {"points", "rebounds"} else 0) for key in ("minutes", "points", "rebounds", "assists", "turnovers", "steals", "blocks", "field_goals_attempted", "free_throws_attempted", "three_pointers_attempted")},
        {key: (-5 if key in {"points", "rebounds"} else 0) for key in ("minutes", "points", "rebounds", "assists", "turnovers", "steals", "blocks", "field_goals_attempted", "free_throws_attempted", "three_pointers_attempted")},
    ]
    artifact = {"models": models, "residuals": residuals, "trained_through": "2026-07-01"}
    monkeypatch.setattr("app.services.projection_v4._load_artifact", lambda run=None: (artifact, {"id": 1}))
    monkeypatch.setattr("app.services.projection_v4._current_features", lambda snapshot, context: ({column: 1.0 for column in FEATURE_COLUMNS}, []))
    result = project_v4_shadow({"id": 2, "player_id": 1, "prop_type": "player_points_rebounds", "line_value": 20.5, "over_price": -110, "under_price": -110}, {"projection_provenance": {"as_of": "2026-07-01T00:00:00Z"}})
    assert result is not None
    assert result["minutes"] == {"projected": 30.0, "q10": 30.0, "q50": 34.0, "q90": 38.0}
    assert result["lower_bound"] == 10
    assert result["upper_bound"] == 30


def test_v4_training_is_deterministic_and_accepts_unknown_position(temp_db: Path) -> None:
    assert _position_flags("UNKNOWN") == (0.0, 0.0, 0.0)
    rows = []
    for index in range(120):
        features = {column: float((index + offset) % 7) for offset, column in enumerate(FEATURE_COLUMNS)}
        target = float(index % 12)
        rows.append({"features": features, "targets": {key: target + offset for offset, key in enumerate(("minutes", "points", "rebounds", "assists", "turnovers", "steals", "blocks", "field_goals_attempted", "free_throws_attempted", "three_pointers_attempted"))}})
    first = _predict_models(_fit_models(rows), _matrix(rows[:5]))
    second = _predict_models(_fit_models(rows), _matrix(rows[:5]))
    for key in first:
        assert np.all(first[key] >= 0)
        assert np.allclose(first[key], second[key])


def test_v4_artifact_hash_is_verified(temp_db: Path, tmp_path: Path) -> None:
    artifact_path = tmp_path / "artifact.joblib"
    joblib.dump({"model_version": MODEL_VERSION}, artifact_path)
    run = {"artifact_path": str(artifact_path), "artifact_sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest()}
    artifact, _ = _load_artifact(run)
    assert artifact == {"model_version": MODEL_VERSION}
    artifact_path.write_bytes(b"corrupt")
    artifact, _ = _load_artifact(run)
    assert artifact is None


def test_current_v4_features_use_matched_stats_player(temp_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    logs = [
        {
            "game_date": f"2026-06-{index + 1:02d}",
            "minutes": 30,
            "points": 10,
            "rebounds": 4,
            "assists": 3,
            "turnovers": 2,
            "steals": 1,
            "blocks": 1,
            "field_goals_attempted": 8,
            "free_throws_attempted": 2,
            "three_pointers_attempted": 4,
            "three_pointers_made": 1,
            "started": True,
        }
        for index in range(5)
    ]
    seen: dict[str, int] = {}
    monkeypatch.setattr("app.services.entity_matching.match_provenance", lambda _player_id: {"stats_player_id": 99})
    monkeypatch.setattr("app.services.player_splits.player_logs", lambda player_id, **_kwargs: seen.setdefault("player_id", player_id) and list(reversed(logs)))
    features, selected_logs = _current_features(
        {"player_id": 12},
        {"projection_provenance": {"feature_cutoff": "2026-07-01T00:00:00Z"}},
    )
    assert seen["player_id"] == 99
    assert features["stats_player_id"] == 99
    assert len(selected_logs) == 5


def test_v4_shadow_rows_do_not_replace_active_projection(temp_db: Path) -> None:
    player_id = ensure_player("test", "shadow", "Shadow")
    with connect() as conn:
        game_id = int(conn.execute("INSERT INTO games(source,source_event_id,status) VALUES ('test','g','scheduled')").lastrowid)
        prop_id = int(conn.execute("INSERT INTO player_prop_snapshots(source,bookmaker,game_id,player_id,prop_type,line_value,market_key) VALUES ('test','Book',?,?,'player_points',10.5,'player_points')", (game_id, player_id)).lastrowid)
        conn.execute("INSERT INTO prop_projections(prop_snapshot_id,model_version,projected_mean,prob_over,prob_under,confidence,inputs_hash) VALUES (?,'player_history_v3',11,0.6,0.4,70,'hash')", (prop_id,))
    result = {"model_version": MODEL_VERSION, "training_run_id": 1, "projected_mean": 12, "projected_median": 12, "lower_bound": 8, "upper_bound": 16, "probability_more": 0.65, "probability_less": 0.35, "probability_push": 0, "market_probability_more": 0.5, "market_probability_less": 0.5, "model_market_edge": 0.15, "side": "MORE", "label": "SHADOW", "distribution": {}, "feature_snapshot": {}, "as_of_time": None, "feature_set_version": "test"}
    store_v4_shadow(prop_id, result)
    with connect() as conn:
        assert conn.execute("SELECT model_version FROM prop_projections WHERE prop_snapshot_id=?", (prop_id,)).fetchone()[0] == "player_history_v3"
        assert conn.execute("SELECT model_version FROM shadow_projection_snapshots WHERE prop_snapshot_id=?", (prop_id,)).fetchone()[0] == MODEL_VERSION


def test_v4_activation_endpoint_is_blocked_without_prospective_evidence(temp_db: Path) -> None:
    assert v4_validation()["activation"]["eligible"] is False
    with TestClient(app) as client:
        response = client.post("/api/model-training/v4/activate")
    assert response.status_code == 409
