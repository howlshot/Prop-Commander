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

export type EvidencePacket = {
  player: { id: number; name: string };
  game: { id: number; home_team: string; away_team: string; commence_time: string | null };
  market: {
    bookmaker: string;
    prop_type: string;
    market_label: string;
    line_value: number;
    over_price: number | null;
    under_price: number | null;
    source_updated_at: string | null;
    ingested_at: string | null;
  };
  projection: Record<string, unknown>;
  minutes: Record<string, number | null>;
  rates: Record<string, number | string | null>;
  recent_logs: EvidenceLog[];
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
};
