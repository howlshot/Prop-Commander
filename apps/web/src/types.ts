export type RecommendationLabel = "PLAY" | "LEAN" | "PASS" | "AVOID" | string;

export type PropRow = {
  id: number;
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
  label: RecommendationLabel;
  side: string;
  quick_reason: string;
  drivers: string[];
  risks: string[];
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

