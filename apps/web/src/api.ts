import type {
  DashboardData,
  AvailabilityReviewQueue,
  BoardSourceState,
  BovadaBoardFallbackPayload,
  BovadaProbePayload,
  EvidencePacket,
  GroupedDashboardData,
  InjuryStatusData,
  ManualInjuryPayload,
  MatchingCandidate,
  MatchingOverridePayload,
  MatchingReviewQueue,
  MatchingStatus,
  ClosingLinesData,
  ClvReadiness,
  ModelQualityCalibration,
  ModelQualityActivation,
  ModelQualityConviction,
  ModelQualityGroupedPerformance,
  ProjectionDiagnostics,
  ConvictionEvaluationRun,
  ConvictionEvaluationRunPayload,
  OperatorSlate,
  OperatorStepResult,
  OperatorStepRunPayload,
  ContextStatus,
  HermesEdgeAnalysis,
  HermesStatus,
  ModelQualityPerformance,
  ProbabilityCalibrationStatus,
  ModelComparison,
  V4Comparison,
  V4Validation,
  V5Comparison,
  V5Validation,
  V32Validation,
  V33Validation,
  V34Validation,
  V35Validation,
  GameEnvironmentReliability,
  GameShockReliability,
  ReboundPriceReliability,
  MarketBaselineStatus,
  ProspectiveReliability,
  ProductionSkillCheck,
  CaptureReadiness,
  CaptureSelfCheck,
  RateBacktest,
  SlateReview,
  OddsRefreshEstimate,
  OddsRefreshPayload,
  PreGameContextPayload,
  PreGameContextResult,
  NotificationsData,
  ProbabilityCoverage,
  ReadinessRepairPlan,
  ReadinessRepairRunPayload,
  ReconciliationAudit,
  RetentionPlan,
  ResultsCoverage,
  SourceCaptureHistory,
  SourceCapturePayload,
  SourceCoverage,
  SourceValidation,
  SchedulerJobPatch,
  SchedulerDailyCyclePayload,
  SchedulerRunPayload,
  SchedulerStatus,
  ProjectionAudit,
  PropDetail,
  ResultsData,
  WatchlistCreatePayload,
  WatchlistData,
  WatchlistHistory,
  WatchlistItem
} from "./types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) },
    ...init
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(body?.detail ?? `Request failed: ${response.status}`);
  }
  return response.json() as Promise<T>;
}

export const api = {
  dashboard: (includeSecondary = false) =>
    request<DashboardData>(`/dashboard?include_secondary=${includeSecondary ? "true" : "false"}`),
  dashboardGrouped: (includeSecondary = false) =>
    request<GroupedDashboardData>(`/dashboard/grouped?include_secondary=${includeSecondary ? "true" : "false"}`),
  operatorSlate: () => request<OperatorSlate>("/operator/slate"),
  runOperatorStep: (payload: OperatorStepRunPayload) =>
    request<OperatorStepResult>("/operator/run-step", { method: "POST", body: JSON.stringify(payload) }),
  refreshCurrentBoard: (payload: OddsRefreshPayload = {}) =>
    request<Record<string, unknown>>("/ops/refresh-current-board", { method: "POST", body: JSON.stringify(payload) }),
  estimateOddsRefresh: (payload: OddsRefreshPayload & { event_count?: number | null; watchlist_only?: boolean } = {}) =>
    request<OddsRefreshEstimate>("/odds/estimate-refresh", { method: "POST", body: JSON.stringify(payload) }),
  repairCurrentBoardTeams: () => request<Record<string, unknown>>("/ops/repair-current-board-teams", { method: "POST" }),
  dailyPrep: () => request<Record<string, unknown>>("/ops/daily-prep"),
  runDailyPrep: (payload: Record<string, boolean | string | number | null | undefined | string[]>) =>
    request<Record<string, unknown>>("/ops/daily-prep/run", { method: "POST", body: JSON.stringify(payload) }),
  refreshToday: (payload: OddsRefreshPayload = {}) =>
    request<{ events_inserted: number; props_inserted: number }>("/refresh/today", { method: "POST", body: JSON.stringify(payload) }),
  refreshStats: (days = 45) =>
    request<Record<string, unknown>>(`/stats/refresh/recent?days=${days}`, { method: "POST" }),
  prop: (id: string | number) => request<PropDetail>(`/props/${id}`),
  evidence: (id: string | number) => request<EvidencePacket>(`/props/${id}/evidence`),
  analyzeProp: (id: string | number) => request(`/props/${id}/analyze-ai`, { method: "POST" }),
  game: (id: string | number) => request<{ game: Record<string, unknown>; props: PropDetail[] }>(`/games/${id}`),
  playerLogs: (id: string | number) => request<Record<string, unknown>>(`/players/${id}/logs`),
  playerSplits: (id: string | number) => request<Record<string, unknown>>(`/players/${id}/splits`),
  reconcileGames: () => request<Record<string, unknown>>("/games/reconcile", { method: "POST" }),
  reconciliationAudit: () => request<ReconciliationAudit>("/reconciliation/audit"),
  sourceCoverage: () => request<SourceCoverage>("/sources/coverage"),
  sourceValidation: () => request<SourceValidation>("/sources/validation"),
  sourceCaptureHistory: () => request<SourceCaptureHistory>("/sources/capture-history"),
  sourceCapture: (payload: SourceCapturePayload = {}) =>
    request<Record<string, unknown>>("/sources/capture", { method: "POST", body: JSON.stringify(payload) }),
  schedulerStatus: () => request<SchedulerStatus>("/scheduler/status"),
  schedulerJobs: () => request<{ jobs: SchedulerStatus["jobs"] }>("/scheduler/jobs"),
  updateSchedulerJob: (jobName: string, payload: SchedulerJobPatch) =>
    request<Record<string, unknown>>(`/scheduler/jobs/${encodeURIComponent(jobName)}`, { method: "PATCH", body: JSON.stringify(payload) }),
  runSchedulerJob: (jobName: string, payload: SchedulerRunPayload = {}) =>
    request<Record<string, unknown>>(`/scheduler/jobs/${encodeURIComponent(jobName)}/run`, { method: "POST", body: JSON.stringify(payload) }),
  schedulerRuns: (limit = 50) => request<{ runs: SchedulerStatus["recent_runs"] }>(`/scheduler/runs?limit=${limit}`),
  runSchedulerDailyCycle: (payload: SchedulerDailyCyclePayload = {}) =>
    request<Record<string, unknown>>("/scheduler/run-daily-cycle", { method: "POST", body: JSON.stringify(payload) }),
  notifications: () => request<NotificationsData>("/notifications"),
  markNotificationRead: (id: number) => request<Record<string, unknown>>(`/notifications/${id}/read`, { method: "POST" }),
  markAllNotificationsRead: () => request<Record<string, unknown>>("/notifications/read-all", { method: "POST" }),
  dismissNotification: (id: number) => request<Record<string, unknown>>(`/notifications/${id}/dismiss`, { method: "POST" }),
  dismissAllNotifications: () => request<Record<string, unknown>>("/notifications/dismiss-all", { method: "POST" }),
  retentionPlan: () => request<RetentionPlan>("/storage/retention-plan"),
  probeBovada: (payload: BovadaProbePayload = {}) =>
    request<Record<string, unknown>>("/sources/bovada/probe", { method: "POST", body: JSON.stringify(payload) }),
  bovadaBoardFallback: () => request<BoardSourceState>("/sources/bovada/board-fallback"),
  activateBovadaBoardFallback: (payload: BovadaBoardFallbackPayload = {}) =>
    request<Record<string, unknown>>("/sources/bovada/board-fallback/activate", { method: "POST", body: JSON.stringify(payload) }),
  deactivateBovadaBoardFallback: () =>
    request<Record<string, unknown>>("/sources/bovada/board-fallback/deactivate", { method: "POST" }),
  createGameLink: (payload: { odds_game_id: number; espn_game_id: number; confidence?: number; notes?: string | null; linked_by?: string | null }) =>
    request<Record<string, unknown>>("/reconciliation/link", { method: "POST", body: JSON.stringify(payload) }),
  deleteGameLink: (id: string | number) => request<Record<string, unknown>>(`/reconciliation/link/${id}`, { method: "DELETE" }),
  gradeFinalGames: () => request<Record<string, unknown>>("/results/grade-final-games", { method: "POST" }),
  resultsCoverage: () => request<ResultsCoverage>("/results/coverage"),
  computeClosingLines: () => request<Record<string, unknown>>("/lines/compute-closing", { method: "POST" }),
  closingLines: () => request<ClosingLinesData>("/lines/closing"),
  modelQualityCalibration: () => request<ModelQualityCalibration>("/model-quality/calibration"),
  modelQualityPerformance: () => request<ModelQualityPerformance>("/model-quality/performance"),
  modelQualityGroupedPerformance: () => request<ModelQualityGroupedPerformance>("/model-quality/grouped-performance"),
  modelQualityProjectionDiagnostics: () => request<ProjectionDiagnostics>("/model-quality/projection-diagnostics"),
  modelQualityProbabilityCalibration: () => request<ProbabilityCalibrationStatus>("/model-quality/probability-calibration"),
  rebuildProbabilityCalibration: (payload: { model_version?: string; dry_run?: boolean } = {}) =>
    request<Record<string, unknown>>("/model-quality/probability-calibration/rebuild", { method: "POST", body: JSON.stringify(payload) }),
  modelQualityModelComparison: () => request<ModelComparison>("/model-quality/model-comparison"),
  modelQualityV4Validation: () => request<V4Validation>("/model-quality/v4-validation"),
  modelQualityV5Validation: () => request<V5Validation>("/model-quality/v5-validation"),
  modelQualityV3V5Comparison: () => request<V5Comparison>("/model-quality/v3-v5-comparison"),
  modelQualityV32Validation: () => request<V32Validation>("/model-quality/v3-2-validation"),
  modelQualityV33Validation: () => request<V33Validation>("/model-quality/v3-3-validation"),
  modelQualityV34Validation: () => request<V34Validation>("/model-quality/v3-4-validation"),
  modelQualityV35Validation: () => request<V35Validation>("/model-quality/v3-5-validation"),
  modelQualityReboundPriceReliability: () => request<ReboundPriceReliability>("/model-quality/rebound-price-reliability"),
  modelQualityGameEnvironmentReliability: () => request<GameEnvironmentReliability>("/model-quality/game-environment-reliability"),
  modelQualityGameShockReliability: () => request<GameShockReliability>("/model-quality/game-shock-reliability"),
  modelQualityMarketBaseline: () => request<MarketBaselineStatus>("/model-quality/market-baseline"),
  modelQualityProspectiveReliability: () => request<ProspectiveReliability>("/model-quality/prospective-reliability"),
  modelQualityProductionSkill: () => request<ProductionSkillCheck>("/model-quality/production-skill"),
  modelQualityRateBacktest: () => request<RateBacktest>("/model-quality/rate-backtest"),
  modelQualityCaptureReadiness: () => request<CaptureReadiness>("/model-quality/capture-readiness"),
  modelQualityCaptureSelfCheck: (syncRunId?: number) =>
    request<CaptureSelfCheck>(`/model-quality/capture-self-check${syncRunId ? `?sync_run_id=${syncRunId}` : ""}`),
  rebuildMarketBaseline: (dryRun = true) =>
    request<Record<string, unknown>>("/model-quality/market-baseline/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  modelQualitySlateReview: (gameDate: string) => request<SlateReview>(`/model-quality/slate-review?game_date=${encodeURIComponent(gameDate)}`),
  rebuildV32: (dryRun = true) =>
    request<Record<string, unknown>>("/model-training/v3-2/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  rebuildV33: (dryRun = true) =>
    request<Record<string, unknown>>("/model-training/v3-3/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  rebuildV34: (dryRun = true) =>
    request<Record<string, unknown>>("/model-training/v3-4/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  rebuildV35: (dryRun = true) =>
    request<Record<string, unknown>>("/model-training/v3-5/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  modelQualityV3V4Comparison: () => request<V4Comparison>("/model-quality/v3-v4-comparison"),
  rebuildV4: (dryRun = true) =>
    request<Record<string, unknown>>("/model-training/v4/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  rebuildV5: (dryRun = true) =>
    request<Record<string, unknown>>("/model-training/v5/rebuild", { method: "POST", body: JSON.stringify({ dry_run: dryRun }) }),
  activateV4: () => request<Record<string, unknown>>("/model-training/v4/activate", { method: "POST" }),
  modelQualityConviction: () => request<ModelQualityConviction>("/model-quality/conviction"),
  convictionEvaluationRun: (payload: ConvictionEvaluationRunPayload = {}) =>
    request<ConvictionEvaluationRun>("/model-quality/conviction-evaluation-run", { method: "POST", body: JSON.stringify(payload) }),
  modelQualityStatus: () => request<Record<string, unknown>>("/model-quality/status"),
  modelQualityProbabilityCoverage: () => request<ProbabilityCoverage>("/model-quality/probability-coverage"),
  modelQualityClvReadiness: () => request<ClvReadiness>("/model-quality/clv-readiness"),
  activateModelQuality: (payload: { auto_reconcile?: boolean; compute_closing?: boolean; grade_finals?: boolean; refresh_board?: boolean }) =>
    request<ModelQualityActivation>("/model-quality/activate", { method: "POST", body: JSON.stringify(payload) }),
  watchlist: () => request<WatchlistData>("/watchlist"),
  createWatchlist: (payload: WatchlistCreatePayload) =>
    request<{ duplicate: boolean; item: WatchlistItem }>("/watchlist", { method: "POST", body: JSON.stringify(payload) }),
  updateWatchlist: (id: string | number, payload: Record<string, unknown>) =>
    request<WatchlistItem>(`/watchlist/${id}`, { method: "PATCH", body: JSON.stringify(payload) }),
  archiveWatchlist: (id: string | number) =>
    request<{ archived: boolean; item: WatchlistItem }>(`/watchlist/${id}`, { method: "DELETE" }),
  refreshWatchlistItem: (id: string | number) => request<WatchlistItem>(`/watchlist/${id}/refresh`, { method: "POST" }),
  refreshWatchlist: () => request<Record<string, unknown>>("/watchlist/refresh", { method: "POST" }),
  watchReadyEdges: (payload: { group_ids?: string[] | null; all?: boolean }) =>
    request<Record<string, unknown>>("/watchlist/watch-ready-edges", { method: "POST", body: JSON.stringify(payload) }),
  readinessRepairPlan: () => request<ReadinessRepairPlan>("/readiness/repair-plan"),
  runReadinessRepair: (payload: ReadinessRepairRunPayload) =>
    request<Record<string, unknown>>("/readiness/repair/run", { method: "POST", body: JSON.stringify(payload) }),
  contextStatus: () => request<ContextStatus>("/context/status"),
  hermesStatus: () => request<HermesStatus>("/hermes/status"),
  hermesContextReview: (payload: { game_ids?: number[] | null; packet?: Record<string, unknown> | null; dry_run?: boolean } = {}) =>
    request<Record<string, unknown>>("/hermes/context-review", { method: "POST", body: JSON.stringify(payload) }),
  hermesEdgeAnalysis: (payload: {
    prop_snapshot_id: number;
    group_id?: string | null;
    watchlist_item_id?: number | null;
    dry_run?: boolean;
    force_refresh?: boolean;
  }) => request<{ dry_run: boolean; cached: boolean; inputs_hash: string; analysis: HermesEdgeAnalysis | null; warnings: string[] }>(
    "/hermes/edge-analysis",
    { method: "POST", body: JSON.stringify(payload) }
  ),
  hermesEdgeAnalyses: (params: { prop_snapshot_id?: number; group_id?: string; watchlist_item_id?: number; limit?: number } = {}) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null) search.set(key, String(value));
    });
    return request<{ analyses: HermesEdgeAnalysis[] }>(`/hermes/edge-analyses${search.size ? `?${search.toString()}` : ""}`);
  },
  preGameContextRefresh: (payload: PreGameContextPayload = {}) =>
    request<PreGameContextResult>("/context/pre-game-refresh", { method: "POST", body: JSON.stringify(payload) }),
  preGameAiReview: (payload: PreGameContextPayload = {}) =>
    request<PreGameContextResult>("/context/pre-game-ai-review", { method: "POST", body: JSON.stringify(payload) }),
  watchReadinessReadyEdges: (payload: { group_ids?: string[] | null; all?: boolean }) =>
    request<Record<string, unknown>>("/readiness/watch-ready-edges", { method: "POST", body: JSON.stringify(payload) }),
  watchlistHistory: (id: string | number) => request<WatchlistHistory>(`/watchlist/${id}/history`),
  refreshInjuries: () => request<Record<string, unknown>>("/injuries/refresh", { method: "POST" }),
  injuriesStatus: () => request<InjuryStatusData>("/injuries/status"),
  inferAvailability: () => request<Record<string, unknown>>("/injuries/infer-current-board-availability", { method: "POST" }),
  createManualInjury: (payload: ManualInjuryPayload) =>
    request<Record<string, unknown>>("/injuries/manual", { method: "POST", body: JSON.stringify(payload) }),
  updateInjuryStatus: (id: string | number, payload: Partial<ManualInjuryPayload>) =>
    request<Record<string, unknown>>(`/injuries/statuses/${id}`, { method: "PUT", body: JSON.stringify(payload) }),
  expireInjuryStatus: (id: string | number) =>
    request<Record<string, unknown>>(`/injuries/statuses/${id}/expire`, { method: "POST" }),
  injuriesReviewQueue: () => request<AvailabilityReviewQueue>("/injuries/review-queue"),
  markAvailabilitySelected: (payload: { prop_player_ids: number[]; status: string; note?: string | null; expires_at?: string | null; status_scope?: string | null }) =>
    request<Record<string, unknown>>("/injuries/review/mark-selected", { method: "POST", body: JSON.stringify(payload) }),
  clearAvailabilitySelected: (payload: { prop_player_ids: number[] }) =>
    request<Record<string, unknown>>("/injuries/review/clear-selected", { method: "POST", body: JSON.stringify(payload) }),
  matchingStatus: () => request<MatchingStatus>("/matching/status"),
  matchingReviewQueue: () => request<MatchingReviewQueue>("/matching/review-queue"),
  verifyMatchingReview: (propPlayerId: string | number) =>
    request<Record<string, unknown>>(`/matching/review/${propPlayerId}/verify`, {
      method: "POST",
      body: JSON.stringify({ verified_by: "settings" })
    }),
  verifySafeMatchingReviews: () => request<Record<string, unknown>>("/matching/review/verify-safe", { method: "POST" }),
  verifySelectedMatchingReviews: (propPlayerIds: number[]) =>
    request<Record<string, unknown>>("/matching/review/verify-selected", {
      method: "POST",
      body: JSON.stringify({ prop_player_ids: propPlayerIds, verified_by: "settings" })
    }),
  matchingCandidates: (name: string, team = "") =>
    request<{ candidates: MatchingCandidate[] }>(
      `/matching/candidates?name=${encodeURIComponent(name)}&team=${encodeURIComponent(team)}`
    ),
  createMatchingOverride: (payload: MatchingOverridePayload) =>
    request<Record<string, unknown>>("/matching/overrides", { method: "POST", body: JSON.stringify(payload) }),
  updateMatchingOverride: (id: string | number, payload: MatchingOverridePayload) =>
    request<Record<string, unknown>>(`/matching/overrides/${id}`, { method: "PUT", body: JSON.stringify(payload) }),
  deleteMatchingOverride: (id: string | number) =>
    request<Record<string, unknown>>(`/matching/overrides/${id}`, { method: "DELETE" }),
  rebuildMatching: () => request<MatchingStatus>("/matching/rebuild", { method: "POST" }),
  projectionAudit: () => request<ProjectionAudit>("/projections/audit"),
  results: () => request<ResultsData>("/results"),
  settings: () => request<Record<string, unknown>>("/settings/status")
};
