from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ..config import get_settings
from ..db import connect, json_dumps
from ..markets import MARKET_LABELS
from ..services.ai_bridge import analyze_prop, bridge_status
from ..services.availability_inference import infer_current_board_availability
from ..services.entity_matching import (
    create_identity_override,
    delete_identity_override,
    identity_review_queue,
    matching_candidates,
    matching_status,
    unmatched_prop_players,
    update_identity_override,
    verify_safe_identity_reviews,
    verify_identity_review,
    verify_selected_identity_reviews,
)
from ..services.espn import refresh_recent
from ..services.game_reconciliation import reconcile_games
from ..services.grading import grade_final_games
from ..services.grading_audit import grading_coverage
from ..services.evaluation_integrity import (
    capture_readiness_status,
    capture_self_check,
    evaluation_integrity_status,
    rebuild_evaluation_samples,
)
from ..services.hermes_agent import hermes_status, run_hermes_context_review
from ..services.hermes_edge_analysis import list_edge_analyses, run_edge_analysis
from ..services.injuries import (
    availability_review_queue,
    clear_review_statuses,
    expire_status_snapshot,
    injuries_status,
    injury_report_raw,
    manual_status,
    mark_review_statuses,
    refresh_injuries,
    update_status_snapshot,
)
from ..services.matchup_context import matchup_context_for_prop
from ..services.market_baseline import market_baseline_status, prospective_reliability, rebuild_market_baselines
from ..services.odds_api import estimate_refresh, refresh_game, refresh_today
from ..services.ops import daily_prep_status, refresh_current_board, run_daily_prep
from ..services.player_splits import player_logs, player_splits
from ..services.prop_context import prop_context
from ..services.projections import distribution_stub, project_prop, project_prop_v2
from ..services.context_adjustment_profiles import context_adjustment_status, rebuild_context_adjustment_profiles
from ..services.projection_v4 import project_v4_shadow, rebuild_v4, store_v4_shadow
from ..services.projection_v3_1 import rebuild_v3_1_shadows
from ..services.projection_v3_2 import rebuild_v3_2_shadows
from ..services.projection_v3_3 import rebuild_v3_3_shadows
from ..services.projection_v3_4 import rebuild_v3_4_shadows
from ..services.projection_v3_5 import rebuild_v3_5_shadows
from ..services.projection_v5 import rebuild_v5
from ..services.closing_lines import closing_lines_summary, compute_closing_lines
from ..services.model_quality import (
    calibration,
    clv_readiness,
    conviction_analytics,
    grouped_performance,
    model_quality_status,
    performance,
    probability_coverage,
    production_skill_check,
    projection_diagnostics,
)
from ..services.conviction_evaluation import conviction_evaluation_run
from ..services.model_quality_activation import activate_model_quality
from ..services.model_v4_quality import activate_v4, v3_v4_comparison, v4_validation
from ..services.model_v3_2_quality import slate_review, v3_2_validation
from ..services.model_v3_3_quality import game_environment_reliability, v3_3_validation
from ..services.model_v3_4_quality import game_shock_reliability, v3_4_validation
from ..services.model_v3_5_quality import rebound_price_reliability, v3_5_validation
from ..services.model_v5_quality import v3_v5_comparison, v5_validation
from ..services.credit_budget import credit_budget_status
from ..services.espn_game_odds import refresh_espn_game_context
from ..services.minutes_absence import minutes_absence_backtest
from ..services.rate_backtest import rate_backtest
from ..services.probability_calibration import (
    model_comparison,
    probability_calibration_status,
    rebuild_probability_calibration,
)
from ..services.notifications import dismiss_all, dismiss_notification, list_notifications, mark_all_read, mark_notification_read
from ..services.operator import operator_slate, run_operator_step
from ..services.pre_game_context import build_context_packet, context_status, pre_game_ai_review, pre_game_context_refresh
from ..services.readiness_repair import readiness_repair_plan, run_readiness_repair, watch_ready_edges_from_readiness
from ..services.reconciliation_audit import create_manual_link, reconciliation_audit, unlink_game
from ..services.source_coverage import source_coverage
from ..services.board_sources import activate_bovada_fallback, board_source_status, deactivate_bovada_fallback
from ..services.source_validation import capture_history, capture_sources, source_validation
from ..services.scheduler import (
    list_scheduler_jobs,
    list_scheduler_runs,
    run_daily_cycle,
    run_scheduler_job,
    scheduler_status,
    update_scheduler_job,
)
from ..services.storage import retention_plan
from ..services.team_context import team_context
from ..services.team_repair import repair_current_board_teams
from ..services.temporal import projection_cutoff
from ..services.odds_providers import BovadaExperimentalProvider
from ..services.watchlist import (
    archive_watchlist_item,
    create_watchlist_item,
    get_watchlist_item,
    list_watchlist_items,
    refresh_watchlist_item,
    refresh_watchlist_items,
    update_watchlist_item,
    watch_ready_edges,
    watchlist_history,
)
from ..services.queries import (
    dashboard,
    dashboard_grouped,
    game_detail,
    prop_detail,
    prop_evidence,
    projection_audit,
    results_summary,
    settings_status,
)


router = APIRouter()


class ManualPropIn(BaseModel):
    player_name: str
    home_team: str = "Manual Home"
    away_team: str = "Manual Away"
    bookmaker: str = "Manual"
    prop_type: str
    line_value: float
    over_price: int | None = None
    under_price: int | None = None


class WatchlistIn(BaseModel):
    prop_snapshot_id: int
    group_id: str | None = None
    watched_side: str | None = None
    watched_bookmaker: str | None = None
    notes: str | None = None
    note: str | None = None


class WatchlistUpdateIn(BaseModel):
    notes: str | None = None
    watched_side: str | None = None
    watched_bookmaker: str | None = None
    watched_line_value: float | None = None
    status: str | None = None


class WatchReadyEdgesIn(BaseModel):
    group_ids: list[str] | None = None
    all: bool = False


class ReadinessRepairRunIn(BaseModel):
    dry_run: bool = True
    actions: list[str] | None = None
    watch_ready_edges: bool = False


class ManualGameLinkIn(BaseModel):
    odds_game_id: int
    espn_game_id: int
    confidence: float = 1.0
    notes: str | None = None
    linked_by: str | None = "settings"


class ModelQualityActivateIn(BaseModel):
    auto_reconcile: bool = True
    compute_closing: bool = True
    grade_finals: bool = True
    refresh_board: bool = False
    market_mode: str | None = None
    include_h2h: bool | None = None
    force: bool = False
    dry_run: bool = False
    confirm_spend_quota: bool = False
    custom_markets: list[str] | None = None


class ProbabilityCalibrationRebuildIn(BaseModel):
    model_version: str = "player_history_v3"
    dry_run: bool = True


class ContextAdjustmentRebuildIn(BaseModel):
    model_version: str = "player_history_v3"
    dry_run: bool = True


class EvaluationSamplesRebuildIn(BaseModel):
    dry_run: bool = True
    sample_mode: str = "retrospective"


class MarketBaselineRebuildIn(BaseModel):
    dry_run: bool = True


class ModelV4RebuildIn(BaseModel):
    dry_run: bool = True


class ModelV31RebuildIn(BaseModel):
    dry_run: bool = True


class ConvictionEvaluationRunIn(BaseModel):
    watch_ready_edges: bool = False
    max_watch_count: int = 5
    min_conviction_score: float = 58
    labels: list[str] = Field(default_factory=lambda: ["lean", "play", "strong_play"])
    dry_run: bool = True
    selected_group_ids: list[str] | None = None
    max_candidates_per_game: int = 3


class PreGameContextRefreshIn(BaseModel):
    game_ids: list[int] | None = None
    include_ai: bool = True
    include_hermes: bool = False
    dry_run: bool = False
    refresh_injury_report: bool = False


class HermesContextReviewIn(BaseModel):
    game_ids: list[int] | None = None
    packet: dict[str, Any] | None = None
    dry_run: bool = False


class HermesEdgeAnalysisIn(BaseModel):
    prop_snapshot_id: int
    group_id: str | None = None
    watchlist_item_id: int | None = None
    dry_run: bool = False
    force_refresh: bool = False


class DailyPrepRunIn(BaseModel):
    refresh_board: bool = False
    refresh_injuries: bool = False
    verify_safe_identities: bool = False
    repair_teams: bool = False
    infer_availability: bool = False
    watch_ready_edges: bool = False
    market_mode: str | None = None
    include_h2h: bool | None = None
    force: bool = False
    dry_run: bool = False
    custom_markets: list[str] | None = None
    confirm_spend_quota: bool = False


class OddsRefreshIn(BaseModel):
    market_mode: str | None = None
    include_h2h: bool | None = None
    force: bool = False
    dry_run: bool = False
    custom_markets: list[str] | None = None
    confirm_spend_quota: bool = False


class OddsEstimateIn(BaseModel):
    market_mode: str | None = None
    event_count: int | None = None
    include_h2h: bool | None = None
    watchlist_only: bool = False
    custom_markets: list[str] | None = None
    force: bool = False


class SourceProbeIn(BaseModel):
    sport: str = "wnba"
    dry_run: bool = False
    max_events: int | None = None
    detail_events_only: bool = False
    store_raw: bool = True


class BovadaBoardFallbackIn(BaseModel):
    supplemental_run_id: int | None = None
    dry_run: bool = True
    confirm_experimental: bool = False


class SourceCaptureIn(BaseModel):
    cadence_slot: str = "manual"
    run_bovada: bool = True
    dry_run: bool = False
    max_events: int | None = None
    store_raw: bool = True
    notes: str | None = None


class SchedulerJobPatchIn(BaseModel):
    enabled: bool | None = None
    schedule_type: str | None = None
    interval_minutes: int | None = None
    run_window_start: str | None = None
    run_window_end: str | None = None
    config: dict[str, Any] | None = None


class SchedulerJobRunIn(BaseModel):
    force: bool = False
    dry_run: bool = False
    confirm_spend_quota: bool = False
    config_override: dict[str, Any] | None = None


class SchedulerDailyCycleIn(BaseModel):
    dry_run: bool = True
    mode: str | None = None
    no_paid_calls: bool = False
    include_trusted_odds: bool = False
    include_supplemental_sources: bool | None = None
    include_bovada_capture: bool = False
    include_local_jobs: bool = True
    force: bool = False
    confirm_spend_quota: bool = False


class VerifySelectedIn(BaseModel):
    prop_player_ids: list[int]
    verified_by: str | None = "settings"


class AvailabilityMarkSelectedIn(BaseModel):
    prop_player_ids: list[int]
    status: str
    note: str | None = None
    expires_at: str | None = None
    status_scope: str | None = None


class AvailabilityClearSelectedIn(BaseModel):
    prop_player_ids: list[int]


class GradeIn(BaseModel):
    prop_snapshot_id: int
    actual_value: float
    closing_line: float | None = None
    closing_price: int | None = None


class MatchingOverrideIn(BaseModel):
    prop_player_id: int | None = None
    prop_player_name: str | None = None
    prop_team_name: str | None = None
    stats_source_id: str
    stats_player_id: int | None = None
    stats_player_name: str | None = None
    verified_by: str | None = None
    notes: str | None = None


class MatchingOverrideUpdateIn(BaseModel):
    prop_player_id: int | None = None
    prop_player_name: str | None = None
    prop_team_name: str | None = None
    stats_source_id: str | None = None
    stats_player_id: int | None = None
    stats_player_name: str | None = None
    verified_by: str | None = None
    notes: str | None = None


class ManualInjuryIn(BaseModel):
    player_name: str
    team: str | None = None
    team_name: str | None = None
    status: str
    injury_description: str | None = None
    note: str | None = None
    report_date: str | None = None
    game_id: int | None = None
    expires_at: str | None = None
    status_scope: str | None = None


class ManualInjuryUpdateIn(BaseModel):
    status: str | None = None
    injury_description: str | None = None
    note: str | None = None
    report_date: str | None = None
    game_id: int | None = None
    fetched_at: str | None = None
    expires_at: str | None = None
    expired_at: str | None = None
    status_scope: str | None = None


class VerifyIdentityIn(BaseModel):
    verified_by: str | None = "settings"


class OperatorRunStepIn(BaseModel):
    step: str
    dry_run: bool = True
    confirm_spend_quota: bool = False
    selected_group_ids: list[str] | None = None
    selected_game_ids: list[int] | None = None
    include_game_context: bool = True
    max_watch_count: int = 5
    max_candidates_per_game: int = 3


@router.get("/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "service": "prop-commander-api"}


@router.get("/dashboard")
async def get_dashboard(include_secondary: bool = Query(False)) -> dict[str, Any]:
    return dashboard(include_secondary=include_secondary)


@router.get("/dashboard/grouped")
async def get_dashboard_grouped(include_secondary: bool = Query(False)) -> dict[str, Any]:
    return dashboard_grouped(include_secondary=include_secondary)


@router.get("/operator/slate")
async def get_operator_slate() -> dict[str, Any]:
    return await operator_slate()


@router.post("/operator/run-step")
async def post_operator_run_step(payload: OperatorRunStepIn) -> dict[str, Any]:
    try:
        return await run_operator_step(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        detail: Any = str(exc)
        if len(exc.args) > 1:
            detail = {"message": str(exc.args[0]), **(exc.args[1] if isinstance(exc.args[1], dict) else {})}
        raise HTTPException(status_code=500, detail=detail) from exc


def _odds_payload(payload: OddsRefreshIn | DailyPrepRunIn | ModelQualityActivateIn | None) -> dict[str, Any]:
    if payload is None:
        return {}
    return {
        "market_mode": payload.market_mode,
        "include_h2h": payload.include_h2h,
        "force": payload.force,
        "dry_run": payload.dry_run,
        "custom_markets": payload.custom_markets or [],
        "confirm_spend_quota": bool(getattr(payload, "confirm_spend_quota", False)),
    }


@router.post("/ops/refresh-current-board")
async def post_refresh_current_board(payload: OddsRefreshIn | None = None) -> dict[str, Any]:
    return await refresh_current_board(_odds_payload(payload))


@router.get("/ops/daily-prep")
async def get_daily_prep() -> dict[str, Any]:
    return daily_prep_status()


@router.post("/ops/daily-prep/run")
async def post_daily_prep_run(payload: DailyPrepRunIn) -> dict[str, Any]:
    return await run_daily_prep(
        refresh_board=payload.refresh_board,
        refresh_injury_report=payload.refresh_injuries,
        verify_safe_identities=payload.verify_safe_identities,
        repair_teams=payload.repair_teams,
        infer_availability=payload.infer_availability,
        watch_ready=payload.watch_ready_edges,
        odds_options=_odds_payload(payload),
    )


@router.post("/ops/repair-current-board-teams")
async def post_repair_current_board_teams() -> dict[str, Any]:
    return repair_current_board_teams()


@router.get("/readiness/repair-plan")
async def get_readiness_repair_plan() -> dict[str, Any]:
    return readiness_repair_plan()


@router.post("/readiness/repair/run")
async def post_readiness_repair_run(payload: ReadinessRepairRunIn | None = None) -> dict[str, Any]:
    payload = payload or ReadinessRepairRunIn()
    return run_readiness_repair(
        dry_run=payload.dry_run,
        actions=payload.actions,
        watch_ready=payload.watch_ready_edges,
    )


@router.post("/readiness/watch-ready-edges")
async def post_readiness_watch_ready_edges(payload: WatchReadyEdgesIn) -> dict[str, Any]:
    return watch_ready_edges_from_readiness(group_ids=payload.group_ids, all_ready=payload.all)


@router.get("/context/status")
async def get_context_status() -> dict[str, Any]:
    return context_status()


@router.get("/context/matchup/{prop_snapshot_id}")
async def get_matchup_context(prop_snapshot_id: int, as_of: str | None = Query(None)) -> dict[str, Any]:
    detail = prop_detail(prop_snapshot_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Prop not found.")
    return matchup_context_for_prop(detail, as_of=as_of)


@router.get("/hermes/status")
async def get_hermes_status() -> dict[str, Any]:
    return await hermes_status()


@router.post("/hermes/context-review")
async def post_hermes_context_review(payload: HermesContextReviewIn | None = None) -> dict[str, Any]:
    payload = payload or HermesContextReviewIn()
    packet = payload.packet or build_context_packet(payload.game_ids)["packet"]
    if payload.dry_run:
        return {
            "dry_run": True,
            "status": "planned",
            "packet": packet,
            "warnings": ["Dry run only; Hermes was not called."],
        }
    return await run_hermes_context_review(packet)


@router.post("/hermes/edge-analysis")
async def post_hermes_edge_analysis(payload: HermesEdgeAnalysisIn) -> dict[str, Any]:
    try:
        return await run_edge_analysis(
            prop_snapshot_id=payload.prop_snapshot_id,
            group_id=payload.group_id,
            watchlist_item_id=payload.watchlist_item_id,
            dry_run=payload.dry_run,
            force_refresh=payload.force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/hermes/edge-analyses")
async def get_hermes_edge_analyses(
    prop_snapshot_id: int | None = Query(default=None),
    group_id: str | None = Query(default=None),
    watchlist_item_id: int | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    return list_edge_analyses(
        prop_snapshot_id=prop_snapshot_id,
        group_id=group_id,
        watchlist_item_id=watchlist_item_id,
        limit=limit,
    )


@router.post("/context/pre-game-refresh")
async def post_pre_game_context_refresh(payload: PreGameContextRefreshIn | None = None) -> dict[str, Any]:
    payload = payload or PreGameContextRefreshIn()
    return await pre_game_context_refresh(
        game_ids=payload.game_ids,
        include_ai=payload.include_ai,
        include_hermes=payload.include_hermes,
        dry_run=payload.dry_run,
        refresh_injury_report=payload.refresh_injury_report,
    )


@router.post("/context/pre-game-ai-review")
async def post_pre_game_ai_review(payload: PreGameContextRefreshIn | None = None) -> dict[str, Any]:
    payload = payload or PreGameContextRefreshIn()
    return await pre_game_ai_review(game_ids=payload.game_ids, dry_run=payload.dry_run)


@router.get("/scheduler/status")
async def get_scheduler_status() -> dict[str, Any]:
    return scheduler_status()


@router.get("/scheduler/jobs")
async def get_scheduler_jobs() -> dict[str, Any]:
    return list_scheduler_jobs()


@router.patch("/scheduler/jobs/{job_name}")
async def patch_scheduler_job(job_name: str, payload: SchedulerJobPatchIn) -> dict[str, Any]:
    try:
        return update_scheduler_job(job_name, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/scheduler/jobs/{job_name}/run")
async def post_scheduler_job_run(job_name: str, payload: SchedulerJobRunIn | None = None) -> dict[str, Any]:
    payload = payload or SchedulerJobRunIn()
    try:
        return await run_scheduler_job(
            job_name,
            force=payload.force,
            dry_run=payload.dry_run,
            config_override={
                **(payload.config_override or {}),
                "confirm_spend_quota": payload.confirm_spend_quota,
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/scheduler/runs")
async def get_scheduler_runs(
    job_name: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(50),
) -> dict[str, Any]:
    return list_scheduler_runs(job_name=job_name, status=status, limit=limit)


@router.post("/scheduler/run-daily-cycle")
async def post_scheduler_daily_cycle(payload: SchedulerDailyCycleIn | None = None) -> dict[str, Any]:
    payload = payload or SchedulerDailyCycleIn()
    return await run_daily_cycle(
        dry_run=payload.dry_run,
        mode=payload.mode or "standard",
        no_paid_calls=payload.no_paid_calls,
        include_trusted_odds=payload.include_trusted_odds,
        include_supplemental_sources=payload.include_supplemental_sources if payload.include_supplemental_sources is not None else payload.include_bovada_capture,
        include_local_jobs=payload.include_local_jobs,
        force=payload.force,
        confirm_spend_quota=payload.confirm_spend_quota,
    )


@router.get("/notifications")
async def get_notifications(
    unread_only: bool = Query(False),
    category: str | None = Query(None),
    level: str | None = Query(None),
    limit: int = Query(50),
) -> dict[str, Any]:
    return list_notifications(unread_only=unread_only, category=category, level=level, limit=limit)


@router.post("/notifications/{notification_id}/read")
async def post_notification_read(notification_id: int) -> dict[str, Any]:
    notification = mark_notification_read(notification_id)
    if not notification:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"notification": notification}


@router.post("/notifications/read-all")
async def post_notifications_read_all() -> dict[str, Any]:
    return mark_all_read()


@router.post("/notifications/{notification_id}/dismiss")
async def post_notification_dismiss(notification_id: int) -> dict[str, Any]:
    notification = dismiss_notification(notification_id)
    if not notification:
        raise HTTPException(status_code=404, detail="Notification not found")
    return {"notification": notification}


@router.post("/notifications/dismiss-all")
async def post_notifications_dismiss_all() -> dict[str, Any]:
    return dismiss_all()


@router.get("/storage/retention-plan")
async def get_storage_retention_plan(
    keep_raw_days: int = Query(14),
    keep_supplemental_days: int = Query(30),
    keep_scheduler_runs_days: int = Query(30),
) -> dict[str, Any]:
    return retention_plan(
        keep_raw_days=keep_raw_days,
        keep_supplemental_days=keep_supplemental_days,
        keep_scheduler_runs_days=keep_scheduler_runs_days,
    )


@router.post("/odds/estimate-refresh")
async def post_odds_estimate_refresh(payload: OddsEstimateIn | None = None) -> dict[str, Any]:
    body = payload.model_dump() if payload else {}
    if body.get("watchlist_only"):
        body["market_mode"] = "watchlist_only"
    return estimate_refresh(body)


@router.post("/refresh/today")
async def post_refresh_today(payload: OddsRefreshIn | None = None) -> dict[str, Any]:
    try:
        return await refresh_today(_odds_payload(payload))
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Data refresh failed: {exc}") from exc


@router.post("/refresh/game/{game_id}")
async def post_refresh_game(game_id: int, payload: OddsRefreshIn | None = None) -> dict[str, Any]:
    try:
        return await refresh_game(game_id, _odds_payload(payload))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Game refresh failed: {exc}") from exc


@router.post("/games/reconcile")
async def post_games_reconcile() -> dict[str, Any]:
    return reconcile_games()


@router.get("/reconciliation/audit")
async def get_reconciliation_audit() -> dict[str, Any]:
    return reconciliation_audit()


@router.get("/sources/coverage")
async def get_sources_coverage() -> dict[str, Any]:
    return source_coverage()


@router.post("/sources/bovada/probe")
async def post_bovada_probe(payload: SourceProbeIn | None = None) -> dict[str, Any]:
    payload = payload or SourceProbeIn()
    result = await BovadaExperimentalProvider().probe(
        sport=payload.sport,
        dry_run=payload.dry_run,
        max_events=payload.max_events,
        detail_events_only=payload.detail_events_only,
        store_raw=payload.store_raw,
    )
    return result.to_dict()


@router.get("/sources/bovada/board-fallback")
async def get_bovada_board_fallback() -> dict[str, Any]:
    return board_source_status()


@router.post("/sources/bovada/board-fallback/activate")
async def post_bovada_board_fallback(payload: BovadaBoardFallbackIn | None = None) -> dict[str, Any]:
    payload = payload or BovadaBoardFallbackIn()
    try:
        return activate_bovada_fallback(
            supplemental_run_id=payload.supplemental_run_id,
            dry_run=payload.dry_run,
            confirm_experimental=payload.confirm_experimental,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/sources/bovada/board-fallback/deactivate")
async def post_deactivate_bovada_board_fallback() -> dict[str, Any]:
    return deactivate_bovada_fallback()


@router.post("/sources/capture")
async def post_sources_capture(payload: SourceCaptureIn | None = None) -> dict[str, Any]:
    payload = payload or SourceCaptureIn()
    return await capture_sources(payload.model_dump())


@router.get("/sources/capture-history")
async def get_sources_capture_history(source: str = Query("bovada_experimental"), days: int = Query(7), limit: int = Query(50)) -> dict[str, Any]:
    return capture_history(source=source, days=days, limit=limit)


@router.get("/sources/validation")
async def get_sources_validation(days: int = Query(7)) -> dict[str, Any]:
    return source_validation(days=days)


@router.post("/reconciliation/link")
async def post_reconciliation_link(payload: ManualGameLinkIn) -> dict[str, Any]:
    try:
        return create_manual_link(
            odds_game_id=payload.odds_game_id,
            espn_game_id=payload.espn_game_id,
            confidence=payload.confidence,
            notes=payload.notes,
            linked_by=payload.linked_by,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/reconciliation/link/{link_id}")
async def delete_reconciliation_link(link_id: int) -> dict[str, Any]:
    unlinked = unlink_game(link_id)
    if unlinked is None:
        raise HTTPException(status_code=404, detail="Game link not found.")
    return {"unlinked": True, "link": unlinked}


@router.get("/games/{game_id}")
async def get_game(game_id: int) -> dict[str, Any]:
    detail = game_detail(game_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Game not found.")
    return detail


@router.get("/props/{prop_snapshot_id}")
async def get_prop(prop_snapshot_id: int) -> dict[str, Any]:
    detail = prop_detail(prop_snapshot_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Prop not found.")
    return detail


@router.get("/props/{prop_snapshot_id}/evidence")
async def get_prop_evidence(prop_snapshot_id: int) -> dict[str, Any]:
    evidence = prop_evidence(prop_snapshot_id)
    if evidence is None:
        raise HTTPException(status_code=404, detail="Prop not found.")
    return evidence


@router.post("/props/{prop_snapshot_id}/analyze-ai")
async def post_analyze_prop(prop_snapshot_id: int) -> dict[str, Any]:
    try:
        return await analyze_prop(prop_snapshot_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"AI analysis failed: {exc}") from exc


@router.post("/props/manual")
async def post_manual_prop(payload: ManualPropIn) -> dict[str, Any]:
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO games(source, source_event_id, home_team, away_team, status)
            VALUES ('manual', ?, ?, ?, 'manual')
            ON CONFLICT(source, source_event_id) DO UPDATE SET home_team=excluded.home_team, away_team=excluded.away_team
            """,
            (f"{payload.away_team}-{payload.home_team}", payload.home_team, payload.away_team),
        )
        game = conn.execute(
            "SELECT id FROM games WHERE source='manual' AND source_event_id = ?",
            (f"{payload.away_team}-{payload.home_team}",),
        ).fetchone()
        conn.execute("INSERT OR IGNORE INTO players(name, sport) VALUES (?, 'WNBA')", (payload.player_name,))
        player = conn.execute(
            "SELECT id FROM players WHERE name = ? AND sport = 'WNBA' AND team_id IS NULL",
            (payload.player_name,),
        ).fetchone()
        cur = conn.execute(
            """
            INSERT INTO player_prop_snapshots(
              source, bookmaker, game_id, player_id, prop_type, line_value, over_price, under_price, market_key
            )
            VALUES ('manual', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.bookmaker,
                game["id"],
                player["id"],
                payload.prop_type,
                payload.line_value,
                payload.over_price,
                payload.under_price,
                payload.prop_type,
            ),
        )
        prop_snapshot_id = int(cur.lastrowid)
        snapshot = dict(conn.execute("SELECT * FROM player_prop_snapshots WHERE id = ?", (prop_snapshot_id,)).fetchone())
        cutoff = projection_cutoff(snapshot)["feature_cutoff"]
        context = prop_context(snapshot, as_of=cutoff)
        projection = project_prop(snapshot, context=context)
        shadow_v2 = project_prop_v2(snapshot, context=context)
        shadow_v4 = project_v4_shadow(snapshot, context=context)
        pcur = conn.execute(
            """
            INSERT INTO prop_projections(
              prop_snapshot_id, model_version, projected_mean, projected_median, prob_over,
              prob_under, fair_line, confidence, inputs_hash, projected_minutes,
              season_rate, last5_rate, last10_rate, probability_more, probability_less,
              raw_probability_more, raw_probability_less,
              empirical_probability_more, empirical_probability_less,
              calibrated_probability_more, calibrated_probability_less,
              probability_calibration_profile_id,
              as_of_time, feature_cutoff_time, feature_set_version,
              source_sync_run_id, context_snapshot_json,
              drivers_json, risks_json, missing_data_json, evidence_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                projection.raw_probability_more,
                projection.raw_probability_less,
                projection.empirical_probability_more,
                projection.empirical_probability_less,
                projection.calibrated_probability_more,
                projection.calibrated_probability_less,
                projection.probability_calibration_profile_id,
                (projection.evidence.get("projection_provenance") or {}).get("as_of"),
                (projection.evidence.get("projection_provenance") or {}).get("feature_cutoff"),
                (projection.evidence.get("projection_provenance") or {}).get("feature_set_version"),
                snapshot.get("sync_run_id"),
                json_dumps(context),
                json_dumps(projection.drivers),
                json_dumps(projection.risks),
                json_dumps(projection.missing_data),
                json_dumps(projection.evidence),
            ),
        )
        projection_id = int(pcur.lastrowid)
        if shadow_v2 is not None:
            conn.execute(
                """
                INSERT INTO shadow_projection_snapshots(
                  prop_snapshot_id, model_version, projected_mean, probability_more,
                  probability_less, confidence, label, side, evidence_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prop_snapshot_id,
                    shadow_v2.model_version,
                    shadow_v2.projected_mean,
                    shadow_v2.probability_more,
                    shadow_v2.probability_less,
                    shadow_v2.confidence,
                    shadow_v2.label,
                    shadow_v2.side,
                    json_dumps(shadow_v2.evidence),
                ),
            )
        store_v4_shadow(prop_snapshot_id, shadow_v4, conn=conn)
        conn.execute(
            "INSERT INTO recommendations(projection_id, label, side, quick_reason, drivers_json, risks_json) VALUES (?, ?, ?, ?, ?, ?)",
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
            "INSERT INTO simulation_outputs(projection_id, distribution_json) VALUES (?, ?)",
            (projection_id, json_dumps(distribution_stub(projection.projected_mean, payload.line_value, payload.prop_type))),
        )
    return {"prop_snapshot_id": prop_snapshot_id}


@router.get("/watchlist")
async def get_watchlist(include_archived: bool = Query(False)) -> dict[str, Any]:
    return list_watchlist_items(include_archived=include_archived)


@router.post("/watchlist")
async def post_watchlist(payload: WatchlistIn) -> dict[str, Any]:
    try:
        return create_watchlist_item(
            prop_snapshot_id=payload.prop_snapshot_id,
            group_id=payload.group_id,
            watched_side=payload.watched_side,
            watched_bookmaker=payload.watched_bookmaker,
            notes=payload.notes if payload.notes is not None else payload.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/watchlist/watch-ready-edges")
async def post_watch_ready_edges(payload: WatchReadyEdgesIn) -> dict[str, Any]:
    return watch_ready_edges(group_ids=payload.group_ids, all_ready=payload.all)


@router.patch("/watchlist/{item_id}")
async def patch_watchlist_item(item_id: int, payload: WatchlistUpdateIn) -> dict[str, Any]:
    updated = update_watchlist_item(item_id, payload.model_dump(exclude_unset=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found.")
    return updated


@router.delete("/watchlist/{item_id}")
async def delete_watchlist_item(item_id: int) -> dict[str, Any]:
    archived = archive_watchlist_item(item_id)
    if archived is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found.")
    return {"archived": True, "item": archived}


@router.post("/watchlist/{item_id}/refresh")
async def post_watchlist_item_refresh(item_id: int) -> dict[str, Any]:
    refreshed = refresh_watchlist_item(item_id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found.")
    return refreshed


@router.post("/watchlist/refresh")
async def post_watchlist_refresh() -> dict[str, Any]:
    return refresh_watchlist_items()


@router.get("/watchlist/{item_id}/history")
async def get_watchlist_history(item_id: int) -> dict[str, Any]:
    history = watchlist_history(item_id)
    if history is None:
        raise HTTPException(status_code=404, detail="Watchlist item not found.")
    return history


@router.post("/grade")
async def post_grade(payload: GradeIn) -> dict[str, Any]:
    detail = prop_detail(payload.prop_snapshot_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Prop not found.")
    side = detail["side"]
    line = float(detail["line_value"])
    if payload.actual_value == line:
        result = "push"
    elif side == "MORE":
        result = "hit" if payload.actual_value > line else "miss"
    elif side == "LESS":
        result = "hit" if payload.actual_value < line else "miss"
    else:
        result = "tracked"
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO outcomes(prop_snapshot_id, actual_value, result, closing_line, closing_price, graded_at)
            VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            """,
            (payload.prop_snapshot_id, payload.actual_value, result, payload.closing_line, payload.closing_price),
        )
    return {"outcome_id": int(cur.lastrowid), "result": result}


@router.post("/stats/refresh/recent")
async def post_stats_refresh_recent(days: int = Query(45, ge=1, le=45)) -> dict[str, Any]:
    result = await refresh_recent(days=days)
    unmatched = unmatched_prop_players()
    result["unmatched_prop_players"] = unmatched[:50]
    result["unmatched_prop_player_count"] = len(unmatched)
    return result


@router.get("/players/{player_id}/logs")
async def get_player_logs(player_id: int, limit: int = Query(20, ge=1, le=80), as_of: str | None = Query(None)) -> dict[str, Any]:
    return {"player_id": player_id, "as_of": as_of, "logs": player_logs(player_id, limit=limit, as_of=as_of)}


@router.get("/players/{player_id}/splits")
async def get_player_splits(player_id: int, as_of: str | None = Query(None)) -> dict[str, Any]:
    return player_splits(player_id, as_of=as_of)


@router.post("/results/grade-final-games")
async def post_grade_final_games() -> dict[str, Any]:
    return grade_final_games()


@router.get("/results/coverage")
async def get_results_coverage() -> dict[str, Any]:
    return grading_coverage()


@router.post("/lines/compute-closing")
async def post_compute_closing_lines(
    game_id: int | None = Query(None),
    sync_run_id: int | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    dry_run: bool = Query(False),
) -> dict[str, Any]:
    return compute_closing_lines(
        {
            "game_id": game_id,
            "sync_run_id": sync_run_id,
            "date_from": date_from,
            "date_to": date_to,
            "dry_run": dry_run,
        }
    )


@router.get("/lines/closing")
async def get_closing_lines(
    game_id: int | None = Query(None),
    sync_run_id: int | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
) -> dict[str, Any]:
    return closing_lines_summary(
        {
            "game_id": game_id,
            "sync_run_id": sync_run_id,
            "date_from": date_from,
            "date_to": date_to,
        }
    )


@router.get("/matching/status")
async def get_matching_status() -> dict[str, Any]:
    return matching_status()


@router.post("/matching/override")
async def post_matching_override(payload: MatchingOverrideIn) -> dict[str, Any]:
    try:
        return create_identity_override(**payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/matching/candidates")
async def get_matching_candidates(
    name: str | None = Query(None),
    team: str | None = Query(None),
    limit: int = Query(25, ge=1, le=100),
) -> dict[str, Any]:
    return {"candidates": matching_candidates(name=name, team=team, limit=limit)}


@router.get("/matching/review-queue")
async def get_matching_review_queue() -> dict[str, Any]:
    return identity_review_queue()


@router.post("/matching/review/{prop_player_id}/verify")
async def post_matching_review_verify(prop_player_id: int, payload: VerifyIdentityIn | None = None) -> dict[str, Any]:
    try:
        return verify_identity_review(prop_player_id, verified_by=(payload.verified_by if payload else "settings"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/matching/review/verify-safe")
async def post_matching_review_verify_safe() -> dict[str, Any]:
    return verify_safe_identity_reviews(verified_by="settings_bulk")


@router.post("/matching/review/verify-selected")
async def post_matching_review_verify_selected(payload: VerifySelectedIn) -> dict[str, Any]:
    return verify_selected_identity_reviews(payload.prop_player_ids, verified_by=payload.verified_by)


@router.post("/matching/overrides")
async def post_matching_overrides(payload: MatchingOverrideIn) -> dict[str, Any]:
    return await post_matching_override(payload)


@router.put("/matching/overrides/{override_id}")
async def put_matching_override(override_id: int, payload: MatchingOverrideUpdateIn) -> dict[str, Any]:
    updated = update_identity_override(override_id, **payload.model_dump(exclude_unset=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="Identity override not found.")
    return updated


@router.delete("/matching/overrides/{override_id}")
async def delete_matching_override_route(override_id: int) -> dict[str, Any]:
    deleted = delete_identity_override(override_id)
    if deleted is None:
        raise HTTPException(status_code=404, detail="Identity override not found.")
    return {"deleted": True, "override": deleted}


@router.post("/matching/rebuild")
async def post_matching_rebuild() -> dict[str, Any]:
    return matching_status()


@router.post("/injuries/refresh")
async def post_injuries_refresh() -> dict[str, Any]:
    return await refresh_injuries()


@router.post("/injuries/infer-current-board-availability")
async def post_infer_current_board_availability() -> dict[str, Any]:
    return infer_current_board_availability()


@router.post("/injuries/manual")
async def post_injuries_manual(payload: ManualInjuryIn) -> dict[str, Any]:
    return manual_status(payload.model_dump())


@router.get("/injuries/status")
async def get_injuries_status() -> dict[str, Any]:
    return injuries_status()


@router.get("/injuries/review-queue")
async def get_injuries_review_queue() -> dict[str, Any]:
    return availability_review_queue()


@router.post("/injuries/review/mark-selected")
async def post_injuries_review_mark_selected(payload: AvailabilityMarkSelectedIn) -> dict[str, Any]:
    return mark_review_statuses(
        prop_player_ids=payload.prop_player_ids,
        status=payload.status,
        note=payload.note,
        expires_at=payload.expires_at,
        status_scope=payload.status_scope,
    )


@router.post("/injuries/review/clear-selected")
async def post_injuries_review_clear_selected(payload: AvailabilityClearSelectedIn) -> dict[str, Any]:
    return clear_review_statuses(payload.prop_player_ids)


@router.get("/injuries/reports/{report_id}/raw")
async def get_injury_report_raw(report_id: int) -> dict[str, Any]:
    report = injury_report_raw(report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Injury report not found.")
    return report


@router.put("/injuries/statuses/{status_id}")
async def put_injury_status(status_id: int, payload: ManualInjuryUpdateIn) -> dict[str, Any]:
    updated = update_status_snapshot(status_id, payload.model_dump(exclude_unset=True))
    if updated is None:
        raise HTTPException(status_code=404, detail="Injury status not found.")
    return updated


@router.post("/injuries/statuses/{status_id}/expire")
async def post_expire_injury_status(status_id: int) -> dict[str, Any]:
    expired = expire_status_snapshot(status_id)
    if expired is None:
        raise HTTPException(status_code=404, detail="Injury status not found.")
    return expired


@router.get("/context/teams/{team_id}")
async def get_team_context(team_id: int, as_of: str | None = Query(None)) -> dict[str, Any]:
    return team_context(team_id, as_of=as_of)


@router.get("/projections/audit")
async def get_projection_audit() -> dict[str, Any]:
    return projection_audit()


@router.get("/model-quality/calibration")
async def get_model_quality_calibration(
    market_type: str | None = Query(None),
    recommendation: str | None = Query(None),
    readiness: str | None = Query(None),
    model_version: str | None = Query(None),
    min_count: int = Query(10, ge=1, le=500),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
) -> dict[str, Any]:
    return calibration(
        {
            "market_type": market_type,
            "recommendation": recommendation,
            "readiness": readiness,
            "model_version": model_version,
            "min_count": min_count,
            "date_from": date_from,
            "date_to": date_to,
        }
    )


@router.get("/model-quality/performance")
async def get_model_quality_performance(
    market_type: str | None = Query(None),
    recommendation: str | None = Query(None),
    readiness: str | None = Query(None),
    model_version: str | None = Query(None),
    min_count: int = Query(10, ge=1, le=500),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
) -> dict[str, Any]:
    return performance(
        {
            "market_type": market_type,
            "recommendation": recommendation,
            "readiness": readiness,
            "model_version": model_version,
            "min_count": min_count,
            "date_from": date_from,
            "date_to": date_to,
        }
    )


@router.get("/model-quality/grouped-performance")
async def get_model_quality_grouped_performance(
    market_type: str | None = Query(None),
    recommendation: str | None = Query(None),
    model_version: str | None = Query(None),
    min_count: int = Query(10, ge=1, le=500),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    counterfactual: bool = Query(False),
) -> dict[str, Any]:
    return grouped_performance(
        {
            "market_type": market_type,
            "recommendation": recommendation,
            "model_version": model_version,
            "min_count": min_count,
            "date_from": date_from,
            "date_to": date_to,
            "counterfactual": counterfactual,
        }
    )


@router.get("/model-quality/projection-diagnostics")
async def get_model_quality_projection_diagnostics(
    market_type: str | None = Query(None),
    model_version: str | None = Query(None),
    min_count: int = Query(10, ge=1, le=500),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
) -> dict[str, Any]:
    return projection_diagnostics(
        {
            "market_type": market_type,
            "model_version": model_version,
            "min_count": min_count,
            "date_from": date_from,
            "date_to": date_to,
        }
    )


@router.get("/model-quality/probability-calibration")
async def get_probability_calibration(model_version: str | None = Query(None)) -> dict[str, Any]:
    return probability_calibration_status(model_version=model_version)


@router.get("/model-quality/context-adjustments")
async def get_context_adjustments(model_version: str = Query("player_history_v3")) -> dict[str, Any]:
    return context_adjustment_status(model_version=model_version)


@router.get("/model-quality/evaluation-integrity")
async def get_model_quality_evaluation_integrity() -> dict[str, Any]:
    return evaluation_integrity_status()


@router.get("/model-quality/capture-self-check")
async def get_model_quality_capture_self_check(sync_run_id: int | None = None) -> dict[str, Any]:
    return capture_self_check(sync_run_id)


@router.get("/model-quality/capture-readiness")
async def get_model_quality_capture_readiness() -> dict[str, Any]:
    return capture_readiness_status()


@router.get("/model-quality/production-skill")
async def get_model_quality_production_skill() -> dict[str, Any]:
    return production_skill_check()


@router.get("/model-quality/rate-backtest")
async def get_model_quality_rate_backtest(min_prior_games: int = 8) -> dict[str, Any]:
    return rate_backtest(min_prior_games=max(1, min_prior_games))


@router.get("/model-quality/minutes-absence-backtest")
async def get_model_quality_minutes_absence_backtest() -> dict[str, Any]:
    return minutes_absence_backtest()


@router.get("/odds/credit-budget")
async def get_odds_credit_budget() -> dict[str, Any]:
    return credit_budget_status()


@router.post("/context/refresh-game-odds")
async def post_context_refresh_game_odds(days_ahead: int = 1) -> dict[str, Any]:
    """Free spread and total from ESPN. Spends no Odds API credits."""
    return await refresh_espn_game_context(days_ahead=max(0, days_ahead))


@router.get("/model-quality/market-baseline")
async def get_model_quality_market_baseline() -> dict[str, Any]:
    return market_baseline_status()


@router.get("/model-quality/prospective-reliability")
async def get_model_quality_prospective_reliability() -> dict[str, Any]:
    return prospective_reliability()


@router.post("/model-quality/market-baseline/rebuild")
async def post_model_quality_market_baseline_rebuild(
    payload: MarketBaselineRebuildIn | None = None,
) -> dict[str, Any]:
    return rebuild_market_baselines(dry_run=(payload or MarketBaselineRebuildIn()).dry_run)


@router.post("/model-training/v4/rebuild")
async def post_model_training_v4_rebuild(payload: ModelV4RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v4(dry_run=(payload or ModelV4RebuildIn()).dry_run)


@router.post("/model-training/v3-1/rebuild")
async def post_model_training_v3_1_rebuild(payload: ModelV31RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v3_1_shadows(dry_run=(payload or ModelV31RebuildIn()).dry_run)


@router.post("/model-training/v3-2/rebuild")
async def post_model_training_v3_2_rebuild(payload: ModelV31RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v3_2_shadows(dry_run=(payload or ModelV31RebuildIn()).dry_run)


@router.get("/model-quality/v3-2-validation")
async def get_model_quality_v3_2_validation() -> dict[str, Any]:
    return v3_2_validation()


@router.post("/model-training/v3-3/rebuild")
async def post_model_training_v3_3_rebuild(payload: ModelV31RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v3_3_shadows(dry_run=(payload or ModelV31RebuildIn()).dry_run)


@router.get("/model-quality/v3-3-validation")
async def get_model_quality_v3_3_validation() -> dict[str, Any]:
    return v3_3_validation()


@router.post("/model-training/v3-4/rebuild")
async def post_model_training_v3_4_rebuild(payload: ModelV31RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v3_4_shadows(dry_run=(payload or ModelV31RebuildIn()).dry_run)


@router.get("/model-quality/v3-4-validation")
async def get_model_quality_v3_4_validation() -> dict[str, Any]:
    return v3_4_validation()


@router.get("/model-quality/game-shock-reliability")
async def get_model_quality_game_shock_reliability() -> dict[str, Any]:
    return game_shock_reliability()


@router.post("/model-training/v3-5/rebuild")
async def post_model_training_v3_5_rebuild(payload: ModelV31RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v3_5_shadows(dry_run=(payload or ModelV31RebuildIn()).dry_run)


@router.get("/model-quality/v3-5-validation")
async def get_model_quality_v3_5_validation() -> dict[str, Any]:
    return v3_5_validation()


@router.get("/model-quality/rebound-price-reliability")
async def get_model_quality_rebound_price_reliability() -> dict[str, Any]:
    return rebound_price_reliability()


@router.get("/model-quality/game-environment-reliability")
async def get_model_quality_game_environment_reliability() -> dict[str, Any]:
    return game_environment_reliability()


@router.get("/model-quality/slate-review")
async def get_model_quality_slate_review(game_date: str = Query(...)) -> dict[str, Any]:
    try:
        return slate_review(game_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/model-quality/v4-validation")
async def get_model_quality_v4_validation() -> dict[str, Any]:
    return v4_validation()


@router.post("/model-training/v5/rebuild")
async def post_model_training_v5_rebuild(payload: ModelV4RebuildIn | None = None) -> dict[str, Any]:
    return rebuild_v5(dry_run=(payload or ModelV4RebuildIn()).dry_run)


@router.get("/model-quality/v5-validation")
async def get_model_quality_v5_validation() -> dict[str, Any]:
    return v5_validation()


@router.get("/model-quality/v3-v5-comparison")
async def get_model_quality_v3_v5_comparison() -> dict[str, Any]:
    return v3_v5_comparison()


@router.get("/model-quality/v3-v4-comparison")
async def get_model_quality_v3_v4_comparison() -> dict[str, Any]:
    return v3_v4_comparison()


@router.post("/model-training/v4/activate")
async def post_model_training_v4_activate() -> dict[str, Any]:
    try:
        return activate_v4()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/model-quality/evaluation-integrity/rebuild")
async def post_model_quality_evaluation_integrity_rebuild(
    payload: EvaluationSamplesRebuildIn | None = None,
) -> dict[str, Any]:
    payload = payload or EvaluationSamplesRebuildIn()
    if payload.sample_mode not in {"retrospective", "prospective"}:
        raise HTTPException(status_code=422, detail="sample_mode must be retrospective or prospective")
    return rebuild_evaluation_samples(dry_run=payload.dry_run, sample_mode=payload.sample_mode)


@router.post("/model-quality/probability-calibration/rebuild")
async def post_probability_calibration_rebuild(payload: ProbabilityCalibrationRebuildIn) -> dict[str, Any]:
    return rebuild_probability_calibration(model_version=payload.model_version, dry_run=payload.dry_run)


@router.post("/model-quality/context-adjustments/rebuild")
async def post_context_adjustments_rebuild(payload: ContextAdjustmentRebuildIn | None = None) -> dict[str, Any]:
    payload = payload or ContextAdjustmentRebuildIn()
    return rebuild_context_adjustment_profiles(model_version=payload.model_version, dry_run=payload.dry_run)


@router.get("/model-quality/model-comparison")
async def get_model_comparison() -> dict[str, Any]:
    return model_comparison()


@router.get("/model-quality/status")
async def get_model_quality_status() -> dict[str, Any]:
    return model_quality_status()


@router.get("/model-quality/probability-coverage")
async def get_model_quality_probability_coverage(
    market_type: str | None = Query(None),
    recommendation: str | None = Query(None),
    readiness: str | None = Query(None),
    model_version: str | None = Query(None),
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
) -> dict[str, Any]:
    return probability_coverage(
        {
            "market_type": market_type,
            "recommendation": recommendation,
            "readiness": readiness,
            "model_version": model_version,
            "date_from": date_from,
            "date_to": date_to,
        }
    )


@router.get("/model-quality/clv-readiness")
async def get_model_quality_clv_readiness() -> dict[str, Any]:
    return clv_readiness()


@router.get("/model-quality/conviction")
async def get_model_quality_conviction() -> dict[str, Any]:
    return conviction_analytics()


@router.post("/model-quality/conviction-evaluation-run")
async def post_model_quality_conviction_evaluation_run(payload: ConvictionEvaluationRunIn) -> dict[str, Any]:
    return conviction_evaluation_run(
        watch_ready_edges=payload.watch_ready_edges,
        max_watch_count=payload.max_watch_count,
        min_conviction_score=payload.min_conviction_score,
        labels=payload.labels,
        dry_run=payload.dry_run,
        selected_group_ids=payload.selected_group_ids,
        max_candidates_per_game=payload.max_candidates_per_game,
    )


@router.post("/model-quality/activate")
async def post_model_quality_activate(payload: ModelQualityActivateIn) -> dict[str, Any]:
    return await activate_model_quality(
        auto_reconcile=payload.auto_reconcile,
        compute_closing=payload.compute_closing,
        grade_finals=payload.grade_finals,
        refresh_board=payload.refresh_board,
        odds_options=_odds_payload(payload),
    )


@router.get("/results")
async def get_results() -> dict[str, Any]:
    return results_summary()


@router.get("/settings/status")
async def get_settings_status() -> dict[str, Any]:
    settings = get_settings()
    return settings_status(settings.has_odds_key, await bridge_status(), await hermes_status())
