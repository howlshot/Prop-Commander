export type RecommendationLabel = "PLAY" | "LEAN" | "PASS" | "AVOID" | string;

export type PropRow = {
  id: number;
  player_id: number;
  bookmaker: string;
  prop_type: string;
  market_label: string;
  line_value: number;
  over_price: number | null;
  under_price: number | null;
  source_updated_at?: string | null;
  ingested_at: string;
  player_name: string;
  game_id: number;
  home_team: string;
  away_team: string;
  commence_time: string | null;
  projected_mean: number | null;
  projected_median: number | null;
  prob_over: number | null;
  prob_under: number | null;
  fair_line: number | null;
  confidence: number | null;
  model_version: string | null;
  projected_minutes: number | null;
  season_rate: number | null;
  last5_rate: number | null;
  last10_rate: number | null;
  probability_more: number | null;
  probability_less: number | null;
  label: RecommendationLabel;
  side: string;
  quick_reason: string;
  drivers: string[];
  risks: string[];
  missing_data: string[];
};

export type DashboardData = {
  sync: Record<string, unknown> | null;
  games: Array<Record<string, unknown>>;
  alerts: Array<{ level: string; message: string }>;
  props: PropRow[];
  topEdges: PropRow[];
  topPasses: PropRow[];
  marketMode: "major" | "all";
};

export type GroupedOfferProjection = {
  model_version: string | null;
  projected_mean: number | null;
  projected_minutes: number | null;
  fair_line: number | null;
  prob_more: number | null;
  prob_less: number | null;
  confidence: number | null;
  recommendation: RecommendationLabel;
  recommended_side: string | null;
  quick_reason: string | null;
  drivers: string[];
  risks: string[];
  missing_data: string[];
  original_recommendation?: string | null;
  original_confidence?: number | null;
  calibration?: CalibrationBlock | null;
  minutes_projection?: Record<string, unknown> | null;
  minutes_scenarios?: Record<string, unknown> | null;
  component_projection?: Record<string, unknown> | null;
  role_usage_context?: Record<string, unknown> | null;
  mean_adjustments?: Array<Record<string, unknown>> | null;
  uncertainty?: Record<string, unknown> | null;
  projection_diagnostics?: Record<string, unknown> | null;
  probability_model?: Record<string, unknown> | null;
};

export type MarketVsModelBlock = {
  over_price?: number | null;
  under_price?: number | null;
  implied_over_probability?: number | null;
  implied_under_probability?: number | null;
  no_vig_over_probability?: number | null;
  no_vig_under_probability?: number | null;
  market_quality?: string;
  model_probability_more?: number | null;
  model_probability_less?: number | null;
  model_probability?: number | null;
  market_probability?: number | null;
  market_baseline_probability?: number | null;
  raw_probability_edge?: number | null;
  edge_percentage_points?: number | null;
  line_edge?: number | null;
  projected_mean?: number | null;
  line_value?: number | null;
  fair_line?: number | null;
  model_side?: string | null;
  edge_direction?: string;
  edge_strength?: string;
  warnings?: string[];
};

export type CorroborationSignal = {
  name: string;
  label: string;
  direction: string;
  strength: string;
  score: number;
  reason: string;
  data_points?: Record<string, unknown>;
  warnings?: string[];
};

export type CorroborationBlock = {
  score: number;
  signals: CorroborationSignal[];
  supporting_count: number;
  conflicting_count: number;
  missing_count: number;
  neutral_count: number;
  primary_supporting_signals?: CorroborationSignal[];
  primary_conflicting_signals?: CorroborationSignal[];
  known_gaps: string[];
};

export type DataQualityBlock = {
  score: number;
  label: "high" | "medium" | "low" | "blocked" | string;
  caps: string[];
  reasons: string[];
};

export type ConvictionBlock = {
  score: number;
  label: "strong_play" | "play" | "lean" | "pass" | "avoid" | "needs_review" | "unavailable" | string;
  model_side: string | null;
  market_vs_model_edge?: number | null;
  caps: string[];
  components: {
    edge: number;
    data_quality: number;
    corroboration: number;
    market_movement: number;
  };
  reason: string;
  known_gaps: string[];
};

export type CompactConvictionBlock = {
  score: number;
  label: string;
  model_side: string | null;
  summary: string;
  caps: string[];
  top_signals: string[];
  top_gaps: string[];
};

export type ContextRefreshRun = {
  id?: number | null;
  status?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  game_ids?: number[];
  include_ai?: boolean;
  dry_run?: boolean;
  games_checked?: number;
  players_checked?: number;
  affected_props?: number;
  ai_status?: string | null;
  warnings?: string[];
  metadata?: Record<string, unknown>;
  player_updates?: Array<Record<string, unknown>>;
  prop_impacts?: Array<Record<string, unknown>>;
};

export type PreGameContextPayload = {
  game_ids?: number[] | null;
  include_ai?: boolean;
  include_hermes?: boolean;
  dry_run?: boolean;
  refresh_injury_report?: boolean;
};

export type PreGameContextResult = {
  run_id?: number | null;
  dry_run: boolean;
  status: string;
  games_checked: number;
  players_checked: number;
  markets_checked: number;
  affected_props: number;
  status_counts: Record<string, number>;
  players_with_updated_status: Array<Record<string, unknown>>;
  unavailable_players: Array<Record<string, unknown>>;
  affected_teammates: Array<Record<string, unknown>>;
  prop_impacts: Array<Record<string, unknown>>;
  ai: {
    status?: string | null;
    available?: boolean;
    output?: Record<string, unknown> | null;
    packet_hash?: string | null;
  };
  hermes?: {
    status?: string | null;
    available?: boolean | null;
    output?: Record<string, unknown> | null;
    packet_hash?: string | null;
    summary?: Record<string, unknown> | null;
  };
  warnings: string[];
  next_action: string;
};

export type ContextStatus = {
  latestRun: ContextRefreshRun | null;
  hermes?: Record<string, unknown> | null;
  freshnessPolicy: Record<string, unknown>;
};

export type HermesStatus = {
  enabled: boolean;
  available: boolean;
  status: string;
  configured_bin?: string | null;
  resolved_bin?: string | null;
  toolsets?: string | null;
  timeout_seconds?: number | null;
  require_json?: boolean;
  provider?: string | null;
  model?: string | null;
  version?: string | null;
  latest_review?: Record<string, unknown> | null;
  detail?: string | null;
};

export type HermesEdgeAnalysis = {
  id?: number | null;
  prop_snapshot_id?: number | null;
  group_id?: string | null;
  watchlist_item_id?: number | null;
  prompt_version?: string | null;
  inputs_hash?: string | null;
  status?: string | null;
  verdict?: "clean" | "caution" | "avoid" | "no_new_info" | string | null;
  confidence?: "low" | "medium" | "high" | string | null;
  recommended_action?: "watch" | "review_manually" | "skip" | "no_change" | string | null;
  sources_checked?: Array<{ label?: string; url?: string; checked_at?: string }>;
  supporting_context?: Array<{ claim?: string; source_url?: string; snippet?: string; confidence?: string }>;
  risk_context?: Array<{ risk?: string; source_url?: string; snippet?: string; confidence?: string }>;
  what_would_change?: string[];
  warnings?: string[];
  raw_output?: Record<string, unknown>;
  error_message?: string | null;
  cached?: boolean;
  source_count?: number;
  supporting_count?: number;
  risk_count?: number;
  warning_count?: number;
  top_support?: string | null;
  top_risk?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  created_at?: string | null;
};

export type CorroborationSummaryBlock = {
  score: number;
  supporting: number;
  conflicting: number;
  missing: number;
};

export type CalibrationBlock = {
  version?: string;
  market_family?: string;
  fragile_market?: boolean;
  original_label?: string;
  original_side?: string;
  original_confidence?: number | null;
  calibrated_label?: string;
  calibrated_side?: string;
  calibrated_confidence?: number | null;
  effective_label?: string;
  effective_side?: string;
  effective_confidence?: number | null;
  changed?: boolean;
  downgraded?: boolean;
  selected_probability?: number | null;
  play_threshold?: { probability?: number; confidence?: number; reason?: string };
  caps?: Array<{ cap?: number; reason?: string }>;
  reasons?: string[];
  warnings?: string[];
};

export type ContextReviewBlock = {
  context_review_status?: "clean" | "warning" | "needs_review" | "unknown" | string;
  status?: "clean" | "warning" | "needs_review" | "unknown" | string;
  hermes_warning_count?: number;
  hermes_role_note_count?: number;
  warning_count?: number;
  messages?: string[];
  sources?: Array<{ label?: string; url?: string }>;
  age_minutes?: number | null;
  covered_game_id?: number | null;
  latest_board_timestamp?: string | null;
  refresh_recommended?: boolean;
};

export type GroupedOffer = {
  prop_snapshot_id: number;
  source?: string | null;
  source_trust?: "primary" | "experimental" | string;
  provisional?: boolean;
  learning_eligible?: boolean;
  bookmaker: string;
  line_value: number;
  over_price: number | null;
  under_price: number | null;
  source_updated_at: string | null;
  ingested_at: string | null;
  recommended_side: string | null;
  probability: number | null;
  confidence: number | null;
  recommendation: RecommendationLabel;
  edge_score: number | null;
  projection_mean: number | null;
  projection: GroupedOfferProjection;
  original_recommendation?: string | null;
  original_confidence?: number | null;
  calibration?: CalibrationBlock | null;
  market_vs_model?: MarketVsModelBlock;
  corroboration_summary?: CorroborationSummaryBlock;
  conviction?: CompactConvictionBlock;
  context_review?: ContextReviewBlock;
  hermes_edge_analysis?: HermesEdgeAnalysis | null;
  role_matchup_context?: RoleMatchupContextBlock;
  cluster?: ClusterBlock;
};

export type ClusterBlock = {
  family?: string;
  cluster_key?: string;
  cluster_primary?: boolean;
  is_secondary?: boolean;
  reason?: string | null;
};

export type AvailabilityBlock = {
  player_status: string;
  injury_description: string | null;
  source: string | null;
  fetched_at: string | null;
  freshness_status: string;
  confidence: number | null;
  expires_at?: string | null;
  expired_at?: string | null;
  status_id?: number | null;
  warnings: string[];
};

export type ContextChip = {
  tone: "info" | "warning" | "danger" | string;
  text: string;
};

export type RoleMatchupContextBlock = {
  player_role?: {
    role?: string;
    label?: string;
    sample_size?: number;
    rates?: Record<string, number | null>;
    reasons?: string[];
    warnings?: string[];
  };
  opponent?: {
    id?: number | null;
    name?: string | null;
    abbreviation?: string | null;
  } | null;
  stat_family?: string;
  stat_label?: string;
  rating?: "favorable" | "neutral" | "tough" | "unknown" | string;
  direction?: string;
  allowance?: {
    season_avg?: number | null;
    last_10_avg?: number | null;
    last_5_avg?: number | null;
    season_sample_size?: number;
    last_10_sample_size?: number;
    last_5_sample_size?: number;
    rank_high_allowed?: number | null;
    percentile_high_allowed?: number | null;
    teams_ranked?: number;
  };
  fact?: string;
  notes?: string[];
  warnings?: string[];
  confidence_adjustment?: number;
};

export type GameContextBlock = {
  spread?: number | null;
  spread_team?: string | null;
  total?: number | null;
  home_implied_total?: number | null;
  away_implied_total?: number | null;
  team_implied_total?: number | null;
  opponent_implied_total?: number | null;
  book_count?: number | null;
  source_updated_at?: string | null;
  missing?: string[];
  home_away?: string | null;
  start_time?: string | null;
  market_freshness?: string | null;
  notes?: string[];
};

export type BlockerSummary = {
  total_blocked_markets: number;
  reasons: Array<{ reason: string; label: string; markets: number; players: number; next_action: string }>;
  counts: Record<string, number>;
  next_action: string;
};

export type TeamAssignmentBlock = {
  team_id?: number | null;
  team_name?: string | null;
  assignment_method?: string | null;
  assignment_confidence?: number | null;
  assignment_updated_at?: string | null;
  warnings?: string[];
  assigned?: boolean;
};

export type ReadinessBlock = {
  status: "ready" | "limited" | "needs_review" | "unavailable" | string;
  score: number;
  reasons: string[];
  actionable: boolean;
};

export type GroupedMarket = {
  group_id: string;
  odds_source?: BoardSourceState;
  game_id: number;
  player_id: number;
  player_name: string;
  team: string | null;
  opponent: string | null;
  prop_type: string;
  market_family?: string;
  market_label: string;
  game: {
    start_time: string | null;
    home_team: string;
    away_team: string;
    display_name: string;
  };
  best_offer: GroupedOffer;
  market_vs_model?: MarketVsModelBlock;
  corroboration_summary?: CorroborationSummaryBlock;
  conviction?: CompactConvictionBlock;
  context_review?: ContextReviewBlock;
  hermes_edge_analysis?: HermesEdgeAnalysis | null;
  role_matchup_context?: RoleMatchupContextBlock;
  projection_summary: GroupedOfferProjection;
  match: {
    matched: boolean;
    match_method: string | null;
    match_confidence: number;
    is_low_confidence: boolean;
    verified?: boolean;
    stats_player_id: number | null;
    stats_source_player_id: string | null;
    logs_sample_size: number;
  };
  team_assignment?: TeamAssignmentBlock;
  availability?: AvailabilityBlock;
  context_chips?: ContextChip[];
  game_context?: GameContextBlock;
  readiness?: ReadinessBlock;
  cluster?: ClusterBlock;
  offers: GroupedOffer[];
};

export type MatchupSummary = {
  game_id: number;
  source_game_id: string | null;
  game_date: string | null;
  start_time: string | null;
  home_team: string;
  away_team: string;
  display_name: string;
  status: string;
  prop_offer_count: number;
  grouped_market_count: number;
  top_edge_count: number;
  pass_count: number;
  model_ready_count: number;
  low_confidence_match_count: number;
  is_today: boolean;
  is_tomorrow: boolean;
};

export type GroupedDashboardData = {
  generated_at: string;
  latest_odds_sync_run_id: number | null;
  board_source?: BoardSourceState;
  board_freshness?: {
    sync_run_id: number | null;
    status: string | null;
    started_at: string | null;
    finished_at: string | null;
    age_minutes: number | null;
    market_mode: string | null;
    market_count: number | null;
    event_count: number;
    offer_count: number;
    requests_last: number | null;
    requests_remaining: number | null;
    player_markets: string[];
    source?: string | null;
    source_label?: string | null;
    trust_level?: string | null;
    provisional?: boolean;
    learning_eligible?: boolean;
    expires_at?: string | null;
  };
  board_window?: {
    start_date: string | null;
    end_date: string | null;
    today_games: number;
    tomorrow_games: number;
    later_games: number;
    past_games?: number;
    upcoming_games?: number;
  };
  board_staleness?: BoardStaleness;
  games: Array<Record<string, unknown>>;
  matchups: MatchupSummary[];
  markets: GroupedMarket[];
  ready_edges?: GroupedMarket[];
  all_ready_edges?: GroupedMarket[];
  cluster_secondary_edges?: GroupedMarket[];
  top_edges: GroupedMarket[];
  edges_needing_review?: GroupedMarket[];
  top_passes: GroupedMarket[];
  blockers?: BlockerSummary;
  context_refresh?: ContextRefreshRun | null;
  summary: {
    games: number;
    markets: number;
    offers: number;
    player_history_v1: number;
    player_history_v2?: number;
    player_history_v3?: number;
    fallback_market_proxy_v0: number;
    unmatched_players: number;
    low_confidence_matches: number;
    manual_override_matches?: number;
    policy_default_availability_markets?: number;
    policy_default_availability_players?: number;
    ready_markets?: number;
    all_ready_edges?: number;
    cluster_primary_ready_edges?: number;
    cluster_secondary_ready_edges?: number;
    raw_play_markets?: number;
    calibrated_play_markets?: number;
    play_to_lean_markets?: number;
    calibration_transitions?: Record<string, number>;
    top_calibration_reasons?: Array<{ reason: string; count: number }>;
    limited_markets?: number;
    needs_review_markets?: number;
    unavailable_markets?: number;
    nonpositive_market_edge_markets?: number;
  };
  marketMode: "major" | "all";
  alerts: Array<{ level: string; message: string }>;
};

export type PropDetail = PropRow & {
  source: string;
  source_updated_at: string | null;
  distribution: Record<string, unknown>;
  evidence: EvidencePacket | Record<string, unknown>;
  ai: null | {
    verdict: string;
    final_label: string;
    final_side: string;
    drivers: string[];
    risks: string[];
    change_triggers: string[];
    status: string;
    bridge_status: string;
    error: string | null;
  };
};

export type EvidenceLog = {
  id?: number;
  game_date?: string;
  minutes?: number | null;
  points?: number | null;
  rebounds?: number | null;
  assists?: number | null;
  three_pointers_made?: number | null;
  steals?: number | null;
  blocks?: number | null;
  turnovers?: number | null;
  fantasy_points?: number | null;
  pra?: number | null;
  pr?: number | null;
  pa?: number | null;
  ra?: number | null;
  stocks?: number | null;
};

export type MarketConsensusBlock = {
  available: boolean;
  reason?: string;
  prop_snapshot_id?: number;
  source_sync_run_id?: number | null;
  as_of_time?: string | null;
  main_offer?: {
    prop_snapshot_id?: number | null;
    bookmaker?: string | null;
    line?: number | null;
    over_price?: number | null;
    under_price?: number | null;
  } | null;
  median_line?: number | null;
  min_line?: number | null;
  max_line?: number | null;
  line_dispersion?: number | null;
  distinct_line_count?: number;
  bookmaker_count?: number;
  offer_count?: number;
  same_line_book_count?: number;
  consensus_probability_more?: number | null;
  consensus_probability_less?: number | null;
  best_more?: Record<string, unknown> | null;
  best_less?: Record<string, unknown> | null;
  excluded_bookmakers?: string[];
  warnings?: string[];
};

export type EvidencePacket = {
  player: { id: number; name: string };
  game: { id: number; home_team: string; away_team: string; commence_time: string | null };
  market: {
    source?: string | null;
    source_label?: string | null;
    source_trust?: string | null;
    provisional?: boolean;
    learning_eligible?: boolean;
    bookmaker: string;
    prop_type: string;
    market_label: string;
    line_value: number;
    over_price: number | null;
    under_price: number | null;
    source_updated_at: string | null;
    ingested_at: string | null;
  };
  market_consensus?: MarketConsensusBlock | null;
  projection: Record<string, unknown>;
  minutes: Record<string, number | null>;
  minutes_projection?: Record<string, unknown> | null;
  minutes_scenarios?: Record<string, unknown> | null;
  rates: Record<string, number | string | null>;
  component_projection?: Record<string, unknown> | null;
  role_usage_context?: Record<string, unknown> | null;
  mean_adjustments?: Array<Record<string, unknown>> | null;
  uncertainty?: Record<string, unknown> | null;
  projection_diagnostics?: Record<string, unknown> | null;
  probability_model?: Record<string, unknown> | null;
  shadow_projection_v3_2?: V32ShadowProjection | null;
  shadow_projection_v3_3?: V33ShadowProjection | null;
  shadow_projection_v3_4?: V34ShadowProjection | null;
  shadow_projection_v3_5?: V35ShadowProjection | null;
  shadow_projection_v4?: V4ShadowProjection | null;
  shadow_projection_v5?: V5ShadowProjection | null;
  recent_logs: EvidenceLog[];
  match_provenance: {
    matched: boolean;
    match_method: string;
    match_confidence: number;
    verified?: boolean;
    stats_player_id: number | null;
    stats_source_player_id: string | null;
    logs_sample_size: number;
  };
  team_assignment?: TeamAssignmentBlock;
  availability?: AvailabilityBlock;
  teammate_context?: Record<string, unknown>;
  opponent_context?: Record<string, unknown>;
  role_matchup_context?: RoleMatchupContextBlock;
  game_context?: GameContextBlock;
  readiness?: ReadinessBlock;
  context_adjustments?: Record<string, unknown>;
  context_refresh?: {
    latest_run?: ContextRefreshRun | null;
    prop_impacts?: Array<Record<string, unknown>>;
    context_review?: ContextReviewBlock;
  };
  market_vs_model?: MarketVsModelBlock;
  corroboration?: CorroborationBlock;
  data_quality?: DataQualityBlock;
  conviction?: ConvictionBlock;
  calibration?: CalibrationBlock;
  hermes_edge_analysis?: HermesEdgeAnalysis | null;
  drivers: string[];
  risks: string[];
  missing_data: string[];
  formula: string;
};

export type ResultsData = {
  byLabel: Array<Record<string, unknown>>;
  byMarket: Array<Record<string, unknown>>;
  grading: { graded_count: number; hit_rate: number | null; avg_projection_error: number | null };
  hitRateByLabel: Array<Record<string, unknown>>;
  hitRateByType: Array<Record<string, unknown>>;
  skipped?: { skipped_count: number };
};

export type MatchingStatus = {
  summary?: Record<string, number>;
  total_prop_players: number;
  matched_players: number;
  high_confidence_matches?: number;
  unmatched_players: number;
  ambiguous_players?: number;
  ambiguous_matches?: number;
  low_confidence_matches: number;
  manual_overrides?: number;
  source_id_matches?: number;
  team_aware_matches?: number;
  unmatched: Array<Record<string, unknown>>;
  ambiguous?: Array<Record<string, unknown>>;
  low_confidence: Array<Record<string, unknown>>;
  manual_override_rows?: Array<Record<string, unknown>>;
};

export type MatchingReviewQueue = {
  summary: Record<string, number>;
  rows: Array<Record<string, unknown>>;
  all_rows?: Array<Record<string, unknown>>;
};

export type MatchingCandidate = {
  stats_player_id: number;
  stats_player_name: string;
  stats_source_id: string | null;
  latest_source_player_id: string | null;
  team_name: string | null;
  logs_sample_size: number;
  latest_game_date: string | null;
};

export type MatchingOverridePayload = {
  prop_player_id?: number | null;
  prop_player_name?: string | null;
  prop_team_name?: string | null;
  stats_source_id?: string | null;
  stats_player_id?: number | null;
  stats_player_name?: string | null;
  verified_by?: string | null;
  notes?: string | null;
};

export type ManualInjuryPayload = {
  player_name: string;
  team_name?: string | null;
  team?: string | null;
  status: string;
  injury_description?: string | null;
  note?: string | null;
  report_date?: string | null;
  game_id?: number | null;
  expires_at?: string | null;
  status_scope?: string | null;
};

export type InjuryStatusRow = {
  id: number;
  player_id: number | null;
  player_name?: string | null;
  source_player_name: string;
  team_name: string | null;
  status: string;
  injury_description: string | null;
  source: string;
  fetched_at: string | null;
  freshness_status: string;
  expires_at?: string | null;
  expired_at?: string | null;
  status_scope?: string | null;
  note?: string | null;
};

export type InjuryStatusData = {
  source: string;
  latestReport: Record<string, unknown> | null;
  playersCovered: number;
  staleOrMissingCount: number;
  statusCounts: Array<Record<string, unknown>>;
  statusSummary?: Record<string, number>;
  freshnessSummary?: Record<string, number>;
  manualStatuses?: number;
  currentStatuses?: InjuryStatusRow[];
  health?: "healthy" | "stale" | "failing" | "never_run";
  healthy?: boolean;
  freshStatusCount?: number;
  entriesParsed?: number | null;
  unmatched?: Array<{ player_name?: string | null; team_name?: string | null; status?: string | null }>;
  warnings?: string[];
};

export type AvailabilityReviewQueue = {
  summary: Record<string, number>;
  coverage?: Record<string, unknown> | null;
  decisions?: Array<Record<string, unknown>>;
  rows: Array<Record<string, unknown>>;
};

export type ProjectionAudit = {
  total_latest_props: number;
  model_counts: Record<string, number>;
  player_history_v1: number;
  player_history_v2?: number;
  player_history_v3?: number;
  fallback_market_proxy_v0: number;
  missing_logs: number;
  low_sample_size: number;
  low_confidence_matches: number;
  sample_size_buckets: Record<string, number>;
  coverage?: Record<string, Record<string, unknown>>;
  blockers?: BlockerSummary;
  warnings: string[];
};

export type QualityMetric = {
  count?: number;
  graded_count?: number;
  hit_rate?: number | null;
  average_projection_error?: number | null;
  mae?: number | null;
  average_confidence?: number | null;
  average_probability?: number | null;
  calibration_gap?: number | null;
  clv_available_count?: number;
  beat_closing_line_rate?: number | null;
  average_side_adjusted_clv?: number | null;
  small_sample_warning?: boolean;
  [key: string]: unknown;
};

export type ModelQualityCalibration = {
  summary: QualityMetric;
  probability_buckets: QualityMetric[];
  confidence_buckets: QualityMetric[];
  by_recommendation: QualityMetric[];
  by_readiness: QualityMetric[];
  by_market_type: QualityMetric[];
  by_model_version: QualityMetric[];
  warnings?: string[];
};

export type ModelQualityPerformance = {
  summary: QualityMetric;
  by_recommendation: QualityMetric[];
  by_readiness: QualityMetric[];
  by_market_type: QualityMetric[];
  by_model_version: QualityMetric[];
  by_side: QualityMetric[];
};

export type ModelQualityGroupedPerformance = ModelQualityPerformance & {
  raw_duplicate_summary?: QualityMetric;
  grouped_count?: number;
  raw_duplicate_count?: number;
  duplicate_reduction?: number;
  game_date_count?: number;
  game_dates?: string[];
  cluster_primary_summary?: QualityMetric;
  by_raw_recommendation?: QualityMetric[];
  by_calibration_transition?: QualityMetric[];
  by_market_family?: QualityMetric[];
  by_calibrated_confidence_bucket?: QualityMetric[];
  by_availability_source?: QualityMetric[];
  by_context_status?: QualityMetric[];
  by_cluster_primary?: QualityMetric[];
  warnings?: string[];
};

export type ProjectionDiagnostics = {
  summary: QualityMetric & {
    bias?: number | null;
    minutes_mae?: number | null;
    minutes_bias?: number | null;
    minutes_driven_misses?: number;
    rate_driven_misses?: number;
    large_edge_failures?: number;
    role_position_conflicts?: number;
    raw_brier?: number | null;
    empirical_brier?: number | null;
    calibrated_brier?: number | null;
  };
  by_model_version: QualityMetric[];
  by_market_family: QualityMetric[];
  by_role_bucket: QualityMetric[];
  by_role_position?: QualityMetric[];
  by_minutes_volatility: QualityMetric[];
  by_teammate_context: QualityMetric[];
  by_matchup_rating: QualityMetric[];
  by_component_kind: QualityMetric[];
  by_minutes_regime?: QualityMetric[];
  by_minutes_scenario?: QualityMetric[];
  by_minutes_error?: QualityMetric[];
  by_position_source?: QualityMetric[];
  by_context_adjustment?: QualityMetric[];
  v3_1_shadow_comparison?: Record<string, unknown>;
  probability_reliability?: Array<Record<string, unknown>>;
  large_edge_examples?: Array<Record<string, unknown>>;
  warnings?: string[];
};

export type V32ShadowProjection = {
  model_version?: string;
  shadow_only?: boolean;
  projected_mean?: number | null;
  projected_median?: number | null;
  lower_bound?: number | null;
  upper_bound?: number | null;
  probability_more?: number | null;
  probability_less?: number | null;
  probability_push?: number | null;
  minutes_projection?: Record<string, unknown>;
  minutes_scenarios?: Record<string, unknown>;
  opportunity_projection?: Record<string, unknown>;
  component_projection?: Record<string, unknown>;
  probability_model?: Record<string, unknown>;
  projection_diagnostics?: Record<string, unknown>;
};

export type V32Validation = {
  model_version: string;
  status: string;
  paired_offer_count: number;
  cluster_primary_count: number;
  prospective_t60_count: number;
  prospective_t60_game_date_count: number;
  prospective: Record<string, unknown>;
  retrospective_observational: Record<string, unknown>;
  by_market_family: Array<Record<string, unknown>>;
  activation_gates: Record<string, boolean>;
  activation_eligible: boolean;
  warnings: string[];
};

export type V33ShadowProjection = V32ShadowProjection & {
  game_environment?: Record<string, unknown>;
};

export type V34ShadowProjection = V33ShadowProjection & {
  team_scoring_coherence?: Record<string, unknown>;
};

export type V35ShadowProjection = V34ShadowProjection & {
  rebound_opportunity?: Record<string, unknown>;
};

export type V33Validation = {
  model_version: string;
  status: string;
  paired_offer_count: number;
  cluster_primary_count: number;
  prospective_t60_count: number;
  prospective_t60_game_date_count: number;
  prospective: Record<string, unknown>;
  retrospective_observational: Record<string, unknown>;
  by_market_family: Array<Record<string, unknown>>;
  probability_sources: Array<Record<string, unknown>>;
  environment_segments: Array<Record<string, unknown>>;
  activation_gates: Record<string, boolean>;
  activation_eligible: boolean;
  warnings: string[];
};

export type V34Validation = V33Validation;

export type V35Validation = {
  model_version: string;
  scope: string;
  status: string;
  paired_rebound_count: number;
  prospective_t60_count: number;
  prospective_t60_game_date_count: number;
  prospective: Record<string, unknown>;
  retrospective_observational: Record<string, unknown>;
  by_side: Array<Record<string, unknown>>;
  by_history_sample: Array<Record<string, unknown>>;
  activation_gates: Record<string, boolean>;
  activation_eligible: boolean;
  warnings: string[];
};

export type ReboundPriceReliability = {
  summary: Record<string, number | null>;
  selected_offer: Record<string, Record<string, number | null>>;
  consensus_line: Record<string, Record<string, number | null>>;
  by_selected_consensus_line_gap: Array<Record<string, unknown>>;
  recommendation: string;
  warnings: string[];
};

export type GameEnvironmentReliability = {
  summary: Record<string, number>;
  segments: Array<Record<string, unknown>>;
  games: Array<Record<string, unknown>>;
  warnings: string[];
};

export type GameShockReliability = {
  summary: Record<string, number>;
  games: Array<Record<string, unknown>>;
  warnings: string[];
};

export type SlateReview = {
  game_date: string;
  selected_offer_count: number;
  cluster_primary_count: number;
  correlated_offers_excluded: number;
  active_v3: Record<string, number | null>;
  shadow_v3_2: Record<string, number | null>;
  shadow_v3_3?: Record<string, number | null>;
  shadow_v3_4?: Record<string, number | null>;
  shadow_coverage?: {
    eligible_count: number;
    available_count: number;
    missing_count: number;
    rate: number;
  };
  shadow_v3_3_coverage?: {
    eligible_count: number;
    available_count: number;
    missing_count: number;
    rate: number;
  };
  shadow_v3_4_coverage?: {
    eligible_count: number;
    available_count: number;
    missing_count: number;
    rate: number;
  };
  by_market_family: Array<Record<string, unknown>>;
  probability_buckets: Array<Record<string, unknown>>;
  edge_buckets: Array<Record<string, unknown>>;
  miss_attribution: Record<string, number>;
  examples: Array<Record<string, unknown>>;
  warnings: string[];
};

export type MarketBaselineStatus = {
  summary: Record<string, number | string | null>;
  by_market: Array<Record<string, unknown>>;
  examples: Array<Record<string, unknown>>;
  excluded_bookmakers: string[];
  warnings: string[];
};

export type ProspectiveReliability = {
  summary: Record<string, number | null>;
  models: Record<string, Record<string, number | null>>;
  by_market_family: Array<Record<string, unknown>>;
  by_context_status: Array<Record<string, unknown>>;
  by_probability_bucket?: Array<{
    bucket: string;
    count: number;
    active_v3: Record<string, number | null>;
    shadow_v3_2: Record<string, number | null>;
  }>;
  by_edge_bucket?: Array<{
    bucket: string;
    count: number;
    active_v3: Record<string, number | null>;
    shadow_v3_2: Record<string, number | null>;
  }>;
  probability_monotonicity?: Record<string, boolean | number | string | null>;
  edge_monotonicity?: Record<string, boolean | number | string | null>;
  early_review?: {
    ready: boolean;
    status: string;
    sample_target: number;
    game_date_target: number;
    remaining_samples: number;
    remaining_game_dates: number;
    activation_allowed: false;
  };
  activation?: {
    eligible: boolean;
    gates: Record<string, boolean>;
    mae_improvement: number | null;
    brier_improvement: number | null;
    major_market_regressions: Array<Record<string, unknown>>;
    automatic_activation_available: false;
  };
  capture_quality: Record<string, number | null>;
  activation_blockers: string[];
  warnings: string[];
};

export type ProbabilityCalibrationStatus = {
  profiles: Array<{
    id: number;
    model_version: string;
    scope_key: string;
    sample_count: number;
    game_date_count: number;
    trained_through: string | null;
    active: boolean;
    summary: Record<string, unknown>;
  }>;
  active_count: number;
  warnings: string[];
};

export type ModelComparison = {
  models: Array<{ model_version: string; count: number; mae: number | null; bias: number | null; hit_rate?: number | null; brier?: number | null }>;
  warnings: string[];
};

export type V4Metric = {
  count?: number;
  mae?: number | null;
  bias?: number | null;
  brier?: number | null;
  log_loss?: number | null;
  hit_rate?: number | null;
};

export type V4Comparison = {
  summary: { v3: V4Metric; v4: V4Metric };
  game_date_count: number;
  by_market_family: Array<{ market_family: string; v3: V4Metric; v4: V4Metric }>;
  bootstrap: Record<string, { dates?: number; mae_95_interval?: number[] | null; warning?: string | null }>;
  warnings: string[];
};

export type V4Validation = {
  model_version: string;
  latest_training_run?: Record<string, unknown> | null;
  walk_forward?: {
    prediction_count?: number;
    heldout_game_date_count?: number;
    targets?: Record<string, { v3_baseline_mae?: number | null; v4_mae?: number | null }>;
    aggregate_component_mae?: { v3?: number | null; v4?: number | null };
  };
  prospective: { count: number; game_date_count: number };
  comparison: V4Comparison;
  activation: { eligible: boolean; blockers: string[] };
};

export type V4ShadowProjection = {
  model_version?: string;
  projected_mean?: number | null;
  projected_median?: number | null;
  lower_bound?: number | null;
  upper_bound?: number | null;
  probability_more?: number | null;
  probability_less?: number | null;
  probability_push?: number | null;
  market_probability_more?: number | null;
  market_probability_less?: number | null;
  model_market_edge?: number | null;
  side?: string | null;
  label?: string | null;
  distribution?: Record<string, unknown> | null;
  feature_snapshot?: Record<string, unknown> | null;
};

export type V5ShadowProjection = V4ShadowProjection & {
  shadow_only?: boolean;
  confidence?: number | null;
  reliability?: {
    score?: number;
    label?: string;
    factors?: Record<string, unknown>;
    warnings?: string[];
  } | null;
  market_decision?: Record<string, unknown> | null;
  minutes_projection?: Record<string, unknown> | null;
  opportunity_components?: Record<string, unknown> | null;
  warnings?: string[];
};

export type V5Comparison = {
  evaluation_policy: string;
  active_model: string;
  shadow_model: string;
  eligible_sample_count: number;
  paired_sample_count: number;
  shadow_coverage_rate: number;
  game_date_count: number;
  active_v3: V4Metric;
  shadow_v5: V4Metric;
  market_baseline: V4Metric;
  by_market_family: Array<{ market_family: string; active_v3: V4Metric; shadow_v5: V4Metric; market_baseline: V4Metric }>;
  date_bootstrap: Record<string, { low: number; high: number } | null>;
  warnings: string[];
};

export type V5Validation = {
  model_version: string;
  status: "shadow_only";
  latest_training_run?: Record<string, unknown> | null;
  comparison: V5Comparison;
  activation: { eligible: false; blockers: string[] };
  warnings: string[];
};

export type ModelQualityConviction = {
  summary: QualityMetric & {
    total_prop_snapshots?: number;
    with_conviction?: number;
    coverage_rate?: number;
    graded_total?: number;
    graded_with_conviction?: number;
    graded_conviction_coverage_rate?: number;
    average_conviction?: number | null;
    average_corroboration?: number | null;
    average_data_quality?: number | null;
  };
  by_conviction_label: QualityMetric[];
  by_conviction_bucket: QualityMetric[];
  by_corroboration_bucket: QualityMetric[];
  by_data_quality_label: QualityMetric[];
  by_availability_segment?: QualityMetric[];
  by_signal: QualityMetric[];
  warnings?: string[];
};

export type ConvictionEvaluationCandidate = {
  group_id: string;
  game_id?: number | null;
  prop_snapshot_id: number;
  player_id: number;
  player_name: string;
  matchup: string;
  market_label: string;
  prop_type: string;
  bookmaker: string;
  line_value: number;
  recommended_side: string | null;
  recommendation: string;
  probability: number | null;
  confidence: number | null;
  readiness: ReadinessBlock;
  availability: AvailabilityBlock;
  conviction?: CompactConvictionBlock;
  market_vs_model?: MarketVsModelBlock;
  context_review?: ContextReviewBlock;
  hermes_edge_analysis?: HermesEdgeAnalysis | null;
  warnings?: string[];
  game_exposure_rank?: number;
  game_exposure_limit?: number;
};

export type ConvictionEvaluationRunPayload = {
  watch_ready_edges?: boolean;
  max_watch_count?: number;
  min_conviction_score?: number;
  labels?: string[];
  dry_run?: boolean;
  selected_group_ids?: string[];
  max_candidates_per_game?: number;
};

export type ConvictionEvaluationRun = {
  dry_run: boolean;
  watch_ready_edges: boolean;
  requested: Record<string, unknown>;
  coverage_summary: Record<string, number | string | null>;
  candidates: ConvictionEvaluationCandidate[];
  clean_candidates?: ConvictionEvaluationCandidate[];
  context_review_candidates?: ConvictionEvaluationCandidate[];
  game_exposure_excluded?: ConvictionEvaluationCandidate[];
  created_count: number;
  duplicate_count: number;
  skipped_count: number;
  skipped: Array<Record<string, unknown>>;
  items: WatchlistItem[];
  next_actions: string[];
};

export type OperatorSlate = {
  generated_at: string;
  board: {
    games: number;
    markets: number;
    offers: number;
    ready_edges: number;
    clean_ready_edges: number;
    context_warning_ready_edges: number;
    edges_needing_review: number;
    top_passes: number;
    latest_odds_sync_run_id: number | null;
    blockers?: BlockerSummary;
    alerts?: Array<{ level: string; message: string }>;
  };
  context: {
    latest_run?: ContextRefreshRun | null;
    hermes?: Record<string, unknown> | null;
    freshness_policy?: Record<string, unknown> | null;
  };
  hermes: HermesStatus;
  conviction_evaluation: {
    matching_candidates: number;
    selected_candidates: number;
    clean_candidate_count: number;
    context_review_candidate_count: number;
    policy_default_availability_candidates: number;
    next_actions: string[];
    candidates: ConvictionEvaluationCandidate[];
    clean_candidates?: ConvictionEvaluationCandidate[];
    context_review_candidates?: ConvictionEvaluationCandidate[];
  };
  watchlist: Record<string, number | string | null>;
  model_quality: Record<string, unknown>;
  quota: OddsRefreshEstimate;
  board_staleness?: BoardStaleness;
  availability_health?: {
    source?: string | null;
    health?: string | null;
    healthy?: boolean | null;
    freshStatusCount?: number | null;
    playersCovered?: number | null;
    entriesParsed?: number | null;
    warnings?: string[];
  };
  capture_readiness?: CaptureReadiness;
  evaluation_capture?: {
    generated_at: string;
    latest_board_sync_run_id: number | null;
    markets: string[];
    games: Array<{
      game_id: number;
      matchup: string;
      commence_time: string | null;
      status: "too_early" | "window_open" | "captured" | "missed" | "postponed" | "cancelled" | "missing_time";
      selected: boolean;
      window_start: string | null;
      window_end: string | null;
      recommended_start: string | null;
      recommended_end: string | null;
      duplicate_cooldown_warning: boolean;
      capture_eligible?: boolean;
      qualified_sample_count: number;
      qualified_market_count?: number;
      immutable_decision_count?: number;
      consensus_snapshot_count?: number;
      learning_eligible_count?: number;
      estimated_credits: number;
    }>;
    eligible_game_ids: number[];
    estimated_credits: number;
    player_markets?: string[];
    game_markets?: string[];
    include_game_context?: boolean;
    summary: Record<string, number>;
    warnings: string[];
  };
  evaluation_quality?: {
    prospective: Record<string, number | null>;
    capture_quality: Record<string, number | null>;
    market_baseline: Record<string, number | string | null>;
    integrity?: {
      source_categories: Array<Record<string, number | string | null>>;
      immutable_decision_coverage: Record<string, number | null>;
      calibration_eligible: boolean;
    };
    activation_blockers: string[];
  };
  scheduler?: Record<string, unknown>;
  recent_runs: OperatorStepRun[];
  recommended_next_action: string;
  warnings: string[];
};

export type OperatorStepRunPayload = {
  step: string;
  dry_run?: boolean;
  confirm_spend_quota?: boolean;
  selected_group_ids?: string[];
  selected_game_ids?: number[];
  include_game_context?: boolean;
  max_watch_count?: number;
  max_candidates_per_game?: number;
};

export type OperatorStepRun = {
  id?: number;
  step: string;
  status: string;
  dry_run: boolean;
  started_at?: string;
  finished_at?: string | null;
  duration_ms?: number | null;
  summary_json?: string;
  warnings_json?: string;
  error_message?: string | null;
};

export type OperatorStepResult = {
  step: string;
  status: string;
  dry_run: boolean;
  summary: Record<string, unknown>;
  warnings: string[];
  before: OperatorSlate;
  after: OperatorSlate;
  next_action: string;
  run: OperatorStepRun;
};

export type ResultsCoverage = {
  summary: Record<string, number>;
  by_reason: Array<Record<string, unknown>>;
  by_market: Array<Record<string, unknown>>;
  by_sync_run: Array<Record<string, unknown>>;
  examples: Array<Record<string, unknown>>;
  missing_player_log_groups?: Array<Record<string, unknown>>;
};

export type ClosingLinesData = {
  summary: Record<string, number>;
  by_method: Array<Record<string, unknown>>;
  by_market?: Array<Record<string, unknown>>;
  by_bookmaker?: Array<Record<string, unknown>>;
  by_sync_run?: Array<Record<string, unknown>>;
  examples: Array<Record<string, unknown>>;
};

export type ReconciliationAudit = {
  summary: Record<string, number>;
  linked: Array<Record<string, unknown>>;
  unlinked_odds_games: Array<Record<string, unknown>>;
  unlinked_espn_games: Array<Record<string, unknown>>;
  ambiguous: Array<Record<string, unknown>>;
  recommendations: string[];
};

export type ClvBlock = {
  available: boolean;
  same_book_available?: boolean;
  same_book_line_delta?: number | null;
  best_market_line_delta?: number | null;
  side_adjusted_clv?: number | null;
  price_delta?: number | null;
  beat_closing_line?: boolean;
  closing_line?: number | null;
  closing_bookmaker?: string | null;
  closing_snapshot_id?: number | null;
  method?: string | null;
  missing_reason?: string | null;
  warnings?: string[];
};

export type ProbabilityCoverage = {
  summary: Record<string, number>;
  missing_reasons: Array<Record<string, unknown>>;
  examples: Array<Record<string, unknown>>;
};

export type ClvReadiness = {
  summary: Record<string, number>;
  missing_reasons: Array<Record<string, unknown>>;
  next_actions: string[];
};

export type OddsMarketMode = "core" | "core_props_only" | "major" | "all" | "game_context_only" | "watchlist_only" | "secondary_only" | "custom";

export type OddsRefreshPayload = {
  market_mode?: OddsMarketMode;
  include_h2h?: boolean;
  force?: boolean;
  dry_run?: boolean;
  confirm_spend_quota?: boolean;
  custom_markets?: string[];
};

export type OddsRefreshEstimate = {
  market_mode: OddsMarketMode | string;
  event_count: number;
  player_markets: string[];
  game_markets: string[];
  regions: string[];
  estimated_credits_per_event: number;
  estimated_total_credits: number;
  latest_requests_remaining: number | null;
  latest_requests_used: number | null;
  quota?: OddsQuotaState;
  quota_safe: boolean;
  warnings: string[];
  no_op?: boolean;
  no_op_reason?: string | null;
  defaults?: Record<string, unknown>;
};

export type SourceCoverage = {
  sources: Array<Record<string, unknown>>;
  overlap: Record<string, unknown>;
  policy: Record<string, unknown>;
};

export type BoardSourceState = {
  active?: boolean;
  activation_id?: number | null;
  source: string;
  label: string;
  source_sync_run_id?: number | null;
  supplemental_run_id?: number | null;
  trust_level: "primary" | "experimental" | string;
  provisional: boolean;
  learning_eligible: boolean;
  activated_by?: string | null;
  activated_at?: string | null;
  deactivated_at?: string | null;
  expires_at?: string | null;
  expired?: boolean;
  warnings?: string[];
  metadata?: Record<string, unknown>;
  latest_activation?: Record<string, unknown> | null;
  latest_supplemental_run?: Record<string, unknown> | null;
};

export type BovadaBoardFallbackPayload = {
  supplemental_run_id?: number | null;
  dry_run?: boolean;
  confirm_experimental?: boolean;
};

export type BovadaProbePayload = {
  sport?: string;
  dry_run?: boolean;
  max_events?: number | null;
  detail_events_only?: boolean;
  store_raw?: boolean;
};

export type SourceCapturePayload = {
  cadence_slot?: "morning" | "midday" | "pre_tip" | "final_pre_tip" | "manual" | string;
  run_bovada?: boolean;
  dry_run?: boolean;
  max_events?: number | null;
  store_raw?: boolean;
  notes?: string | null;
};

export type SourceValidation = {
  generated_at: string;
  source: string;
  latest_coverage: SourceCoverage;
  history: SourceCaptureHistory;
  summary: Record<string, unknown>;
  examples: Record<string, unknown[]>;
  next_actions: string[];
};

export type SourceCaptureHistory = {
  source: string;
  days: number;
  count: number;
  snapshots: Array<Record<string, unknown>>;
};

export type SchedulerJob = {
  id: number;
  job_name: string;
  label: string;
  description?: string | null;
  enabled: boolean;
  schedule_type: string;
  interval_minutes?: number | null;
  run_window_start?: string | null;
  run_window_end?: string | null;
  timezone: string;
  config: Record<string, unknown>;
  last_run_at?: string | null;
  next_run_at?: string | null;
  last_status?: string | null;
  last_error?: string | null;
  last_warnings: string[];
};

export type SchedulerRun = {
  id: number;
  job_name: string;
  trigger_type: string;
  status: string;
  started_at: string;
  finished_at?: string | null;
  duration_ms?: number | null;
  summary: Record<string, unknown>;
  warnings: string[];
  error_message?: string | null;
  quota_used?: number | null;
  quota_remaining?: number | null;
  dry_run: boolean;
};

export type NotificationItem = {
  id: number;
  level: string;
  category: string;
  title: string;
  message: string;
  source?: string | null;
  action_label?: string | null;
  action_href?: string | null;
  read_at?: string | null;
  dismissed_at?: string | null;
  created_at: string;
  read: boolean;
  dismissed: boolean;
};

export type NotificationsData = {
  unread_count: number;
  visible_count: number;
  notifications: NotificationItem[];
};

export type RetentionPlan = {
  dry_run: boolean;
  db_path: string;
  db_size_bytes: number;
  params: Record<string, unknown>;
  candidates: Array<Record<string, unknown>>;
  warnings: string[];
};

export type SchedulerStatus = {
  enabled: boolean;
  mode: string;
  timezone: string;
  jobs: SchedulerJob[];
  recent_runs: SchedulerRun[];
  quota: Record<string, unknown>;
  source_validation: Record<string, unknown>;
  freshness: Record<string, SchedulerRun | null>;
  storage: Record<string, unknown>;
  notifications?: NotificationsData;
  active_notifications?: NotificationsData & { cutoff?: string; count?: number };
  warnings: string[];
};

export type SchedulerJobPatch = {
  enabled?: boolean;
  schedule_type?: "manual" | "interval" | "daily_slots" | string;
  interval_minutes?: number | null;
  run_window_start?: string | null;
  run_window_end?: string | null;
  config?: Record<string, unknown>;
};

export type SchedulerRunPayload = {
  force?: boolean;
  dry_run?: boolean;
  confirm_spend_quota?: boolean;
  config_override?: Record<string, unknown>;
};

export type SchedulerDailyCyclePayload = {
  dry_run?: boolean;
  mode?: "standard" | "no_paid_calls" | string;
  no_paid_calls?: boolean;
  include_trusted_odds?: boolean;
  include_supplemental_sources?: boolean;
  include_bovada_capture?: boolean;
  include_local_jobs?: boolean;
  force?: boolean;
};

export type ReadinessRepairBlocker = {
  reason: string;
  label: string;
  players: number;
  markets: number;
  safe_to_repair: boolean;
  repair_action: string | null;
  next_action: string;
};

export type ReadinessRepairPlan = {
  generated_at: string;
  board: Record<string, unknown>;
  blockers: ReadinessRepairBlocker[];
  recommended_next_action: {
    action: string;
    label: string;
    description: string;
  };
  ready_edges_count: number;
  edges_needing_review_count: number;
  can_watch_ready_edges: boolean;
  matching?: Record<string, unknown>;
  availability?: Record<string, unknown>;
  warnings: string[];
};

export type ReadinessRepairRunPayload = {
  dry_run?: boolean;
  actions?: string[] | null;
  watch_ready_edges?: boolean;
};

export type ModelQualityActivation = {
  ok: boolean;
  steps: Array<Record<string, unknown>>;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  warnings: string[];
  next_actions: string[];
  coverage: Record<string, unknown>;
  probability_coverage: Record<string, unknown>;
  clv_readiness: Record<string, unknown>;
  performance: Record<string, unknown>;
};

export type WatchlistMovement = {
  line_moved: boolean;
  line_delta: number | null;
  line_direction: "better" | "worse" | "neutral" | string;
  same_book_line?: number | null;
  same_book_line_delta?: number | null;
  same_book_line_direction?: "better" | "worse" | "neutral" | string;
  price_moved: boolean;
  over_price_delta: number | null;
  under_price_delta: number | null;
  best_book_changed: boolean;
  same_book_available?: boolean | null;
  recommendation_changed: boolean;
  old_recommendation: string | null;
  new_recommendation: string | null;
  confidence_delta: number | null;
  probability_delta: number | null;
  readiness_changed: boolean;
  old_readiness: string | null;
  new_readiness: string | null;
  availability_changed: boolean;
  old_availability: string | null;
  new_availability: string | null;
  summary: string;
};

export type WatchlistOffer = {
  prop_snapshot_id: number;
  sync_run_id: number | null;
  bookmaker: string;
  line_value: number;
  over_price: number | null;
  under_price: number | null;
  recommendation: string | null;
  recommended_side: string | null;
  probability: number | null;
  confidence: number | null;
  projected_mean: number | null;
  readiness_status: string | null;
  actionable: boolean;
  availability_status?: string | null;
  source_updated_at?: string | null;
};

export type SupplementalOffer = {
  id: number;
  source: string;
  provider: string;
  bookmaker: string | null;
  prop_type: string | null;
  market_label: string | null;
  line_value: number | null;
  over_price: number | null;
  under_price: number | null;
  source_updated_at: string | null;
  source_start_time?: string | null;
  source_home_team?: string | null;
  source_away_team?: string | null;
  fetched_at: string;
  confidence: number;
  parse_status: string;
  trusted_level: string;
  used_for_recommendation: boolean;
};

export type WatchlistEvent = {
  id: number;
  event_type: string;
  event_time: string;
  message: string;
  severity: string;
  old_value?: string | null;
  new_value?: string | null;
  payload?: Record<string, unknown>;
};

export type WatchlistItem = {
  id: number;
  prop_snapshot_id: number;
  game_id: number;
  player_id: number;
  player_name: string;
  prop_type: string;
  market_label: string;
  group_key: string;
  watched_side: string | null;
  watched_bookmaker: string | null;
  watched_line_value: number | null;
  created_from_readiness_status: string | null;
  created_from_recommendation_label: string | null;
  created_from_probability: number | null;
  created_from_confidence: number | null;
  created_from_projected_mean: number | null;
  notes: string | null;
  status: string;
  created_at: string;
  archived_at?: string | null;
  current_best_offer: WatchlistOffer | null;
  same_book_offer: WatchlistOffer | null;
  latest_offers: WatchlistOffer[];
  movement: WatchlistMovement;
  clv?: ClvBlock;
  at_watch_context?: {
    conviction?: { score?: number | null; label?: string | null };
    readiness?: { status?: string | null };
    availability?: { status?: string | null; source?: string | null; freshness?: string | null; policy_default?: boolean };
    market_vs_model?: { edge?: number | null; model_probability?: number | null; market_probability?: number | null };
    context_review?: ContextReviewBlock;
    top_signals?: string[];
    known_gaps?: string[];
    evaluation_sample?: boolean;
  };
  hermes_edge_analysis?: HermesEdgeAnalysis | null;
  supplemental_offers?: SupplementalOffer[];
  result: Record<string, unknown> | null;
  recent_events: WatchlistEvent[];
  event_count: number;
};

export type WatchlistData = {
  generated_at?: string;
  latest_offer_updated_at?: string | null;
  summary: {
    active: number;
    actionable: number;
    needs_review: number;
    line_moved: number;
    recommendation_changed: number;
    availability_changed: number;
    graded: number;
  };
  items: WatchlistItem[];
};

export type WatchlistHistory = {
  item: WatchlistItem;
  events: WatchlistEvent[];
  snapshots: Array<Record<string, unknown>>;
};

export type WatchlistCreatePayload = {
  prop_snapshot_id: number;
  group_id?: string | null;
  watched_side?: string | null;
  watched_bookmaker?: string | null;
  notes?: string | null;
};

export type BoardStaleness = {
  level: "info" | "warning" | "danger";
  status: "fresh" | "stale" | "slate_complete" | "unknown";
  age_minutes: number | null;
  past_games: number;
  upcoming_games: number;
  actionable: boolean;
  message: string;
};

export type OddsQuotaState = {
  remaining: number | null;
  used: number | null;
  source_sync_run_id: number | null;
  source_sync_status: string | null;
  observed_at: string | null;
  exhausted: boolean;
  warnings: string[];
};

/** Which evidence category a reported metric block was computed from. */
export type EvidenceDescriptor = {
  category: "prospective_t60" | "retrospective" | "legacy_unfiltered" | "counterfactual";
  activation_eligible: boolean;
  note: string;
  sample_count?: number;
};

export type ProductionSkillCheck = {
  evidence: EvidenceDescriptor;
  model_version?: string;
  count: number;
  game_date_count?: number;
  hit_rate?: number;
  play_count?: number;
  play_hit_rate?: number | null;
  model?: { brier: number; log_loss: number };
  market_no_vig?: { brier: number; log_loss: number };
  coin_flip_baseline?: { brier: number; log_loss: number };
  beats_coin_flip: boolean | null;
  beats_market: boolean | null;
  notice: string | null;
  warnings: string[];
};

export type CaptureReadiness = {
  chain_proven: boolean;
  trusted_immutable_decisions: number;
  prospective_t60_samples: number;
  learning_eligible_samples: number;
  learning_eligible_cluster_primary: number;
  learning_eligible_game_dates: number;
  required_samples: number;
  required_game_dates: number;
  samples_remaining: number;
  game_dates_remaining: number;
  message: string;
};

export type CaptureSelfCheckItem = {
  check: string;
  passed: boolean;
  detail: string;
  remediation: string | null;
};

export type CaptureSelfCheck = {
  sync_run_id: number | null;
  sync_run?: {
    status?: string | null;
    sync_type?: string | null;
    market_mode?: string | null;
    started_at?: string | null;
    finished_at?: string | null;
  };
  status: "pass" | "fail" | "no_capture";
  checks: CaptureSelfCheckItem[];
  failed_checks?: string[];
  counts: Record<string, number>;
  duplicate_primary_groups?: Array<Record<string, unknown>>;
  warnings: string[];
};

export type RateBacktestMethod = {
  method: string;
  label: string;
  is_baseline: boolean;
  by_stat: Record<string, number | null>;
  mae: number | null;
  sample: number;
  delta_percent: number | null;
  confidence_interval: { low: number | null; high: number | null; excludes_zero: boolean; samples: number } | null;
  dates_improved: number | null;
};

export type RateBacktest = {
  evidence: { category: string; activation_eligible: boolean; note: string; sample_count?: number };
  sample: { rows: number; players: number; game_dates: number; min_prior_games: number };
  baseline_method: string;
  methods: RateBacktestMethod[];
  best_candidate: RateBacktestMethod | null;
  ceiling: {
    oracle_mae: number | null;
    baseline_mae: number | null;
    estimable_share: number | null;
    irreducible_share: number | null;
    note: string;
    by_stat: Record<string, { baseline_mae: number | null; oracle_mae: number | null }>;
  };
  window_weight_profiles: Array<{
    game_count: number;
    last_3_weight_share?: number;
    last_5_weight_share?: number;
    last_10_weight_share?: number;
    effective_sample_size: number;
  }>;
  warnings: string[];
};
