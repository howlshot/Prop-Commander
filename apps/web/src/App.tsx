import { useCallback, useEffect, useMemo, useState, type MouseEvent } from "react";
import { Link, NavLink, Route, Routes, useNavigate, useParams } from "react-router-dom";
import {
  Activity,
  AlertTriangle,
  Archive,
  BarChart3,
  Bookmark,
  ChevronDown,
  ChevronUp,
  Database,
  Gauge,
  History,
  ListFilter,
  Loader2,
  Pencil,
  RefreshCcw,
  Search,
  Settings,
  ShieldCheck,
  Sparkles,
  Star,
  Trophy,
  Zap
} from "lucide-react";
import { api } from "./api";
import type {
  AvailabilityReviewQueue,
  BoardSourceState,
  BlockerSummary,
  ClosingLinesData,
  ClvReadiness,
  DashboardData,
  EvidenceLog,
  EvidencePacket,
  GroupedDashboardData,
  GroupedMarket,
  GroupedOffer,
  HermesEdgeAnalysis,
  HermesStatus,
  InjuryStatusData,
  MatchingCandidate,
  MatchingReviewQueue,
  MatchupSummary,
  MatchingStatus,
  ModelQualityCalibration,
  ModelQualityActivation,
  ConvictionEvaluationRun,
  ContextStatus,
  ModelQualityConviction,
  ModelQualityGroupedPerformance,
  ModelQualityPerformance,
  NotificationsData,
  OddsRefreshEstimate,
  OddsRefreshPayload,
  OperatorSlate,
  OperatorStepResult,
  PreGameContextResult,
  ProbabilityCoverage,
  ProbabilityCalibrationStatus,
  ModelComparison,
  V4Validation,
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
  SlateReview,
  ProjectionDiagnostics,
  ReadinessRepairPlan,
  ProjectionAudit,
  ReconciliationAudit,
  RetentionPlan,
  ResultsCoverage,
  RoleMatchupContextBlock,
  PropDetail,
  PropRow,
  ResultsData,
  SchedulerStatus,
  SourceCoverage,
  SourceValidation,
  CaptureReadiness,
  CaptureSelfCheck,
  EvidenceDescriptor,
  ProductionSkillCheck,
  RateBacktest,
  WatchlistData,
  WatchlistHistory,
  WatchlistItem
} from "./types";

const labelClass: Record<string, string> = {
  PLAY: "label label-play",
  LEAN: "label label-lean",
  PASS: "label label-pass",
  AVOID: "label label-avoid"
};

const convictionClass: Record<string, string> = {
  strong_play: "label label-play",
  play: "label label-play",
  lean: "label label-lean",
  pass: "label label-pass",
  avoid: "label label-avoid",
  needs_review: "label label-pass",
  unavailable: "label label-avoid"
};

function fmtPct(value: number | null | undefined) {
  if (value === null || value === undefined) return "-";
  return `${Math.round(value * 1000) / 10}%`;
}

function fmtNum(value: number | null | undefined, digits = 1) {
  if (value === null || value === undefined) return "-";
  return value.toFixed(digits);
}

function fmtMoney(value: number | null | undefined) {
  if (value === null || value === undefined) return "-";
  return value > 0 ? `+${value}` : String(value);
}

// Model-vs-market edge is a difference between two probabilities, so its unit is
// percentage points. Labelling it "pts" reads as a stat total on a points market.
function fmtEdgePoints(value: number | null | undefined) {
  if (value === null || value === undefined) return "-";
  return `${value > 0 ? "+" : ""}${value.toFixed(1)} pp`;
}

function chicagoDate(value = new Date()) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Chicago",
    year: "numeric",
    month: "2-digit",
    day: "2-digit"
  }).formatToParts(value);
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((item) => item.type === type)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")}`;
}

function sideText(value: string | null | undefined) {
  if (!value) return "-";
  return value === "MORE" ? "More" : value === "LESS" ? "Less" : value;
}

function statusTone(status: string | null | undefined) {
  if (status === "out" || status === "inactive") return "danger";
  if (status === "questionable" || status === "doubtful" || status === "unknown") return "warning";
  return "info";
}

function availabilitySourceLabel(source: string | null | undefined, freshness?: string | null) {
  if (freshness === "policy_default" || source === "availability_default_policy") return "policy-default";
  if (source === "manual") return "manual";
  if (!source) return "unknown";
  if (source.includes("official") || source.includes("wnba")) return "official";
  return source.replace(/_/g, " ");
}

function recommendationHelp(label: string | null | undefined) {
  if (label === "PLAY") return "Model sees enough edge and confidence for an actionable candidate.";
  if (label === "LEAN") return "Model sees some edge, but the case is not as strong as PLAY.";
  if (label === "PASS") return "Model is too close to the line, low confidence, or not worth action.";
  if (label === "AVOID") return "Model disagrees with the side or flags poor risk/reward.";
  return "Recommendation label from the projection and readiness rules.";
}

function convictionHelp(label: string | null | undefined, score: number | null | undefined) {
  const text = label ? label.replace(/_/g, " ") : "conviction";
  return `${text} ${score ?? ""}: combined score from model edge, data quality, corroboration, and market movement.`;
}

function calibrationHelp(calibration: GroupedOffer["calibration"] | null | undefined) {
  if (!calibration) return "Calibration guardrails were not applied.";
  const before = `${calibration.original_label ?? "raw"} ${calibration.original_confidence ?? "-"}`;
  const after = `${calibration.calibrated_label ?? "calibrated"} ${calibration.calibrated_confidence ?? "-"}`;
  const capReasons = calibration.caps?.map((cap) => cap.reason).filter(Boolean) ?? [];
  const reasons = [...(calibration.reasons ?? []), ...capReasons].filter(Boolean);
  return `Raw model: ${before}. Calibrated: ${after}. ${reasons.slice(0, 2).join(" ") || "No cap reason."}`;
}

function hermesEdgeLabel(analysis: HermesEdgeAnalysis | null | undefined) {
  if (!analysis) return "Ask Hermes";
  const verdict = String(analysis.verdict || analysis.status || "review").replace(/_/g, " ");
  if (analysis.status && analysis.status !== "success") return `Hermes ${analysis.status.replace(/_/g, " ")}`;
  return `Hermes ${verdict}`;
}

function hermesEdgeTone(analysis: HermesEdgeAnalysis | null | undefined) {
  const verdict = String(analysis?.verdict || analysis?.status || "").toLowerCase();
  if (["avoid", "failed", "timeout", "invalid_json", "unavailable"].includes(verdict)) return "danger";
  if (["caution", "disabled", "no_new_info"].includes(verdict) || Number(analysis?.warning_count ?? analysis?.warnings?.length ?? 0) > 0) return "warning";
  return "info";
}

function hermesEdgeSummary(analysis: HermesEdgeAnalysis | null | undefined) {
  if (!analysis) return "Ask Hermes for a focused, source-backed second look at this exact edge.";
  const parts = [
    analysis.recommended_action ? `Action: ${String(analysis.recommended_action).replace(/_/g, " ")}` : null,
    analysis.confidence ? `Confidence: ${analysis.confidence}` : null,
    analysis.source_count !== undefined ? `${analysis.source_count} sources` : analysis.sources_checked?.length ? `${analysis.sources_checked.length} sources` : null,
    analysis.top_risk ? `Risk: ${analysis.top_risk}` : null,
    analysis.top_support ? `Support: ${analysis.top_support}` : null,
    analysis.error_message ? `Error: ${analysis.error_message}` : null,
    analysis.warnings?.[0] ? `Warning: ${analysis.warnings[0]}` : null
  ].filter(Boolean);
  return parts.join(" · ") || "Focused Hermes result is stored for this prop.";
}

function readinessHelp(status: string | null | undefined) {
  if (status === "ready") return "Identity, logs, availability, and game context passed readiness checks.";
  if (status === "limited") return "Usable with caveats; at least one data quality issue limits conviction.";
  if (status === "needs_review") return "Blocked by identity, availability, logs, or context quality.";
  if (status === "unavailable") return "Player availability makes this non-actionable.";
  return "Readiness status controls whether an edge can be actionable.";
}

function availabilityHelp(source: string | null | undefined, freshness: string | null | undefined) {
  if (freshness === "policy_default" || source === "availability_default_policy") {
    return "No explicit injury status is stored; private MVP policy assumes available unless listed.";
  }
  if (source === "manual") return "Availability was manually reviewed and entered.";
  if (source?.includes("official") || source?.includes("wnba")) return "Availability came from an official or parsed injury source.";
  return "Availability source and freshness used by readiness and conviction.";
}

function contextReviewStatus(review: { context_review_status?: string; status?: string; warning_count?: number } | null | undefined) {
  return review?.context_review_status ?? review?.status ?? "missing";
}

function contextReviewTone(review: { context_review_status?: string; status?: string } | null | undefined) {
  const status = contextReviewStatus(review);
  if (status === "needs_review") return "danger";
  if (["warning", "missing", "stale"].includes(status)) return "warning";
  return "info";
}

function contextReviewLabel(review: { context_review_status?: string; status?: string; warning_count?: number; hermes_warning_count?: number; hermes_role_note_count?: number } | null | undefined) {
  const status = contextReviewStatus(review);
  const count = Number(review?.warning_count ?? 0);
  const hermes = Number(review?.hermes_warning_count ?? 0) + Number(review?.hermes_role_note_count ?? 0);
  if (status === "clean") return "context clean";
  if (status === "missing") return "context missing";
  if (status === "stale") return "context stale";
  return hermes ? `Hermes ${hermes}` : `context ${count || status}`;
}

function contextReviewHelp(review: { context_review_status?: string; status?: string; messages?: string[] } | null | undefined) {
  const status = contextReviewStatus(review);
  if (status === "clean") return "No latest prop-specific pre-game context warning is attached to this market.";
  if (status === "missing") return "No completed pre-game context run covers this game. Refresh context before automatic evaluation or watch selection.";
  if (status === "stale") return "The latest context run predates the board or is older than three hours. Refresh context before automatic evaluation or watch selection.";
  const message = review?.messages?.[0];
  return message ? `Latest pre-game context warning: ${message}` : "Latest pre-game context has advisory warnings for this market.";
}

function statHelp(label: string) {
  switch (label.toLowerCase()) {
    case "side":
      return "The model side for the selected best offer.";
    case "best line":
      return "The line attached to the best offer selected for this player and market.";
    case "proj":
      return "Projected mean from the current projection model.";
    case "prob":
      return "Estimated probability for the recommended side.";
    case "conf":
      return "Confidence score from model/data quality checks. Higher is better.";
    case "market":
      return "Sportsbook implied probability after market normalization where possible.";
    case "edge":
      return "Model probability minus market probability, shown in percentage points.";
    case "signals":
      return "Supporting / conflicting / missing corroboration signal counts.";
    default:
      return "";
  }
}

function marketHelp(label: string | null | undefined, propType?: string | null) {
  const key = String(propType || "").toLowerCase();
  const text = String(label || "").toLowerCase();
  const fullNames: Record<string, string> = {
    player_points: "Points",
    points: "Points",
    player_rebounds: "Rebounds",
    rebounds: "Rebounds",
    player_assists: "Assists",
    assists: "Assists",
    player_threes: "Made three-pointers",
    threes: "Made three-pointers",
    player_points_rebounds_assists: "PRA: Points + Rebounds + Assists",
    pra: "PRA: Points + Rebounds + Assists",
    player_points_rebounds: "PR: Points + Rebounds",
    pr: "PR: Points + Rebounds",
    player_points_assists: "PA: Points + Assists",
    pa: "PA: Points + Assists",
    player_rebounds_assists: "RA: Rebounds + Assists",
    ra: "RA: Rebounds + Assists",
    player_fantasy_points: "Fantasy points",
    fantasy: "Fantasy points",
    player_steals: "Steals",
    steals: "Steals",
    player_blocks: "Blocks",
    blocks: "Blocks",
    player_blocks_steals: "Stocks: Steals + Blocks",
    stocks: "Stocks: Steals + Blocks",
    player_turnovers: "Turnovers",
    turnovers: "Turnovers",
    player_field_goals: "Field goals made",
    player_free_throws: "Free throws made",
    player_double_double: "Double-double",
    player_triple_double: "Triple-double"
  };
  return fullNames[key] || fullNames[text] || `${label || "Market"} prop market.`;
}

function refreshModeLabel(mode: string | null | undefined) {
  const labels: Record<string, string> = {
    core: "Core + context",
    core_props_only: "Core props only",
    major: "Major + context",
    all: "All supported markets",
    watchlist_only: "Watchlist markets",
    game_context_only: "Game context only",
    secondary_only: "Secondary markets",
    bovada_fallback: "Bovada fallback"
  };
  return labels[String(mode || "")] || String(mode || "Current mode").replace(/_/g, " ");
}

function matchupTone(rating: string | null | undefined) {
  if (rating === "favorable") return "info";
  if (rating === "tough") return "warning";
  return "info";
}

function matchupLabel(context: RoleMatchupContextBlock | null | undefined) {
  if (!context) return "matchup unknown";
  const rating = context.rating && context.rating !== "unknown" ? context.rating : "matchup";
  return `${rating}: ${context.player_role?.label ?? "role"}`;
}

function matchupHelp(context: RoleMatchupContextBlock | null | undefined) {
  if (!context) return "Role matchup context is unavailable.";
  const sample = context.allowance?.season_sample_size ?? 0;
  const fact = context.fact || "Role matchup context compares this player's role bucket against what the opponent has allowed in stored logs.";
  const warning = context.warnings?.[0] ? ` Warning: ${context.warnings[0]}` : "";
  return `${fact} Sample: ${sample} player-games.${warning}`;
}

function sortValue(market: GroupedMarket, sortBy: string) {
  const offer = market.best_offer;
  if (sortBy === "conviction") return Number(market.conviction?.score ?? -1);
  if (sortBy === "confidence") return Number(offer.confidence ?? -1);
  if (sortBy === "probability") return Number(offer.probability ?? -1);
  if (sortBy === "player") return market.player_name.toLowerCase();
  if (sortBy === "market") return market.market_label.toLowerCase();
  return Number(market.market_vs_model?.edge_percentage_points ?? market.market_vs_model?.raw_probability_edge ?? -999);
}

function fmtTime(value: string | null | undefined) {
  if (!value) return "Time TBD";
  return new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit"
  }).format(new Date(value));
}

function fmtDate(value: string | null | undefined) {
  if (!value) return "-";
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric" }).format(new Date(value));
}

function asText(value: unknown, fallback = "-") {
  if (value === null || value === undefined || value === "") return fallback;
  return String(value);
}

function asNumber(value: unknown, fallback = 0) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function maybeNumber(value: unknown): number | null {
  if (value === null || value === undefined || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function projectionV2Chips(projection: { minutes_projection?: Record<string, unknown> | null; minutes_scenarios?: Record<string, unknown> | null; component_projection?: Record<string, unknown> | null; mean_adjustments?: Array<Record<string, unknown>> | null; projection_diagnostics?: Record<string, unknown> | null; role_usage_context?: Record<string, unknown> | null }) {
  const chips: Array<{ text: string; tone: "info" | "warning" | "danger"; help: string }> = [];
  const minutes = projection.minutes_projection ?? {};
  const volatility = Number(minutes.volatility_score ?? 0);
  if (minutes.projected !== undefined) {
    chips.push({
      text: volatility >= 65 ? "minutes volatile" : "minutes stable",
      tone: volatility >= 65 ? "warning" : "info",
      help: `Projected minutes: ${fmtNum(maybeNumber(minutes.projected), 1)}. Confidence ${minutes.minutes_confidence ?? "-"}, volatility ${minutes.volatility_score ?? "-"}.`
    });
  }
  const regime = (minutes.regime as Record<string, unknown> | undefined) ?? {};
  if (regime.detected) {
    chips.push({
      text: regime.confirmed ? `rotation ${String(regime.direction ?? "change")}` : "rotation watch",
      tone: regime.confirmed ? "info" : "warning",
      help: String(regime.reason ?? "Recent minutes differ from the prior rotation baseline.")
    });
  }
  const scenarios = projection.minutes_scenarios ?? {};
  if (scenarios.active) {
    const blowout = (scenarios.blowout_rotation as Record<string, unknown> | undefined) ?? {};
    chips.push({
      text: "blowout minutes risk",
      tone: "warning",
      help: `Blowout scenario weight ${fmtPct(maybeNumber(blowout.weight))}; expected minutes ${fmtNum(maybeNumber(scenarios.expected_minutes), 1)}.`
    });
  }
  const playerRole = ((projection.role_usage_context?.player_role as Record<string, unknown> | undefined) ?? {});
  const position = ((playerRole.position as Record<string, unknown> | undefined) ?? {});
  if (position.abbreviation) {
    chips.push({ text: "position verified", tone: "info", help: `Role uses ${String(position.abbreviation)} position from ${String(position.source ?? "matched player")}.` });
  }
  const component = projection.component_projection ?? {};
  if (component.kind) {
    chips.push({
      text: String(component.kind).includes("component") ? "component model" : String(component.kind).replace(/_/g, " "),
      tone: "info",
      help: "Projection mean is built from stat-specific components where possible instead of one direct blended rate."
    });
  }
  const adjustments = projection.mean_adjustments ?? [];
  if (adjustments.some((item) => String(item.type ?? "").startsWith("learned_"))) {
    chips.push({ text: "context profile active", tone: "info", help: "A residual-based context profile met its sample and game-date activation gates." });
  }
  const matchupAdjustment = adjustments.find((item) => item.type === "role_matchup");
  if (matchupAdjustment) {
    const pct = Number(matchupAdjustment.percent ?? 0);
    chips.push({
      text: `matchup ${pct >= 0 ? "+" : ""}${Math.round(pct * 100)}%`,
      tone: pct >= 0 ? "info" : "warning",
      help: String(matchupAdjustment.reason ?? "Bounded matchup context changed the projected mean.")
    });
  }
  const diagnostics = projection.projection_diagnostics ?? {};
  const warnings = Array.isArray(diagnostics.warnings) ? diagnostics.warnings : [];
  if (warnings.length) {
    chips.push({
      text: "role risk",
      tone: "warning",
      help: warnings.map(String).slice(0, 2).join(" ")
    });
  }
  return chips;
}

function watchKey(groupKey: string | null | undefined, side: string | null | undefined, book: string | null | undefined) {
  return `${groupKey ?? ""}|${side ?? ""}|${book ?? ""}`;
}

function Shell() {
  const nav = [
    { to: "/dashboard", label: "Board", icon: Gauge },
    { to: "/operator", label: "Operator", icon: ListFilter },
    { to: "/watchlist", label: "Watchlist", icon: Bookmark },
    { to: "/results", label: "Results", icon: BarChart3 },
    { to: "/model-quality", label: "Quality", icon: Activity },
    { to: "/settings", label: "Settings", icon: Settings }
  ];
  return (
    <div className="min-h-screen bg-command-ink text-white">
      <div className="fixed inset-0 -z-10 bg-[radial-gradient(circle_at_15%_10%,rgba(181,255,61,0.18),transparent_26%),radial-gradient(circle_at_82%_8%,rgba(89,215,255,0.14),transparent_24%),linear-gradient(180deg,#07080c_0%,#0c0e13_48%,#07080c_100%)]" />
      <header className="sticky top-0 z-20 border-b border-white/10 bg-command-ink/86 backdrop-blur-xl">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-3 sm:px-6">
          <Link to="/dashboard" className="flex items-center gap-3">
            <div className="grid h-10 w-10 place-items-center rounded-md border border-command-mint/45 bg-command-mint text-black shadow-glow">
              <Zap size={21} />
            </div>
            <div>
              <div className="text-base font-black uppercase tracking-normal">Prop Commander</div>
              <div className="text-xs text-white/55">WNBA command board</div>
            </div>
          </Link>
          <nav className="flex items-center gap-1 rounded-md border border-white/10 bg-white/[0.04] p-1">
            {nav.map((item) => {
              const Icon = item.icon;
              return (
                <NavLink key={item.to} to={item.to} className={({ isActive }) => `nav-pill ${isActive ? "nav-pill-active" : ""}`}>
                  <Icon size={16} />
                  <span>{item.label}</span>
                </NavLink>
              );
            })}
          </nav>
        </div>
      </header>
      <main className="mx-auto max-w-7xl px-4 py-5 sm:px-6 sm:py-7">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/dashboard" element={<Dashboard />} />
          <Route path="/operator" element={<OperatorPage />} />
          <Route path="/watchlist" element={<WatchlistPage />} />
          <Route path="/games/:gameId" element={<GamePage />} />
          <Route path="/props/:propId" element={<PropPage />} />
          <Route path="/players/:playerName" element={<PlayerPage />} />
          <Route path="/results" element={<ResultsPage />} />
          <Route path="/model-quality" element={<ModelQualityPage />} />
          <Route path="/settings" element={<SettingsPage />} />
        </Routes>
      </main>
    </div>
  );
}

function App() {
  return <Shell />;
}

function OperatorPage() {
  const [slate, setSlate] = useState<OperatorSlate | null>(null);
  const [lastResult, setLastResult] = useState<OperatorStepResult | null>(null);
  const [selectedWarningIds, setSelectedWarningIds] = useState<Set<string>>(new Set());
  const [selectedT60Ids, setSelectedT60Ids] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(true);
  const [busyStep, setBusyStep] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const nextSlate = await api.operatorSlate();
    setSlate(nextSlate);
    setSelectedT60Ids(new Set(nextSlate.evaluation_capture?.eligible_game_ids ?? []));
  }, []);

  useEffect(() => {
    setLoading(true);
    load()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [load]);

  async function runStep(step: string, options: { dryRun?: boolean; confirmSpendQuota?: boolean; selectedIds?: string[]; selectedGameIds?: number[] } = {}) {
    setBusyStep(step);
    setMessage(null);
    setError(null);
    try {
      if (step === "refresh_major_board" && !options.dryRun && !options.confirmSpendQuota) {
        const approved = window.confirm("Refresh core props and game context now? This can spend Odds API credits.");
        if (!approved) {
          setMessage("Core board refresh canceled.");
          setBusyStep(null);
          return;
        }
      }
      if (step === "capture_t60_core" && !options.dryRun && !options.confirmSpendQuota) {
        const approved = window.confirm("Capture core props plus spread and total for the selected T-60 games? This spends an estimated six Odds API credits per game.");
        if (!approved) {
          setMessage("T-60 capture canceled.");
          setBusyStep(null);
          return;
        }
        options.confirmSpendQuota = true;
      }
      const result = await api.runOperatorStep({
        step,
        dry_run: options.dryRun ?? true,
        confirm_spend_quota: Boolean(options.confirmSpendQuota),
        selected_group_ids: options.selectedIds ?? [],
        selected_game_ids: options.selectedGameIds ?? [],
        include_game_context: true,
        max_watch_count: 5
      });
      setLastResult(result);
      setSlate(result.after);
      setMessage(operatorResultMessage(result));
      if (step === "watch_selected_candidates" && !options.dryRun) setSelectedWarningIds(new Set());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Operator step failed");
    } finally {
      setBusyStep(null);
    }
  }

  if (loading) return <LoadingBlock label="Loading slate operator" />;

  const cleanCandidates = slate?.conviction_evaluation.clean_candidates ?? [];
  const warningCandidates = slate?.conviction_evaluation.context_review_candidates ?? [];
  const nextAction = slate?.recommended_next_action ?? "review_board";

  return (
    <div className="space-y-5">
      <section className="hero-band">
        <div>
          <div className="eyebrow">Daily Slate Operator</div>
          <h1>Run the board workflow</h1>
          <p className="max-w-3xl text-sm text-white/65">
            One surface for board readiness, context review, conviction candidates, watchlist handoff, and post-game quality checks.
          </p>
        </div>
        <button className="primary-button" onClick={() => load()} disabled={Boolean(busyStep)}>
          {busyStep ? <Loader2 className="animate-spin" size={18} /> : <RefreshCcw size={18} />}
          <span>{busyStep ? "Working" : "Reload status"}</span>
        </button>
      </section>

      {error && <Alert tone="danger" text={error} />}
      {message && <Alert tone={message.toLowerCase().includes("failed") ? "danger" : "warning"} text={message} />}
      {slate?.warnings?.map((warning) => <Alert key={warning} tone="warning" text={warning} />)}

      <section className="metric-grid">
        <Metric title="Ready edges" value={String(slate?.board.ready_edges ?? 0)} detail={`${slate?.board.clean_ready_edges ?? 0} clean, ${slate?.board.context_warning_ready_edges ?? 0} review`} icon={Sparkles} />
        <Metric title="Markets" value={String(slate?.board.markets ?? 0)} detail={`${slate?.board.games ?? 0} games on board`} icon={Database} />
        <Metric title="Watchlist" value={String(asNumber(slate?.watchlist.active))} detail="Active tracked props" icon={Bookmark} />
        <Metric title="Next step" value={operatorStepShortLabel(nextAction)} detail={operatorStepDescription(nextAction)} icon={Activity} />
      </section>

      <section className="operator-grid">
        <Panel title="T-60 Core + Context" icon={History}>
          <p className="panel-subtitle">Capture points, rebounds, assists, threes, spread, and total near 60 minutes before tip. Secondary markets and H2H are excluded.</p>
          <div className="operator-capture-list">
            {(slate?.evaluation_capture?.games ?? []).map((game) => (
              <label className="operator-capture-row" key={game.game_id}>
                <input
                  type="checkbox"
                  checked={selectedT60Ids.has(game.game_id)}
                  disabled={!game.capture_eligible}
                  onChange={() => setSelectedT60Ids((current) => {
                    const next = new Set(current);
                    if (next.has(game.game_id)) next.delete(game.game_id); else next.add(game.game_id);
                    return next;
                  })}
                />
                <span>
                  <strong>{game.matchup}</strong>
                  <small>{game.status.replace(/_/g, " ")} · {fmtTime(game.commence_time)}</small>
                  <small>
                    {game.estimated_credits} credits · {game.immutable_decision_count ?? 0} frozen decisions · {game.consensus_snapshot_count ?? 0} consensus rows
                  </small>
                </span>
                <span className={`status-pill ${game.capture_eligible ? "status-live" : ""}`}>
                  {game.duplicate_cooldown_warning ? "cooldown" : `${game.qualified_sample_count} samples`}
                </span>
              </label>
            ))}
          </div>
          {!slate?.evaluation_capture?.games?.length && <div className="empty-state">No current-board games are available for T-60 capture.</div>}
          <div className="button-row mt-3">
            <button className="ghost-button" onClick={() => runStep("capture_t60_core", { dryRun: true, selectedGameIds: [...selectedT60Ids] })} disabled={busyStep === "capture_t60_core"}>Dry run</button>
            <button className="primary-button" onClick={() => runStep("capture_t60_core", { dryRun: false, selectedGameIds: [...selectedT60Ids] })} disabled={!selectedT60Ids.size || busyStep === "capture_t60_core"}>
              <RefreshCcw size={16} />
              <span>Capture selected ({slate?.evaluation_capture?.estimated_credits ?? 0} est.)</span>
            </button>
          </div>
          <FactList title="Capture warnings" items={slate?.evaluation_capture?.warnings ?? []} />
        </Panel>

        <Panel title="Today Status" icon={Gauge}>
          <div className="stat-grid">
            <Stat label="Clean eval candidates" value={String(slate?.conviction_evaluation.clean_candidate_count ?? cleanCandidates.length)} compact />
            <Stat label="Review candidates" value={String(slate?.conviction_evaluation.context_review_candidate_count ?? warningCandidates.length)} compact />
            <Stat label="Hermes" value={asText(slate?.hermes.status, "unknown")} compact />
            <Stat label="Latest context" value={asText(slate?.context.latest_run?.status, "not run")} compact />
            <Stat label="T-60 samples" value={String(asNumber(slate?.evaluation_quality?.prospective.prospective_t60_count))} compact />
            <Stat label="T-60 dates" value={String(asNumber(slate?.evaluation_quality?.prospective.game_date_count))} compact />
            <Stat label="Market cover" value={fmtPct(maybeNumber(slate?.evaluation_quality?.prospective.market_consensus_coverage_rate))} compact />
            <Stat label="Quota estimate" value={String(slate?.quota.estimated_total_credits ?? "-")} compact />
            <Stat label="Quota left" value={asText(slate?.quota.quota?.remaining, "unknown")} compact />
            <Stat label="Learning evidence" value={String(asNumber(slate?.capture_readiness?.learning_eligible_cluster_primary))} compact />
            <Stat label="Board" value={asText(slate?.board_staleness?.status, "unknown").replace(/_/g, " ")} compact />
            <Stat label="Availability" value={asText(slate?.availability_health?.health, "unknown").replace(/_/g, " ")} compact />
          </div>
          {slate?.capture_readiness && !slate.capture_readiness.chain_proven ? (
            <Alert tone="warning" text={slate.capture_readiness.message} />
          ) : null}
          <div className="operator-next">
            <strong>Recommended next action</strong>
            <span>{operatorStepDescription(nextAction)}</span>
          </div>
        </Panel>

        <Panel title="Workflow Steps" icon={ListFilter}>
          <div className="operator-steps">
            <OperatorStepRow
              title="Check board and quota"
              detail="Estimate major-market refresh cost without spending credits."
              busy={busyStep === "estimate_refresh"}
              onDryRun={() => runStep("estimate_refresh", { dryRun: true })}
            />
            <OperatorStepRow
              title="Capture T-60 core + context"
              detail="Selected games only; four core player markets plus spread and total in one event refresh."
              busy={busyStep === "capture_t60_core"}
              onDryRun={() => runStep("capture_t60_core", { dryRun: true, selectedGameIds: [...selectedT60Ids] })}
              onRun={() => runStep("capture_t60_core", { dryRun: false, selectedGameIds: [...selectedT60Ids] })}
              runLabel="Capture"
              dangerous
            />
            <OperatorStepRow
              title="Refresh core board"
              detail="Explicit trusted Odds refresh using core props plus spreads and totals."
              busy={busyStep === "refresh_major_board"}
              onDryRun={() => runStep("refresh_major_board", { dryRun: true })}
              onRun={() => runStep("refresh_major_board", { dryRun: false, confirmSpendQuota: true })}
              runLabel="Refresh"
              dangerous
            />
            <OperatorStepRow
              title="Refresh context"
              detail="Update local pre-game context without Hermes."
              busy={busyStep === "refresh_context"}
              onDryRun={() => runStep("refresh_context", { dryRun: true })}
              onRun={() => runStep("refresh_context", { dryRun: false })}
            />
            <OperatorStepRow
              title="Run Hermes review"
              detail="Local-only advisory review for sources, role notes, and edge warnings."
              busy={busyStep === "hermes_review"}
              onDryRun={() => runStep("hermes_review", { dryRun: true })}
              onRun={() => runStep("hermes_review", { dryRun: false })}
            />
            <OperatorStepRow
              title="Dry-run conviction candidates"
              detail="Preview clean candidates for evaluation samples."
              busy={busyStep === "dry_run_conviction_eval"}
              onDryRun={() => runStep("dry_run_conviction_eval", { dryRun: true })}
            />
            <OperatorStepRow
              title="Watch top clean candidates"
              detail="Create evaluation samples from clean Ready Edges only."
              busy={busyStep === "watch_clean_eval_candidates"}
              onDryRun={() => runStep("watch_clean_eval_candidates", { dryRun: true })}
              onRun={() => runStep("watch_clean_eval_candidates", { dryRun: false })}
              runLabel="Watch clean"
            />
            <OperatorStepRow
              title="Refresh watchlist"
              detail="Update line movement and current offer state."
              busy={busyStep === "refresh_watchlist"}
              onDryRun={() => runStep("refresh_watchlist", { dryRun: true })}
              onRun={() => runStep("refresh_watchlist", { dryRun: false })}
            />
            <OperatorStepRow
              title="Post-game quality"
              detail="Compute closing proxies, grade finals, then activate Model Quality."
              busy={["compute_closing", "grade_finals", "activate_model_quality"].includes(busyStep ?? "")}
              onDryRun={() => runStep("activate_model_quality", { dryRun: true })}
              onRun={async () => {
                await runStep("compute_closing", { dryRun: false });
                await runStep("grade_finals", { dryRun: false });
                await runStep("activate_model_quality", { dryRun: false });
              }}
              runLabel="Run quality"
            />
          </div>
        </Panel>
      </section>

      <section className="operator-grid">
        <Panel title={`Clean Ready Edge Candidates (${cleanCandidates.length})`} icon={Sparkles}>
          <p className="panel-subtitle">These are preferred for automatic evaluation samples.</p>
          <OperatorCandidateList candidates={cleanCandidates.slice(0, 8)} empty="No clean evaluation candidates right now." />
        </Panel>
        <Panel title={`Needs Context Review (${warningCandidates.length})`} icon={AlertTriangle}>
          <p className="panel-subtitle">Warning candidates require explicit selection before watchlist creation.</p>
          <OperatorCandidateList
            candidates={warningCandidates.slice(0, 8)}
            empty="No context-warning candidates right now."
            selectable
            selectedIds={selectedWarningIds}
            onToggle={(groupId) => {
              setSelectedWarningIds((current) => {
                const next = new Set(current);
                if (next.has(groupId)) next.delete(groupId);
                else next.add(groupId);
                return next;
              });
            }}
          />
          <button
            className="ghost-button mt-3"
            disabled={!selectedWarningIds.size || busyStep === "watch_selected_candidates"}
            onClick={() => runStep("watch_selected_candidates", { dryRun: false, selectedIds: [...selectedWarningIds] })}
          >
            <Bookmark size={16} />
            <span>Watch selected review candidates</span>
          </button>
        </Panel>
      </section>

      <section className="operator-grid">
        <Panel title="Recent Operator Runs" icon={History}>
          <OperatorRunHistory runs={slate?.recent_runs ?? []} />
        </Panel>
        <Panel title="Last Step Result" icon={Activity}>
          {lastResult ? (
            <div className="space-y-3">
              <div className="button-row">
                <span className={`status-chip ${lastResult.status === "success" ? "status-chip-live" : ""}`}>{lastResult.status}</span>
                <span className="status-chip">{lastResult.dry_run ? "dry run" : "live"}</span>
                <span className="status-chip">{lastResult.step.replace(/_/g, " ")}</span>
              </div>
              {lastResult.warnings.length ? <Alert tone="warning" text={lastResult.warnings[0]} /> : null}
              <pre className="status-json compact-json">{JSON.stringify(lastResult.summary, null, 2)}</pre>
            </div>
          ) : (
            <div className="empty-state">Run a step to see its summary.</div>
          )}
        </Panel>
      </section>
    </div>
  );
}

function operatorResultMessage(result: OperatorStepResult) {
  if (result.status === "failed") return `${result.step.replace(/_/g, " ")} failed.`;
  if (result.status === "skipped") return `${result.step.replace(/_/g, " ")} skipped.`;
  const next = operatorStepDescription(result.next_action);
  return `${result.step.replace(/_/g, " ")} complete. Next: ${next}`;
}

function operatorStepShortLabel(step: string) {
  const labels: Record<string, string> = {
    estimate_refresh: "Estimate",
    refresh_context: "Context",
    dry_run_conviction_eval: "Evaluate",
    watch_clean_eval_candidates: "Watch",
    refresh_watchlist: "Watchlist",
    review_context_warnings: "Review",
    review_board: "Review",
    refresh_board_slate_complete: "Refresh",
    restore_odds_quota: "Quota"
  };
  return labels[step] ?? step.replace(/_/g, " ");
}

function operatorStepDescription(step: string | null | undefined) {
  const descriptions: Record<string, string> = {
    estimate_refresh: "Check refresh cost before spending quota.",
    refresh_major_board: "Refresh core props plus game context, with explicit quota confirmation.",
    refresh_context: "Run pre-game context refresh.",
    hermes_review: "Run advisory Hermes context review.",
    dry_run_conviction_eval: "Preview conviction candidates.",
    watch_clean_eval_candidates: "Watch clean candidates for evaluation.",
    watch_selected_candidates: "Watch explicitly selected review candidates.",
    refresh_watchlist: "Refresh watchlist before tip.",
    compute_closing: "Compute closing-line proxies.",
    grade_finals: "Grade final games.",
    activate_model_quality: "Activate post-game Model Quality analytics.",
    review_context_warnings: "Review Hermes/context-warning edges manually.",
    review_board: "Review board state and blockers.",
    refresh_board_slate_complete: "Every game on this board has started. Refresh to load a live slate before doing anything else.",
    restore_odds_quota: "The Odds API quota is exhausted. Restore credits before any refresh or T-60 capture."
  };
  return descriptions[step ?? ""] ?? "Continue the daily slate workflow.";
}

function OperatorStepRow({
  title,
  detail,
  busy,
  onDryRun,
  onRun,
  runLabel = "Run",
  dangerous = false
}: {
  title: string;
  detail: string;
  busy: boolean;
  onDryRun: () => void;
  onRun?: () => void | Promise<void>;
  runLabel?: string;
  dangerous?: boolean;
}) {
  return (
    <div className="operator-step-row">
      <div>
        <strong>{title}</strong>
        <span>{detail}</span>
      </div>
      <div className="button-row">
        <button className="ghost-button" onClick={onDryRun} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <Search size={16} />}
          <span>Dry run</span>
        </button>
        {onRun && (
          <button className={dangerous ? "ghost-button danger-text" : "primary-button"} onClick={onRun} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <Zap size={16} />}
            <span>{runLabel}</span>
          </button>
        )}
      </div>
    </div>
  );
}

function OperatorCandidateList({
  candidates,
  empty,
  selectable = false,
  selectedIds,
  onToggle
}: {
  candidates: OperatorSlate["conviction_evaluation"]["candidates"];
  empty: string;
  selectable?: boolean;
  selectedIds?: Set<string>;
  onToggle?: (groupId: string) => void;
}) {
  if (!candidates.length) return <div className="empty-state">{empty}</div>;
  return (
    <div className="operator-candidate-list">
      {candidates.map((candidate) => {
        const groupId = String(candidate.group_id ?? "");
        const selected = selectedIds?.has(groupId) ?? false;
        return (
          <div key={`${groupId}-${candidate.prop_snapshot_id}`} className="operator-candidate-card">
            {selectable && (
              <label className="select-row">
                <input type="checkbox" checked={selected} onChange={() => onToggle?.(groupId)} />
                <span>Select for explicit watch</span>
              </label>
            )}
            <Link to={`/props/${candidate.prop_snapshot_id}`}>
              <div className="spotlight-tags">
                <span className={convictionClass[candidate.conviction?.label ?? ""] ?? "label"}>{candidate.conviction?.label?.replace(/_/g, " ") ?? "conviction"} {candidate.conviction?.score ?? "-"}</span>
                <span className="context-chip context-info">{candidate.readiness?.status ?? "ready"}</span>
                {candidate.context_review && (
                  <span className={`context-chip context-${contextReviewTone(candidate.context_review)}`}>{contextReviewLabel(candidate.context_review)}</span>
                )}
              </div>
              <strong>{candidate.player_name}</strong>
              <span>{candidate.matchup} | {candidate.market_label} {candidate.line_value} | {sideText(candidate.recommended_side)}</span>
              <div className="mini-stat-row">
                <Stat label="Prob" value={fmtPct(candidate.probability)} compact />
                <Stat label="Conf" value={asText(candidate.confidence)} compact />
                <Stat label="Edge" value={fmtEdgePoints(candidate.market_vs_model?.edge_percentage_points ?? candidate.market_vs_model?.raw_probability_edge)} compact />
              </div>
            </Link>
            <HermesEdgeButton propSnapshotId={candidate.prop_snapshot_id} groupId={groupId} compact />
          </div>
        );
      })}
    </div>
  );
}

function OperatorRunHistory({ runs }: { runs: OperatorSlate["recent_runs"] }) {
  if (!runs.length) return <div className="empty-state">No operator steps have run yet.</div>;
  return (
    <div className="operator-run-list">
      {runs.slice(0, 10).map((run) => (
        <div className="operator-run-card" key={run.id ?? `${run.step}-${run.started_at}`}>
          <strong>{run.step.replace(/_/g, " ")}</strong>
          <div className="button-row">
            <span className={`status-chip ${run.status === "success" ? "status-chip-live" : ""}`}>{run.status}</span>
            <span className="status-chip">{run.dry_run ? "dry" : "live"}</span>
            <span className="status-chip">{fmtDate(run.started_at)}</span>
          </div>
          {run.error_message && <span className="text-xs text-command-pink">{run.error_message}</span>}
        </div>
      ))}
    </div>
  );
}

function Dashboard() {
  const [groupedData, setGroupedData] = useState<GroupedDashboardData | null>(null);
  const [rawData, setRawData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [fallbackMessage, setFallbackMessage] = useState<string | null>(null);
  const [includeSecondary, setIncludeSecondary] = useState(false);
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState("all");
  const [recommendation, setRecommendation] = useState("all");
  const [propType, setPropType] = useState("all");
  const [book, setBook] = useState("all");
  const [sortBy, setSortBy] = useState("edge");
  const [refreshMode, setRefreshMode] = useState<OddsRefreshPayload["market_mode"]>("core");
  const [showAllOffers, setShowAllOffers] = useState(true);
  const [reviewExpanded, setReviewExpanded] = useState(false);
  const [watchedKeys, setWatchedKeys] = useState<Set<string>>(new Set());
  const [watchMessage, setWatchMessage] = useState<string | null>(null);
  const [selectedReadyEdges, setSelectedReadyEdges] = useState<Set<string>>(new Set());
  const [repairPlan, setRepairPlan] = useState<ReadinessRepairPlan | null>(null);
  const [contextResult, setContextResult] = useState<PreGameContextResult | null>(null);
  const [boardSourceStatus, setBoardSourceStatus] = useState<BoardSourceState | null>(null);
  const [sourceSwitching, setSourceSwitching] = useState(false);

  const load = useCallback(async () => {
    setError(null);
    setFallbackMessage(null);
    try {
      const [grouped, watchlist, nextRepairPlan, nextBoardSourceStatus] = await Promise.all([
        api.dashboardGrouped(includeSecondary),
        api.watchlist().catch(() => null),
        api.readinessRepairPlan().catch(() => null),
        api.bovadaBoardFallback().catch(() => null)
      ]);
      setGroupedData(grouped);
      setRawData(null);
      setRepairPlan(nextRepairPlan);
      setBoardSourceStatus(nextBoardSourceStatus ?? grouped.board_source ?? null);
      if (watchlist) {
        setWatchedKeys(new Set(watchlist.items.map((item) => watchKey(item.group_key, item.watched_side, item.watched_bookmaker))));
      }
    } catch (err) {
      const message = err instanceof Error ? err.message : "Grouped dashboard failed";
      setFallbackMessage(`Grouped board unavailable. Showing raw board fallback. ${message}`);
      setGroupedData(null);
      setRepairPlan(null);
      setBoardSourceStatus(null);
      const raw = await api.dashboard(includeSecondary);
      setRawData(raw);
    }
  }, [includeSecondary]);

  useEffect(() => {
    setLoading(true);
    load()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [load]);

  const activeBoardSource = groupedData?.board_source ?? boardSourceStatus;
  const usingBovada = activeBoardSource?.source === "bovada_experimental";
  const latestBovadaRun = boardSourceStatus?.latest_supplemental_run;
  const bovadaAvailable = usingBovada || Boolean(latestBovadaRun);

  const matchupById = useMemo(() => {
    const map = new Map<number, MatchupSummary>();
    for (const matchup of groupedData?.matchups ?? []) map.set(matchup.game_id, matchup);
    return map;
  }, [groupedData?.matchups]);

  const marketMatchesScope = useCallback(
    (market: GroupedMarket) => {
      if (scope === "all") return true;
      const matchup = matchupById.get(market.game_id);
      if (scope === "today") return Boolean(matchup?.is_today);
      if (scope === "tomorrow") return Boolean(matchup?.is_tomorrow);
      if (scope.startsWith("game:")) return market.game_id === Number(scope.slice(5));
      return true;
    },
    [matchupById, scope]
  );

  const filteredMarkets = useMemo(() => {
    let base = groupedData?.markets ?? [];
    base = base.filter(marketMatchesScope);
    if (recommendation !== "all") {
      base = base.filter((market) => market.best_offer.recommendation === recommendation);
    }
    if (propType !== "all") {
      base = base.filter((market) => market.prop_type === propType);
    }
    if (book !== "all") {
      base = base.filter((market) => market.offers.some((offer) => offer.bookmaker === book));
    }
    if (query.trim()) {
      const needle = query.toLowerCase();
      base = base.filter((market) =>
        [
          market.player_name,
          market.market_label,
          market.prop_type,
          market.team,
          market.game.home_team,
          market.game.away_team,
          market.game.display_name,
          ...market.offers.map((offer) => offer.bookmaker)
        ]
          .join(" ")
          .toLowerCase()
          .includes(needle)
      );
    }
    return [...base].sort((a, b) => {
      const left = sortValue(a, sortBy);
      const right = sortValue(b, sortBy);
      if (typeof left === "string" || typeof right === "string") return String(left).localeCompare(String(right));
      return Number(right) - Number(left);
    });
  }, [book, groupedData?.markets, marketMatchesScope, propType, query, recommendation, sortBy]);

  const rawProps = useMemo(() => {
    const base = rawData?.props ?? [];
    if (!query.trim()) return base;
    const needle = query.toLowerCase();
    return base.filter((prop) =>
      [prop.player_name, prop.market_label, prop.bookmaker, prop.home_team, prop.away_team].join(" ").toLowerCase().includes(needle)
    );
  }, [rawData?.props, query]);

  const readyEdges = useMemo(() => {
    const base = groupedData?.ready_edges ?? groupedData?.top_edges ?? [];
    return base.filter(marketMatchesScope);
  }, [groupedData?.ready_edges, groupedData?.top_edges, marketMatchesScope, scope]);

  const topEdges = useMemo(() => {
    const base = groupedData?.top_edges ?? [];
    return base.filter(marketMatchesScope);
  }, [groupedData?.top_edges, marketMatchesScope, scope]);

  const topPasses = useMemo(() => {
    const base = groupedData?.top_passes ?? [];
    return base.filter(marketMatchesScope);
  }, [groupedData?.top_passes, marketMatchesScope, scope]);

  const edgesNeedingReview = useMemo(() => {
    const base = groupedData?.edges_needing_review ?? [];
    return base.filter(marketMatchesScope);
  }, [groupedData?.edges_needing_review, marketMatchesScope, scope]);

  const cleanReadyEdges = readyEdges.filter((market) => contextReviewStatus(market.context_review) === "clean");
  const reviewReadyEdges = readyEdges.filter((market) => contextReviewStatus(market.context_review) !== "clean");
  const spotlightCleanReadyEdges = cleanReadyEdges.slice(0, 10);
  const spotlightReviewReadyEdges = reviewReadyEdges.slice(0, 10);
  const spotlightTopPasses = topPasses.slice(0, 10);
  const spotlightReviewEdges = edgesNeedingReview.slice(0, 10);

  const propTypes = useMemo(() => {
    const values = new Map<string, string>();
    for (const market of groupedData?.markets ?? []) values.set(market.prop_type, market.market_label);
    return [...values.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [groupedData?.markets]);

  const books = useMemo(() => {
    const values = new Set<string>();
    for (const market of groupedData?.markets ?? []) {
      for (const offer of market.offers) values.add(offer.bookmaker);
    }
    return [...values].sort();
  }, [groupedData?.markets]);

  async function refresh() {
    setRefreshing(true);
    setError(null);
    setWatchMessage(null);
    try {
      if (usingBovada) {
        const confirmed = window.confirm(
          "Fetch the latest public Bovada WNBA lines and replace the provisional board? This spends no Odds API credits and remains excluded from trusted learning."
        );
        if (!confirmed) return;
        await api.probeBovada({ sport: "wnba", dry_run: false, max_events: 12, store_raw: true });
        await api.activateBovadaBoardFallback({ dry_run: false, confirm_experimental: true });
        setWatchMessage("Bovada provisional board refreshed. Run pre-game context again before selecting edges.");
      } else {
        const estimate = await api.estimateOddsRefresh({ market_mode: refreshMode, include_h2h: false });
        const remaining = estimate.latest_requests_remaining ?? "unknown";
        const confirmed = window.confirm(
          `Refresh ${refreshMode?.replace(/_/g, " ")} markets for ${estimate.event_count} games? Estimated cost: ${estimate.estimated_total_credits} credits. Known remaining: ${remaining}.`
        );
        if (!confirmed) return;
        await api.refreshToday({ market_mode: refreshMode, include_h2h: false, confirm_spend_quota: true });
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  async function switchBoardSource(source: "the_odds_api" | "bovada_experimental") {
    if ((usingBovada && source === "bovada_experimental") || (!usingBovada && source === "the_odds_api")) return;
    setSourceSwitching(true);
    setError(null);
    setWatchMessage(null);
    try {
      if (source === "bovada_experimental") {
        if (!bovadaAvailable) throw new Error("No stored Bovada probe is available. Run a Bovada refresh first.");
        const confirmed = window.confirm(
          "Switch to the latest stored Bovada board? It is experimental, single-book, and excluded from trusted grading and model learning."
        );
        if (!confirmed) return;
        await api.activateBovadaBoardFallback({ dry_run: false, confirm_experimental: true });
        setWatchMessage("Showing the latest stored Bovada provisional board. No provider call was made.");
      } else {
        await api.deactivateBovadaBoardFallback();
        setWatchMessage("Showing the latest stored trusted Odds API board. No provider call or quota spend occurred.");
      }
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Board source switch failed");
    } finally {
      setSourceSwitching(false);
    }
  }

  async function refreshContext(includeAi = false, includeHermes = false) {
    setRefreshing(true);
    setError(null);
    setWatchMessage(null);
    try {
      const gameIds =
        scope.startsWith("game:")
          ? [Number(scope.slice(5))]
          : scope === "today"
          ? groupedData?.matchups.filter((matchup) => matchup.is_today).map((matchup) => matchup.game_id)
          : scope === "tomorrow"
          ? groupedData?.matchups.filter((matchup) => matchup.is_tomorrow).map((matchup) => matchup.game_id)
          : null;
      const result = await api.preGameContextRefresh({
        game_ids: gameIds?.length ? gameIds : null,
        include_ai: includeAi,
        include_hermes: includeHermes,
        dry_run: false,
        refresh_injury_report: false
      });
      setContextResult(result);
      setWatchMessage(`Context refresh complete. ${result.affected_props} affected prop notes. Next: ${result.next_action}`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Context refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  async function watchOffer(market: GroupedMarket, offer: GroupedOffer) {
    setWatchMessage(null);
    try {
      const result = await api.createWatchlist({
        prop_snapshot_id: offer.prop_snapshot_id,
        group_id: market.group_id,
        watched_side: offer.recommended_side,
        watched_bookmaker: offer.bookmaker
      });
      setWatchMessage(result.duplicate ? "Already watched." : "Added to watchlist.");
      const watchlist = await api.watchlist();
      setWatchedKeys(new Set(watchlist.items.map((item) => watchKey(item.group_key, item.watched_side, item.watched_bookmaker))));
    } catch (err) {
      setWatchMessage(err instanceof Error ? err.message : "Watch failed");
    }
  }

  async function watchReadyEdges(all = false) {
    setWatchMessage(null);
    try {
      const result = await api.watchReadyEdges({
        all,
        group_ids: all ? null : [...selectedReadyEdges]
      });
      setWatchMessage(
        `Ready edges watched: ${asNumber(result.created_count)} added, ${asNumber(result.duplicate_count)} already watched, ${asNumber(result.skipped_count)} skipped.`
      );
      setSelectedReadyEdges(new Set());
      const watchlist = await api.watchlist();
      setWatchedKeys(new Set(watchlist.items.map((item) => watchKey(item.group_key, item.watched_side, item.watched_bookmaker))));
    } catch (err) {
      setWatchMessage(err instanceof Error ? err.message : "Watch ready edges failed");
    }
  }

  async function watchConvictionEvaluationCandidates() {
    setWatchMessage(null);
    try {
      const result = await api.convictionEvaluationRun({
        dry_run: false,
        watch_ready_edges: true,
        max_watch_count: 5,
        min_conviction_score: 58,
        labels: ["lean", "play", "strong_play"]
      });
      setWatchMessage(
        `Evaluation sample: ${asNumber(result.created_count)} added, ${asNumber(result.duplicate_count)} duplicates, ${asNumber(result.skipped_count)} skipped.`
      );
      const watchlist = await api.watchlist();
      setWatchedKeys(new Set(watchlist.items.map((item) => watchKey(item.group_key, item.watched_side, item.watched_bookmaker))));
    } catch (err) {
      setWatchMessage(err instanceof Error ? err.message : "Conviction evaluation watch failed");
    }
  }

  async function runReadinessRepair(payload: { dry_run?: boolean; actions?: string[]; watch_ready_edges?: boolean }) {
    setRefreshing(true);
    setWatchMessage(null);
    setError(null);
    try {
      const result = await api.runReadinessRepair(payload);
      const impact = (result.readiness_impact as Record<string, unknown> | undefined) ?? {};
      const after = (impact.after as Record<string, unknown> | undefined) ?? {};
      setWatchMessage(
        payload.dry_run
          ? `Repair dry run complete. Next: ${asText((result.next_action as Record<string, unknown> | undefined)?.label, "review blockers")}.`
          : `Repair complete. Ready edges: ${asNumber(after.ready_edges)}.`
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Readiness repair failed");
    } finally {
      setRefreshing(false);
    }
  }

  if (loading) return <LoadingBlock label="Loading command board" />;

  const alerts = groupedData?.alerts ?? rawData?.alerts ?? [];
  const summary = groupedData?.summary;
  const boardFreshness = groupedData?.board_freshness;
  const boardWindow = groupedData?.board_window;
  const currentMarkets = boardFreshness?.player_markets?.map((market) => marketHelp(null, market).split(":")[0]).join(", ");
  const boardStaleness = groupedData?.board_staleness;
  const boardWindowDetail = boardWindow
    ? [
        `${boardWindow.today_games} today`,
        `${boardWindow.tomorrow_games} tomorrow`,
        ...(boardWindow.later_games ? [`${boardWindow.later_games} later`] : []),
        ...(boardWindow.past_games ? [`${boardWindow.past_games} already started`] : [])
      ].join(" · ")
    : "Current board window";
  const nextReadyBlocker = asText(edgesNeedingReview[0]?.readiness?.reasons?.[0], "Clear identity, availability, and game-context blockers to create ready edges.");

  return (
    <div className="space-y-5">
      <section className="hero-band">
        <div>
          <div className="eyebrow">
            {boardStaleness?.status === "slate_complete"
              ? "Completed Slate"
              : boardStaleness?.status === "stale"
                ? "Stale Board"
                : "Current Board"}
          </div>
          <h1>WNBA prop board</h1>
          <p className="max-w-2xl text-sm text-white/65">
            {refreshModeLabel(boardFreshness?.market_mode)}: {currentMarkets || "stored player markets"}. Spreads and totals provide game context.
          </p>
          {boardStaleness && boardStaleness.status !== "fresh" ? (
            <p className="max-w-2xl text-sm text-amber-200/85">{boardStaleness.message}</p>
          ) : null}
        </div>
        <div className="hero-actions">
          <div className="source-switcher" role="group" aria-label="Board data source">
            <button
              type="button"
              className={`source-option ${!usingBovada ? "source-option-active" : ""}`}
              onClick={() => switchBoardSource("the_odds_api")}
              disabled={sourceSwitching || refreshing}
              aria-pressed={!usingBovada}
            >
              <Database size={16} />
              <span>Odds API<small>Trusted</small></span>
            </button>
            <button
              type="button"
              className={`source-option ${usingBovada ? "source-option-active source-option-experimental" : ""}`}
              onClick={() => switchBoardSource("bovada_experimental")}
              disabled={sourceSwitching || refreshing || !bovadaAvailable}
              aria-pressed={usingBovada}
              title={bovadaAvailable ? "Use the latest stored Bovada probe" : "No stored Bovada probe is available"}
            >
              <Gauge size={16} />
              <span>Bovada<small>Experimental</small></span>
            </button>
          </div>
          <span className="source-meta">
            {sourceSwitching ? "Switching stored board source..." : `${activeBoardSource?.label ?? "Stored board"} · ${activeBoardSource?.provisional ? "provisional" : "trusted"}`}
          </span>
          <div className="button-row">
            {!usingBovada && (
              <select className="refresh-mode-select" value={refreshMode} onChange={(event) => setRefreshMode(event.currentTarget.value as OddsRefreshPayload["market_mode"])} aria-label="Odds refresh mode">
                <option value="core">Core + context</option>
                <option value="core_props_only">Core props only</option>
                <option value="major">Major + context</option>
                <option value="watchlist_only">Watchlist only</option>
                <option value="game_context_only">Game context only</option>
              </select>
            )}
            <button className="primary-button" onClick={refresh} disabled={refreshing || sourceSwitching}>
              {refreshing ? <Loader2 className="animate-spin" size={18} /> : <RefreshCcw size={18} />}
              <span>{refreshing ? "Refreshing" : usingBovada ? "Refresh Bovada" : "Estimate + refresh"}</span>
            </button>
          </div>
        </div>
      </section>

      {error && <Alert tone="danger" text={error} />}
      {watchMessage && <Alert tone={watchMessage.includes("failed") || watchMessage.includes("not") ? "danger" : "warning"} text={watchMessage} />}
      {fallbackMessage && <Alert tone="warning" text={fallbackMessage} />}
      {boardFreshness?.sync_run_id && <Alert tone={boardFreshness.provisional ? "warning" : "info"} text={`${boardFreshness.source_label ?? "Board source"} refresh #${boardFreshness.sync_run_id}: ${asText(boardFreshness.status)} at ${fmtDate(boardFreshness.finished_at ?? boardFreshness.started_at)} · ${refreshModeLabel(boardFreshness.market_mode)} · ${boardFreshness.offer_count} offers${boardFreshness.provisional ? " · provisional / excluded from trusted learning" : ""}.`} />}
      {alerts.map((alert) => <Alert key={alert.message} tone={alert.level} text={alert.message} />)}

      <section className="metric-grid">
        <Metric title="Games" value={String(summary?.games ?? rawData?.games.length ?? 0)} detail={boardWindowDetail} icon={Trophy} />
        <Metric title="Markets" value={String(summary?.markets ?? rawData?.props.length ?? 0)} detail={`${summary?.offers ?? rawData?.props.length ?? 0} sportsbook offers`} icon={Database} />
        <Metric
          title="Ready edges"
          value={String(readyEdges.length || rawData?.topEdges.length || 0)}
          detail={`${groupedData?.summary.cluster_secondary_ready_edges ?? 0} correlated hidden, ${groupedData?.summary.nonpositive_market_edge_markets ?? edgesNeedingReview.length} lack positive market edge`}
          icon={Sparkles}
        />
        <Metric
          title="Calibration"
          value={`${summary?.raw_play_markets ?? "-"} → ${summary?.calibrated_play_markets ?? "-"}`}
          detail={`${summary?.play_to_lean_markets ?? 0} raw PLAYs held at LEAN`}
          icon={ShieldCheck}
        />
        <Metric title="Match risk" value={String(summary?.low_confidence_matches ?? "-")} detail="Low-confidence grouped markets" icon={ShieldCheck} />
      </section>
      {summary?.top_calibration_reasons?.length ? (
        <section className="operator-callout">
          <div>
            <strong>Calibration guardrails</strong>
            <span>
              Top reason: {summary.top_calibration_reasons[0].reason} ({summary.top_calibration_reasons[0].count} markets).
            </span>
          </div>
        </section>
      ) : null}
      {groupedData && (
        <section className="operator-callout">
          <div>
            <strong>Daily Slate Operator</strong>
            <span>
              Run context, Hermes review, conviction evaluation, watchlist handoff, and post-game quality checks from one guided workflow.
            </span>
          </div>
          <Link className="primary-button" to="/operator">
            <ListFilter size={18} />
            <span>Open Operator</span>
          </Link>
        </section>
      )}
      {groupedData && (
        <FixReadyEdgesCard
          plan={repairPlan}
          grouped={groupedData}
          busy={refreshing}
          onDryRun={() => runReadinessRepair({ dry_run: true })}
          onVerify={() => runReadinessRepair({ dry_run: false, actions: ["verify_safe_identities", "recompute_readiness"] })}
          onRepairTeams={() => runReadinessRepair({ dry_run: false, actions: ["repair_current_board_teams", "recompute_readiness"] })}
          onInfer={() => runReadinessRepair({ dry_run: false, actions: ["infer_availability", "recompute_readiness"] })}
          onWatchReady={() => runReadinessRepair({ dry_run: false, actions: ["watch_ready_edges"], watch_ready_edges: true })}
        />
      )}
      {groupedData?.blockers && <BlockerSummaryCard blockers={groupedData.blockers} />}

      {groupedData ? (
        <>
          <PreGameContextCard
            latestRun={groupedData.context_refresh ?? null}
            result={contextResult}
            busy={refreshing}
            onRefresh={() => refreshContext(false)}
            onAiRefresh={() => refreshContext(true)}
            onHermesRefresh={() => refreshContext(false, true)}
          />
          <section className="layout-grid">
            <Panel title={`Ready edges (${readyEdges.length})`} icon={Sparkles}>
              {readyEdges.length ? (
                <>
                  <p className="panel-subtitle">
                    Showing top 10 cluster-primary clean candidates first. {groupedData.summary.cluster_secondary_ready_edges ?? 0} correlated ready edges remain available in the full board.
                  </p>
                  <div className="button-row mb-3">
                    <button className="ghost-button" onClick={() => watchReadyEdges(false)} disabled={!selectedReadyEdges.size}>
                      <Bookmark size={16} />
                      <span>Watch selected</span>
                    </button>
                    <button className="ghost-button" onClick={() => watchReadyEdges(true)}>
                      <Bookmark size={16} />
                      <span>Watch all ready</span>
                    </button>
                    <button className="ghost-button" onClick={watchConvictionEvaluationCandidates}>
                      <Star size={16} />
                      <span>Watch top eval</span>
                    </button>
                  </div>
                  <GroupedSpotlight
                    markets={spotlightCleanReadyEdges}
                    empty="No clean ready edges in the current filter."
                    selectable
                    selectedIds={selectedReadyEdges}
                    onHermesComplete={() => void load()}
                    onToggleSelected={(groupId) => {
                      setSelectedReadyEdges((current) => {
                        const next = new Set(current);
                        if (next.has(groupId)) next.delete(groupId);
                        else next.add(groupId);
                        return next;
                      });
                    }}
                  />
                  {reviewReadyEdges.length > 0 && (
                    <details className="review-details">
                      <summary>Needs context review ({reviewReadyEdges.length})</summary>
                      <GroupedSpotlight markets={spotlightReviewReadyEdges} empty="No context-warning ready edges in this filter." reviewMode onHermesComplete={() => void load()} />
                    </details>
                  )}
                </>
              ) : (
                <div className="empty-state">No ready edges yet. Next blocker: {nextReadyBlocker}</div>
              )}
            </Panel>
            <Panel title={`Top passes (${topPasses.length})`} icon={ShieldCheck}>
              <p className="panel-subtitle">Showing top 10 passes so the board leads with the clearest decisions.</p>
              <GroupedSpotlight markets={spotlightTopPasses} empty="Pass candidates appear after projections run." passMode onHermesComplete={() => void load()} />
            </Panel>
            <Panel title={`Value review (${edgesNeedingReview.length})`} icon={AlertTriangle}>
              <button className="collapse-button" onClick={() => setReviewExpanded((value) => !value)}>
                {reviewExpanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
                <span>{reviewExpanded ? "Hide review queue" : "Show review queue"}</span>
              </button>
              {reviewExpanded ? (
                <GroupedSpotlight markets={spotlightReviewEdges} empty="No blocked edges right now." reviewMode onHermesComplete={() => void load()} />
              ) : (
                <div className="empty-state compact">Collapsed by default. {edgesNeedingReview.length} ready-label markets lack a positive no-vig market edge or another value requirement.</div>
              )}
            </Panel>
          </section>

          <MatchupFilters matchups={groupedData.matchups} scope={scope} onScopeChange={setScope} />

          <section className="board-shell">
            <div className="board-toolbar">
              <div>
                <h2>Grouped prop board</h2>
                <p>{includeSecondary ? "All stored markets are grouped by player and prop." : "Major-market filter is active."}</p>
              </div>
              <div className="toolbar-actions">
                <label className="search-box">
                  <Search size={16} />
                  <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search player, matchup, prop, book" />
                </label>
                <button className="ghost-button" onClick={() => setIncludeSecondary((value) => !value)}>
                  <ListFilter size={16} />
                  <span>{includeSecondary ? "Major only" : "Show all"}</span>
                </button>
              </div>
            </div>
            <BoardControls
              recommendation={recommendation}
              onRecommendationChange={setRecommendation}
              propType={propType}
              onPropTypeChange={setPropType}
              propTypes={propTypes}
              book={book}
              onBookChange={setBook}
              books={books}
              sortBy={sortBy}
              onSortByChange={setSortBy}
              showAllOffers={showAllOffers}
              onShowAllOffersChange={setShowAllOffers}
            />
            <GroupedMarketBoard markets={filteredMarkets} showAllOffers={showAllOffers} watchedKeys={watchedKeys} onWatch={watchOffer} onHermesComplete={() => void load()} />
          </section>
        </>
      ) : (
        <section className="board-shell">
          <div className="board-toolbar">
            <div>
              <h2>Raw props</h2>
              <p>{includeSecondary ? "Secondary volatile markets are visible." : "Major-market filter is active."}</p>
            </div>
            <div className="toolbar-actions">
              <label className="search-box">
                <Search size={16} />
                <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search player, market, book" />
              </label>
              <button className="ghost-button" onClick={() => setIncludeSecondary((value) => !value)}>
                <ListFilter size={16} />
                <span>{includeSecondary ? "Major only" : "Show all"}</span>
              </button>
            </div>
          </div>
          <PropTable props={rawProps} />
        </section>
      )}
    </div>
  );
}

function MatchupFilters({
  matchups,
  scope,
  onScopeChange
}: {
  matchups: MatchupSummary[];
  scope: string;
  onScopeChange: (scope: string) => void;
}) {
  return (
    <section className="matchup-strip">
      <button className={`matchup-card scope-card ${scope === "all" ? "matchup-card-active" : ""}`} onClick={() => onScopeChange("all")}>
        <strong>All</strong>
        <span>{matchups.reduce((sum, matchup) => sum + matchup.grouped_market_count, 0)} markets</span>
      </button>
      <button className={`matchup-card scope-card ${scope === "today" ? "matchup-card-active" : ""}`} onClick={() => onScopeChange("today")}>
        <strong>Today</strong>
        <span>{matchups.filter((matchup) => matchup.is_today).length} games</span>
      </button>
      <button className={`matchup-card scope-card ${scope === "tomorrow" ? "matchup-card-active" : ""}`} onClick={() => onScopeChange("tomorrow")}>
        <strong>Tomorrow</strong>
        <span>{matchups.filter((matchup) => matchup.is_tomorrow).length} games</span>
      </button>
      {matchups.map((matchup) => (
        <button
          key={matchup.game_id}
          className={`matchup-card ${scope === `game:${matchup.game_id}` ? "matchup-card-active" : ""}`}
          onClick={() => onScopeChange(`game:${matchup.game_id}`)}
        >
          <div className="matchup-card-title">{matchup.display_name}</div>
          <div className="matchup-card-time">{fmtTime(matchup.start_time)}</div>
          <div className="matchup-card-stats">
            <span>{matchup.grouped_market_count} markets</span>
            <span>{matchup.prop_offer_count} offers</span>
            <span>{matchup.top_edge_count} edges</span>
          </div>
          {matchup.low_confidence_match_count > 0 && (
            <div className="match-warning">
              <AlertTriangle size={13} />
              <span>{matchup.low_confidence_match_count} low-conf matches</span>
            </div>
          )}
        </button>
      ))}
    </section>
  );
}

function BoardControls({
  recommendation,
  onRecommendationChange,
  propType,
  onPropTypeChange,
  propTypes,
  book,
  onBookChange,
  books,
  sortBy,
  onSortByChange,
  showAllOffers,
  onShowAllOffersChange
}: {
  recommendation: string;
  onRecommendationChange: (value: string) => void;
  propType: string;
  onPropTypeChange: (value: string) => void;
  propTypes: Array<[string, string]>;
  book: string;
  onBookChange: (value: string) => void;
  books: string[];
  sortBy: string;
  onSortByChange: (value: string) => void;
  showAllOffers: boolean;
  onShowAllOffersChange: (value: boolean) => void;
}) {
  return (
    <div className="board-controls">
      <select value={recommendation} onChange={(event) => onRecommendationChange(event.target.value)}>
        <option value="all">All recommendations</option>
        {["PLAY", "LEAN", "PASS", "AVOID"].map((label) => (
          <option key={label} value={label}>
            {label}
          </option>
        ))}
      </select>
      <select value={propType} onChange={(event) => onPropTypeChange(event.target.value)}>
        <option value="all">All prop types</option>
        {propTypes.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
      <select value={book} onChange={(event) => onBookChange(event.target.value)}>
        <option value="all">All books</option>
        {books.map((value) => (
          <option key={value} value={value}>
            {value}
          </option>
        ))}
      </select>
      <select value={sortBy} onChange={(event) => onSortByChange(event.target.value)}>
        <option value="edge">Sort: best edge</option>
        <option value="conviction">Sort: conviction</option>
        <option value="confidence">Sort: confidence</option>
        <option value="probability">Sort: probability</option>
        <option value="player">Sort: player A-Z</option>
        <option value="market">Sort: market</option>
      </select>
      <button className="ghost-button" onClick={() => onShowAllOffersChange(!showAllOffers)}>
        <span>{showAllOffers ? "Best offer only" : "Show all offers"}</span>
      </button>
    </div>
  );
}

function PreGameContextCard({
  latestRun,
  result,
  busy,
  onRefresh,
  onAiRefresh,
  onHermesRefresh,
  hermesStatus
}: {
  latestRun: GroupedDashboardData["context_refresh"];
  result: PreGameContextResult | null;
  busy: boolean;
  onRefresh: () => void;
  onAiRefresh: () => void;
  onHermesRefresh?: () => void;
  hermesStatus?: HermesStatus | null;
}) {
  const latest = result ?? latestRun;
  const warnings = result?.warnings ?? latestRun?.warnings ?? [];
  const metadata = latestRun?.metadata ?? {};
  const counts = result?.status_counts ?? ((metadata.status_counts as Record<string, number> | undefined) ?? {});
  const hermes = result?.hermes ?? ((metadata.hermes as PreGameContextResult["hermes"] | undefined) ?? null);
  const hermesSummary =
    result?.hermes?.summary ??
    ((metadata.hermes_summary as Record<string, unknown> | undefined) ?? ((metadata.hermes as Record<string, unknown> | undefined)?.summary as Record<string, unknown> | undefined) ?? {});
  const hermesState = hermes?.status ?? hermesStatus?.status ?? "not run";
  return (
    <section className="context-refresh-card">
      <div className="context-refresh-main">
        <div className="panel-heading">
          <Activity size={18} />
          <h2>Pre-Game Context</h2>
        </div>
        <p>
          Run this after the board loads and again 30-60 minutes before tip to catch late availability, teammate role-shift notes,
          and optional AI analyst warnings before watching edges.
        </p>
        <div className="context-refresh-stats">
          <Stat label="Last run" value={fmtDate((latestRun?.finished_at ?? latestRun?.started_at) || null)} compact />
          <Stat label="Players" value={String(result?.players_checked ?? latestRun?.players_checked ?? "-")} compact />
          <Stat label="Affected props" value={String(result?.affected_props ?? latestRun?.affected_props ?? "-")} compact />
          <Stat label="Policy-default" value={String(counts.policy_default ?? "-")} compact />
          <Stat label="Unavailable" value={String(counts.unavailable ?? "-")} compact />
          <Stat label="AI" value={String(result?.ai?.status ?? latestRun?.ai_status ?? "not run")} compact />
          <Stat label="Hermes" value={String(hermesState)} compact />
          <Stat label="Hermes role notes" value={asText(hermesSummary.role_note_count, "-")} compact />
          <Stat label="Hermes warnings" value={asText(hermesSummary.warning_count, "-")} compact />
          <Stat label="Hermes sources" value={asText(hermesSummary.sources_checked_count, "-")} compact />
        </div>
        {(result?.next_action || warnings[0]) && (
          <div className="context-refresh-note">
            <strong>{result?.next_action ?? "Review context warnings before selecting props."}</strong>
            {warnings.slice(0, 2).map((warning) => (
              <span key={warning}>{warning}</span>
            ))}
          </div>
        )}
      </div>
      <div className="context-refresh-actions">
        <button className="ghost-button" onClick={onRefresh} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
          <span>Refresh Context</span>
        </button>
        <button className="ghost-button" onClick={onAiRefresh} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <Sparkles size={16} />}
          <span>Context + AI Review</span>
        </button>
        {onHermesRefresh && (
          <button className="ghost-button" onClick={onHermesRefresh} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <Sparkles size={16} />}
            <span>Context + Hermes Review</span>
          </button>
        )}
      </div>
    </section>
  );
}

function HermesStatusCard({ hermes }: { hermes: HermesStatus | null }) {
  if (!hermes) return null;
  const latest = hermes.latest_review ?? {};
  return (
    <section className="subpanel">
      <div className="panel-heading compact-heading">
        <Sparkles size={18} />
        <h2>Hermes Local Analyst</h2>
      </div>
      <div className="stat-grid">
        <Stat label="Enabled" value={hermes.enabled ? "yes" : "no"} compact />
        <Stat label="Status" value={hermes.status ?? "-"} compact />
        <Stat label="Provider" value={hermes.provider ?? "-"} compact />
        <Stat label="Model" value={hermes.model ?? "-"} compact />
        <Stat label="Toolsets" value={hermes.toolsets ?? "-"} compact />
        <Stat label="Timeout" value={hermes.timeout_seconds ? `${hermes.timeout_seconds}s` : "-"} compact />
        <Stat label="Last review" value={fmtDate(latest.finished_at as string | undefined)} compact />
        <Stat label="Last success" value={fmtDate(latest.last_successful_review_time as string | undefined)} compact />
        <Stat label="Last warnings" value={asText(latest.warning_count, "-")} compact />
      </div>
      <p className="note">
        Hermes is local-only and advisory. It can add sourced review notes to pre-game context, but it does not update
        player availability, projections, recommendations, or trusted board odds.
      </p>
      {hermes.detail && <p className="note">{hermes.detail}</p>}
    </section>
  );
}

function InfoTip({ text, children }: { text: string; children: React.ReactNode }) {
  if (!text) return <>{children}</>;
  return (
    <span className="info-tip" tabIndex={0} aria-label={text} data-tip={text}>
      {children}
    </span>
  );
}

function HermesEdgeButton({
  propSnapshotId,
  groupId,
  watchlistItemId,
  analysis,
  compact = false,
  onComplete
}: {
  propSnapshotId: number;
  groupId?: string | null;
  watchlistItemId?: number | null;
  analysis?: HermesEdgeAnalysis | null;
  compact?: boolean;
  onComplete?: (analysis: HermesEdgeAnalysis | null, cached?: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [localAnalysis, setLocalAnalysis] = useState<HermesEdgeAnalysis | null>(analysis ?? null);
  const current = localAnalysis ?? analysis ?? null;

  useEffect(() => {
    setLocalAnalysis(analysis ?? null);
  }, [analysis?.id, analysis?.status, analysis?.verdict]);

  async function run(event: MouseEvent<HTMLButtonElement>) {
    event.preventDefault();
    event.stopPropagation();
    setBusy(true);
    try {
      const result = await api.hermesEdgeAnalysis({
        prop_snapshot_id: propSnapshotId,
        group_id: groupId ?? null,
        watchlist_item_id: watchlistItemId ?? null,
        dry_run: false,
        force_refresh: false
      });
      setLocalAnalysis(result.analysis);
      onComplete?.(result.analysis, result.cached);
    } catch (err) {
      const failed: HermesEdgeAnalysis = {
        status: "failed",
        verdict: "no_new_info",
        warnings: [err instanceof Error ? err.message : "Hermes edge analysis failed"]
      };
      setLocalAnalysis(failed);
      onComplete?.(failed, false);
    } finally {
      setBusy(false);
    }
  }

  return (
    <InfoTip text={hermesEdgeSummary(current)}>
      <button className={`tiny-button hermes-edge-button context-${hermesEdgeTone(current)} ${compact ? "hermes-edge-button-compact" : ""}`} onClick={run} disabled={busy}>
        {busy ? <Loader2 className="animate-spin" size={13} /> : <Zap size={13} />}
        <span>{busy ? "Hermes" : hermesEdgeLabel(current)}</span>
      </button>
    </InfoTip>
  );
}

function GroupedSpotlight({
  markets,
  empty,
  passMode = false,
  reviewMode = false,
  selectable = false,
  selectedIds,
  onToggleSelected,
  onHermesComplete
}: {
  markets: GroupedMarket[];
  empty: string;
  passMode?: boolean;
  reviewMode?: boolean;
  selectable?: boolean;
  selectedIds?: Set<string>;
  onToggleSelected?: (groupId: string) => void;
  onHermesComplete?: () => void;
}) {
  if (!markets.length) return <div className="empty-state">{empty}</div>;
  return (
    <div className="spotlight-list">
      {markets.map((market) => {
        const offer = market.best_offer;
        const drivers = reviewMode
          ? market.readiness?.reasons ?? []
          : passMode
          ? [...market.projection_summary.risks, ...market.projection_summary.missing_data]
          : market.projection_summary.drivers;
        return (
          <div key={market.group_id} className="spotlight-card">
            {selectable && (
              <label className="select-row">
                <input
                  type="checkbox"
                  checked={selectedIds?.has(market.group_id) ?? false}
                  onChange={() => onToggleSelected?.(market.group_id)}
                />
                <span>Select for watchlist</span>
              </label>
            )}
            <Link to={`/props/${offer.prop_snapshot_id}`} className="spotlight-link">
            <div className="spotlight-main">
              <div className="spotlight-tags">
                <InfoTip text={recommendationHelp(offer.recommendation)}>
                  <span className={labelClass[offer.recommendation] ?? "label"}>{offer.recommendation}</span>
                </InfoTip>
                {market.conviction && (
                  <InfoTip text={convictionHelp(market.conviction.label, market.conviction.score)}>
                    <span className={convictionClass[market.conviction.label] ?? "label"}>{market.conviction.label.replace(/_/g, " ")} {market.conviction.score}</span>
                  </InfoTip>
                )}
                {offer.calibration?.changed && (
                  <InfoTip text={calibrationHelp(offer.calibration)}>
                    <span className="context-chip context-warning">calibrated</span>
                  </InfoTip>
                )}
                {market.availability && (
                  <InfoTip text={availabilityHelp(market.availability.source, market.availability.freshness_status)}>
                    <span className={`context-chip context-${market.availability.freshness_status === "policy_default" ? "warning" : statusTone(market.availability.player_status)}`}>
                      {availabilitySourceLabel(market.availability.source, market.availability.freshness_status)}
                    </span>
                  </InfoTip>
                )}
                {market.context_review && (
                  <InfoTip text={contextReviewHelp(market.context_review)}>
                    <span className={`context-chip context-${contextReviewTone(market.context_review)}`}>
                      {contextReviewLabel(market.context_review)}
                    </span>
                  </InfoTip>
                )}
                {market.role_matchup_context && (
                  <InfoTip text={matchupHelp(market.role_matchup_context)}>
                    <span className={`context-chip context-${matchupTone(market.role_matchup_context.rating)}`}>
                      {matchupLabel(market.role_matchup_context)}
                    </span>
                  </InfoTip>
                )}
                {reviewMode && (
                  <InfoTip text={readinessHelp(market.readiness?.status)}>
                    <span className="risk-badge">{market.readiness?.status ?? "review"}</span>
                  </InfoTip>
                )}
                <HermesEdgeButton
                  propSnapshotId={offer.prop_snapshot_id}
                  groupId={market.group_id}
                  analysis={offer.hermes_edge_analysis ?? market.hermes_edge_analysis}
                  compact
                  onComplete={onHermesComplete}
                />
              </div>
              <strong>{market.player_name}</strong>
              <InfoTip text={marketHelp(market.market_label, market.prop_type)}>
                <span className="spotlight-market">{market.market_label}</span>
              </InfoTip>
            </div>
            <div className="spotlight-meta">
              <span>{market.game.display_name}</span>
              <span>
                {offer.bookmaker} {offer.line_value}
              </span>
            </div>
            <div className="spotlight-grid">
              <Stat label="Side" value={sideText(offer.recommended_side)} compact help={statHelp("Side")} />
              <Stat label="Proj" value={fmtNum(offer.projection_mean)} compact help={statHelp("Proj")} />
              <Stat label="Prob" value={fmtPct(offer.probability)} compact help={statHelp("Prob")} />
              <Stat label="Conf" value={String(offer.confidence ?? "-")} compact help={statHelp("Conf")} />
            </div>
            <p>{drivers[0] ?? market.projection_summary.quick_reason ?? "Projection tracked for calibration."}</p>
            </Link>
          </div>
        );
      })}
    </div>
  );
}

function GroupedMarketBoard({
  markets,
  showAllOffers,
  watchedKeys,
  onWatch,
  onHermesComplete
}: {
  markets: GroupedMarket[];
  showAllOffers: boolean;
  watchedKeys: Set<string>;
  onWatch: (market: GroupedMarket, offer: GroupedOffer) => Promise<void>;
  onHermesComplete?: () => void;
}) {
  if (!markets.length) return <div className="empty-state large">No grouped markets match the current filters.</div>;
  return (
    <div className="grouped-board">
      {markets.map((market) => (
        <GroupedMarketCard key={market.group_id} market={market} showAllOffers={showAllOffers} watchedKeys={watchedKeys} onWatch={onWatch} onHermesComplete={onHermesComplete} />
      ))}
    </div>
  );
}

function GroupedMarketCard({
  market,
  showAllOffers,
  watchedKeys,
  onWatch,
  onHermesComplete
}: {
  market: GroupedMarket;
  showAllOffers: boolean;
  watchedKeys: Set<string>;
  onWatch: (market: GroupedMarket, offer: GroupedOffer) => Promise<void>;
  onHermesComplete?: () => void;
}) {
  const offer = market.best_offer;
  const visibleOffers = showAllOffers ? market.offers : [offer];
  const bestWatched = watchedKeys.has(watchKey(market.group_id, offer.recommended_side, offer.bookmaker));
  return (
    <article className="grouped-card">
      <div className="grouped-card-top">
        <div className="min-w-0">
          <div className="grouped-kicker">{market.game.display_name}</div>
          <h3>{market.player_name}</h3>
          <p>{market.team ? `${market.team} · ` : ""}{market.game.away_team} @ {market.game.home_team}</p>
          <button className="tiny-button watch-button" onClick={() => onWatch(market, offer)}>
            <Bookmark size={13} />
            <span>{bestWatched ? "Watched" : "Watch best"}</span>
          </button>
          <HermesEdgeButton
            propSnapshotId={offer.prop_snapshot_id}
            groupId={market.group_id}
            analysis={market.hermes_edge_analysis ?? offer.hermes_edge_analysis}
            compact
            onComplete={onHermesComplete}
          />
        </div>
        <div className="grouped-labels">
          {market.odds_source?.provisional && (
            <InfoTip text="This line comes from the manually activated Bovada fallback. It is experimental and excluded from trusted grading and model learning.">
              <span className="context-chip context-warning">Bovada provisional</span>
            </InfoTip>
          )}
          <InfoTip text={recommendationHelp(offer.recommendation)}>
            <span className={labelClass[offer.recommendation] ?? "label"}>{offer.recommendation}</span>
          </InfoTip>
          {market.readiness && (
            <InfoTip text={readinessHelp(market.readiness.status)}>
              <span className={`context-chip context-${market.readiness.status === "ready" ? "info" : market.readiness.status === "unavailable" ? "danger" : "warning"}`}>
                {market.readiness.status.replace("_", " ")}
              </span>
            </InfoTip>
          )}
          {market.match.is_low_confidence && (
            <span className="risk-badge">
              <AlertTriangle size={13} />
              Low-conf match
            </span>
          )}
          {market.team_assignment?.assignment_method && (
            <InfoTip text="How the current-board team was assigned for this player.">
              <span className="context-chip context-info">
                team {market.team_assignment.assignment_method.replace("matched_logged_team:", "")}
              </span>
            </InfoTip>
          )}
          {market.availability && (
            <InfoTip text={availabilityHelp(market.availability.source, market.availability.freshness_status)}>
              <span className={`context-chip context-${statusTone(market.availability.player_status)}`}>
                {market.availability.player_status}
                {market.availability.freshness_status !== "fresh" ? ` · ${availabilitySourceLabel(market.availability.source, market.availability.freshness_status)}` : ""}
              </span>
            </InfoTip>
          )}
          {market.context_review && (
            <InfoTip text={contextReviewHelp(market.context_review)}>
              <span className={`context-chip context-${contextReviewTone(market.context_review)}`}>
                {contextReviewLabel(market.context_review)}
              </span>
            </InfoTip>
          )}
          {market.role_matchup_context && (
            <InfoTip text={matchupHelp(market.role_matchup_context)}>
              <span className={`context-chip context-${matchupTone(market.role_matchup_context.rating)}`}>
                {matchupLabel(market.role_matchup_context)}
              </span>
            </InfoTip>
          )}
          {market.conviction && (
            <InfoTip text={convictionHelp(market.conviction.label, market.conviction.score)}>
              <span className={convictionClass[market.conviction.label] ?? "label"}>
                {market.conviction.label.replace(/_/g, " ")} {market.conviction.score}
              </span>
            </InfoTip>
          )}
          {market.cluster?.is_secondary && (
            <InfoTip text={market.cluster.reason ?? "This is correlated with another stronger player/stat-family edge."}>
              <span className="context-chip context-warning">cluster secondary</span>
            </InfoTip>
          )}
          {offer.calibration?.changed && (
            <InfoTip text={calibrationHelp(offer.calibration)}>
              <span className="context-chip context-warning">
                {`calibrated ${offer.calibration.original_label}->${offer.calibration.calibrated_label}`}
              </span>
            </InfoTip>
          )}
          {projectionV2Chips(market.projection_summary).map((chip) => (
            <InfoTip key={chip.text} text={chip.help}>
              <span className={`context-chip context-${chip.tone}`}>{chip.text}</span>
            </InfoTip>
          ))}
        </div>
      </div>
      <div className="market-focus">
        <div className="market-focus-primary">
          <span>Market focus</span>
          <InfoTip text={marketHelp(market.market_label, market.prop_type)}>
            <strong>{market.market_label}</strong>
          </InfoTip>
        </div>
        <div>
          <span>Best line</span>
          <strong>{offer.line_value ?? "-"}</strong>
        </div>
        <div>
          <span>Model side</span>
          <strong>{sideText(offer.recommended_side)}</strong>
        </div>
        <div>
          <span>Model</span>
          <strong>{market.projection_summary.model_version ?? "No model"}</strong>
        </div>
      </div>
      <div className="grouped-stats">
        <Stat label="Side" value={sideText(offer.recommended_side)} compact help={statHelp("Side")} />
        <Stat label="Best line" value={String(offer.line_value ?? "-")} compact help={statHelp("Best line")} />
        <Stat label="Proj" value={fmtNum(offer.projection_mean)} compact help={statHelp("Proj")} />
        <Stat label="Prob" value={fmtPct(offer.probability)} compact help={statHelp("Prob")} />
        <Stat label="Conf" value={String(offer.confidence ?? "-")} compact help={statHelp("Conf")} />
        <Stat label="Market" value={fmtPct(market.market_vs_model?.market_probability)} compact help={statHelp("Market")} />
        <Stat label="Edge" value={fmtEdgePoints(market.market_vs_model?.edge_percentage_points)} compact help={statHelp("Edge")} />
        <Stat label="Signals" value={`${market.corroboration_summary?.supporting ?? 0}/${market.corroboration_summary?.conflicting ?? 0}/${market.corroboration_summary?.missing ?? 0}`} compact help={statHelp("Signals")} />
      </div>
      {market.conviction && (
        <div className="conviction-strip">
          <strong>{market.conviction.summary}</strong>
          {market.conviction.top_signals.map((signal) => <span key={signal}>{signal}</span>)}
          {market.conviction.top_gaps.slice(0, 1).map((gap) => <span className="reason-risk" key={gap}>{gap}</span>)}
        </div>
      )}
      {offer.calibration?.changed && (
        <div className="readiness-callout calibration-callout">
          <strong>Calibration applied</strong>
          <span>
            {`${offer.calibration.original_label} C${offer.calibration.original_confidence ?? "-"} -> ${offer.calibration.calibrated_label} C${offer.calibration.calibrated_confidence ?? "-"}`}
          </span>
          <FactList title="Calibration reasons" items={offer.calibration.reasons?.length ? offer.calibration.reasons : offer.calibration.caps?.map((cap) => cap.reason || `Cap ${cap.cap}`).filter(Boolean) ?? []} />
        </div>
      )}
      <div className="reason-row">
        {(market.context_chips ?? []).map((chip) => (
          <span key={chip.text} className={`context-chip context-${chip.tone}`}>
            {chip.text}
          </span>
        ))}
        {(market.projection_summary.drivers.length ? market.projection_summary.drivers : [market.projection_summary.quick_reason])
          .filter(Boolean)
          .slice(0, 2)
          .map((reason) => (
            <span key={String(reason)}>{reason}</span>
          ))}
        {[...market.projection_summary.risks, ...market.projection_summary.missing_data].slice(0, 2).map((risk) => (
          <span key={risk} className="reason-risk">
            {risk}
          </span>
        ))}
        {market.readiness?.reasons.slice(0, 2).map((reason) => (
          <span key={reason} className="reason-risk">
            {reason}
          </span>
        ))}
        {(market.context_review?.messages ?? []).slice(0, 2).map((message) => (
          <span key={message} className="reason-risk">
            {message}
          </span>
        ))}
        {market.role_matchup_context?.fact && (
          <InfoTip text={matchupHelp(market.role_matchup_context)}>
            <span>{market.role_matchup_context.fact}</span>
          </InfoTip>
        )}
        {market.game_context?.spread !== null && market.game_context?.spread !== undefined && <span>Spread {fmtNum(market.game_context.spread)}</span>}
        {market.game_context?.total !== null && market.game_context?.total !== undefined && <span>Total {fmtNum(market.game_context.total)}</span>}
      </div>
      <div className="offer-grid">
        {visibleOffers.map((slot) => (
          <OfferSlot
            key={slot.prop_snapshot_id}
            offer={slot}
            best={slot.prop_snapshot_id === offer.prop_snapshot_id}
            watched={watchedKeys.has(watchKey(market.group_id, slot.recommended_side, slot.bookmaker))}
            onWatch={() => onWatch(market, slot)}
            groupId={market.group_id}
            onHermesComplete={onHermesComplete}
          />
        ))}
      </div>
    </article>
  );
}

function OfferSlot({
  offer,
  best,
  watched,
  onWatch,
  groupId,
  onHermesComplete
}: {
  offer: GroupedOffer;
  best: boolean;
  watched: boolean;
  onWatch: () => void;
  groupId?: string | null;
  onHermesComplete?: () => void;
}) {
  return (
    <div className={`offer-slot ${best ? "offer-slot-best" : ""}`}>
      <Link to={`/props/${offer.prop_snapshot_id}`} className="offer-slot-link">
        <div>
          <strong>{offer.bookmaker}</strong>
          {best && (
            <InfoTip text="Best offer selected by recommendation strength, confidence, probability, side-specific line value, and freshness.">
              <span>Best</span>
            </InfoTip>
          )}
        </div>
        <div className="offer-line">
          <span>Line {offer.line_value}</span>
          <span>{sideText(offer.recommended_side)}</span>
        </div>
        <div className="offer-prices">
          <span>O {fmtMoney(offer.over_price)}</span>
          <span>U {fmtMoney(offer.under_price)}</span>
        </div>
        <div className="offer-foot">
          <InfoTip text={recommendationHelp(offer.recommendation)}>
            <span>{offer.recommendation}</span>
          </InfoTip>
          <InfoTip text="Probability for the recommended side and confidence score for this exact offer.">
            <span>{fmtPct(offer.probability)} · C{offer.confidence ?? "-"}</span>
          </InfoTip>
        </div>
        {offer.conviction && (
          <div className="offer-foot">
            <InfoTip text={convictionHelp(offer.conviction.label, offer.conviction.score)}>
              <span>{offer.conviction.label.replace(/_/g, " ")}</span>
            </InfoTip>
            <InfoTip text={statHelp("Edge")}>
              <span>{fmtEdgePoints(offer.market_vs_model?.edge_percentage_points)}</span>
            </InfoTip>
          </div>
        )}
        {offer.calibration?.changed && (
          <div className="offer-foot">
            <InfoTip text={calibrationHelp(offer.calibration)}>
              <span>calibrated C{offer.calibration.calibrated_confidence ?? "-"}</span>
            </InfoTip>
          </div>
        )}
        {offer.context_review && contextReviewStatus(offer.context_review) !== "clean" && (
          <div className="offer-foot">
            <InfoTip text={contextReviewHelp(offer.context_review)}>
              <span>{contextReviewLabel(offer.context_review)}</span>
            </InfoTip>
          </div>
        )}
      </Link>
      <button className="tiny-button watch-button" onClick={onWatch}>
        <Bookmark size={13} />
        <span>{watched ? "Watched" : "Watch"}</span>
      </button>
      <HermesEdgeButton
        propSnapshotId={offer.prop_snapshot_id}
        groupId={groupId}
        analysis={offer.hermes_edge_analysis}
        compact
        onComplete={onHermesComplete}
      />
    </div>
  );
}

function Metric({ title, value, detail, icon: Icon }: { title: string; value: string; detail: string; icon: typeof Activity }) {
  return (
    <div className="metric">
      <div className="metric-icon">
        <Icon size={18} />
      </div>
      <div className="min-w-0">
        <div className="metric-title">{title}</div>
        <div className="metric-value">{value}</div>
        <div className="metric-detail">{detail}</div>
      </div>
    </div>
  );
}

function Panel({ title, icon: Icon, children }: { title: string; icon: typeof Activity; children: React.ReactNode }) {
  return (
    <section className="panel">
      <div className="panel-heading">
        <Icon size={18} />
        <h2>{title}</h2>
      </div>
      {children}
    </section>
  );
}

function PropStack({ props, empty, compact = false }: { props: PropRow[]; empty: string; compact?: boolean }) {
  if (!props.length) return <div className="empty-state">{empty}</div>;
  return (
    <div className="prop-stack">
      {props.map((prop) => (
        <Link key={prop.id} to={`/props/${prop.id}`} className={`prop-tile ${compact ? "prop-tile-compact" : ""}`}>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className={labelClass[prop.label] ?? "label"}>{prop.label}</span>
              <span className="truncate text-sm font-bold">{prop.player_name}</span>
            </div>
            <div className="mt-1 truncate text-xs text-white/55">
              <InfoTip text={marketHelp(prop.market_label, prop.prop_type)}>
                <span>{prop.market_label}</span>
              </InfoTip>{" "}
              {prop.line_value} | {prop.bookmaker}
            </div>
          </div>
          <div className="text-right">
            <div className="text-sm font-black text-command-mint">{fmtNum(prop.projected_mean)}</div>
            <div className="text-xs text-white/50">Conf {prop.confidence ?? "-"}</div>
          </div>
        </Link>
      ))}
    </div>
  );
}

function PropTable({ props }: { props: PropRow[] }) {
  if (!props.length) return <div className="empty-state large">No prop rows match the current filter.</div>;
  return (
    <>
      <div className="mobile-prop-list">
        {props.map((prop) => (
          <Link to={`/props/${prop.id}`} key={prop.id} className="mobile-prop-card">
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <div className="truncate text-sm font-black">{prop.player_name}</div>
                <div className="mt-1 text-xs text-white/50">
                  <InfoTip text={marketHelp(prop.market_label, prop.prop_type)}>
                    <span>{prop.market_label}</span>
                  </InfoTip>{" "}
                  {prop.line_value} | {prop.bookmaker}
                </div>
              </div>
              <span className={labelClass[prop.label] ?? "label"}>{prop.label}</span>
            </div>
            <div className="mobile-prop-stats">
              <Stat label="Proj" value={fmtNum(prop.projected_mean)} />
              <Stat label="Prob" value={prop.side === "LESS" ? fmtPct(prop.prob_under) : fmtPct(prop.prob_over)} />
              <Stat label="Conf" value={String(prop.confidence ?? "-")} />
            </div>
            <p>{prop.quick_reason}</p>
          </Link>
        ))}
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Player</th>
              <th>Game</th>
              <th>Prop</th>
              <th>Book</th>
              <th>Line</th>
              <th>Proj</th>
              <th>Prob</th>
              <th>Conf</th>
              <th>Rec</th>
            </tr>
          </thead>
          <tbody>
            {props.map((prop) => (
              <tr key={prop.id} onClick={() => (window.location.href = `/props/${prop.id}`)}>
                <td>
                  <Link to={`/players/${prop.player_id}`} className="player-link" onClick={(event) => event.stopPropagation()}>
                    {prop.player_name}
                  </Link>
                  <div className="cell-sub">{prop.quick_reason}</div>
                </td>
                <td>
                  <Link to={`/games/${prop.game_id}`} onClick={(event) => event.stopPropagation()}>
                    {prop.away_team} @ {prop.home_team}
                  </Link>
                  <div className="cell-sub">{fmtTime(prop.commence_time)}</div>
                </td>
                <td>
                  <InfoTip text={marketHelp(prop.market_label, prop.prop_type)}>
                    <span>{prop.market_label}</span>
                  </InfoTip>
                </td>
                <td>{prop.bookmaker}</td>
                <td>{prop.line_value}</td>
                <td>{fmtNum(prop.projected_mean)}</td>
                <td>{prop.side === "LESS" ? fmtPct(prop.prob_under) : fmtPct(prop.prob_over)}</td>
                <td>{prop.confidence ?? "-"}</td>
                <td>
                  <span className={labelClass[prop.label] ?? "label"}>{prop.label}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function PropPage() {
  const { propId } = useParams();
  const [detail, setDetail] = useState<PropDetail | null>(null);
  const [evidence, setEvidence] = useState<EvidencePacket | null>(null);
  const [loading, setLoading] = useState(true);
  const [analyzing, setAnalyzing] = useState(false);
  const [watching, setWatching] = useState(false);
  const [watchNote, setWatchNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [watchMessage, setWatchMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!propId) return;
    const [nextDetail, nextEvidence] = await Promise.all([api.prop(propId), api.evidence(propId)]);
    setDetail(nextDetail);
    setEvidence(nextEvidence);
  }, [propId]);

  useEffect(() => {
    setLoading(true);
    load()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [load]);

  async function analyze() {
    if (!propId) return;
    setAnalyzing(true);
    setError(null);
    try {
      await api.analyzeProp(propId);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "AI analysis failed");
    } finally {
      setAnalyzing(false);
    }
  }

  async function watchThisProp() {
    if (!detail) return;
    setWatching(true);
    setWatchMessage(null);
    try {
      const result = await api.createWatchlist({
        prop_snapshot_id: detail.id,
        watched_side: detail.side,
        watched_bookmaker: detail.bookmaker,
        notes: watchNote || null
      });
      setWatchMessage(result.duplicate ? "Already watched." : "Added to watchlist.");
    } catch (err) {
      setWatchMessage(err instanceof Error ? err.message : "Watch failed");
    } finally {
      setWatching(false);
    }
  }

  if (loading) return <LoadingBlock label="Loading prop card" />;
  if (!detail) return <Alert tone="danger" text={error ?? "Prop not found."} />;
  const probabilityModel = evidence?.probability_model ?? {};
  const probabilityProfile = (probabilityModel.calibration as Record<string, unknown> | undefined) ?? {};
  const minutesRegime = (evidence?.minutes_projection?.regime as Record<string, unknown> | undefined) ?? {};
  const minutesScenarios = (evidence?.minutes_scenarios as Record<string, unknown> | undefined) ?? {};
  const normalScenario = (minutesScenarios.normal_rotation as Record<string, unknown> | undefined) ?? {};
  const blowoutScenario = (minutesScenarios.blowout_rotation as Record<string, unknown> | undefined) ?? {};
  const shadowV32 = evidence?.shadow_projection_v3_2;
  const shadowV32Opportunity = (shadowV32?.opportunity_projection ?? {}) as Record<string, unknown>;
  const shadowV32Means = (shadowV32Opportunity.component_means ?? {}) as Record<string, unknown>;
  const shadowV32Regimes = (shadowV32Opportunity.rate_regimes ?? {}) as Record<string, Record<string, unknown>>;
  const shadowV32Probability = (shadowV32?.probability_model ?? {}) as Record<string, unknown>;
  const shadowV33 = evidence?.shadow_projection_v3_3;
  const shadowV33Probability = (shadowV33?.probability_model ?? {}) as Record<string, unknown>;
  const shadowV33Environment = (shadowV33?.game_environment ?? {}) as Record<string, unknown>;
  const shadowV33Factors = (shadowV33Environment.factors ?? {}) as Record<string, Record<string, unknown>>;
  const shadowV34 = evidence?.shadow_projection_v3_4;
  const shadowV34Probability = (shadowV34?.probability_model ?? {}) as Record<string, unknown>;
  const shadowV34Environment = (shadowV34?.game_environment ?? {}) as Record<string, unknown>;
  const shadowV34Factors = (shadowV34Environment.factors ?? {}) as Record<string, Record<string, unknown>>;
  const shadowV34Coherence = (shadowV34?.team_scoring_coherence ?? {}) as Record<string, unknown>;
  const shadowV35 = evidence?.shadow_projection_v3_5;
  const shadowV35Probability = (shadowV35?.probability_model ?? {}) as Record<string, unknown>;
  const shadowV35Opportunity = (shadowV35?.rebound_opportunity ?? {}) as Record<string, unknown>;
  const shadowV35Posterior = (shadowV35Opportunity.capture_posterior ?? {}) as Record<string, unknown>;
  const shadowV4 = evidence?.shadow_projection_v4;
  const shadowV5 = evidence?.shadow_projection_v5;
  const shadowV5Minutes = (shadowV5?.minutes_projection ?? {}) as Record<string, unknown>;
  const shadowV5Opportunity = (shadowV5?.opportunity_components ?? {}) as Record<string, unknown>;

  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      {watchMessage && <Alert tone="warning" text={watchMessage} />}
      {evidence?.market.provisional && (
        <Alert tone="warning" text="This prop uses the experimental Bovada fallback. Its projection is provisional and excluded from trusted grading and model learning." />
      )}
      <section className="detail-hero">
        <div>
          <div className="eyebrow">{detail.bookmaker}</div>
          <h1>{detail.player_name}</h1>
          <p>
            <InfoTip text={marketHelp(detail.market_label, detail.prop_type)}>
              <span>{detail.market_label}</span>
            </InfoTip>{" "}
            {detail.line_value} | {detail.away_team} @ {detail.home_team}
          </p>
        </div>
        <div className="verdict-box">
          <span className={labelClass[detail.label] ?? "label"}>{detail.label}</span>
          <strong>{detail.side}</strong>
          <span>Confidence {detail.confidence}</span>
          <input className="watch-note-input" value={watchNote} onChange={(event) => setWatchNote(event.target.value)} placeholder="Watch note" />
          <button className="primary-button" onClick={watchThisProp} disabled={watching}>
            {watching ? <Loader2 className="animate-spin" size={16} /> : <Bookmark size={16} />}
            <span>{watching ? "Watching" : "Watch this prop"}</span>
          </button>
          <HermesEdgeButton
            propSnapshotId={detail.id}
            analysis={evidence?.hermes_edge_analysis}
            onComplete={() => void load()}
          />
        </div>
      </section>

      <section className="detail-grid">
        <Panel title="Projection" icon={Gauge}>
          <div className="stat-grid">
            <Stat label="Mean" value={fmtNum(detail.projected_mean)} />
            <Stat label="Fair line" value={fmtNum(detail.fair_line)} />
            <Stat label="Over" value={fmtPct(detail.prob_over)} />
            <Stat label="Under" value={fmtPct(detail.prob_under)} />
            <Stat label="Model" value={detail.model_version ?? "-"} compact />
            <Stat label="Minutes" value={fmtNum(detail.projected_minutes)} />
          </div>
          <p className="note">{detail.quick_reason}</p>
        </Panel>
        <Panel title="Probability Reliability" icon={BarChart3}>
          <div className="stat-grid">
            <Stat label="Raw over" value={fmtPct(maybeNumber(probabilityModel.analytical_more))} compact />
            <Stat label="Raw under" value={fmtPct(maybeNumber(probabilityModel.analytical_less))} compact />
            <Stat label="Empirical over" value={fmtPct(maybeNumber(probabilityModel.empirical_hybrid_more))} compact />
            <Stat label="Empirical under" value={fmtPct(maybeNumber(probabilityModel.empirical_hybrid_less))} compact />
            <Stat label="Final over" value={fmtPct(maybeNumber(probabilityModel.calibrated_more))} compact />
            <Stat label="Final under" value={fmtPct(maybeNumber(probabilityModel.calibrated_less))} compact />
            <Stat label="Profile" value={String(probabilityProfile.scope_key ?? "shadow / none")} compact />
            <Stat label="Profile sample" value={String(probabilityProfile.sample_count ?? 0)} compact />
          </div>
          {Boolean(probabilityProfile.warning) && <p className="note">{String(probabilityProfile.warning)}</p>}
        </Panel>
        <Panel title="v3.2 Opportunity Shadow" icon={Activity}>
          {shadowV32 ? (
            <>
              <Alert tone="info" text="Shadow — not used for picks. This model simulates opportunity components and preserves push probability." />
              <div className="stat-grid mt-3">
                <Stat label="Mean" value={fmtNum(shadowV32.projected_mean)} compact />
                <Stat label="Median" value={fmtNum(shadowV32.projected_median)} compact />
                <Stat label="More" value={fmtPct(shadowV32.probability_more)} compact />
                <Stat label="Less" value={fmtPct(shadowV32.probability_less)} compact />
                <Stat label="Push" value={fmtPct(shadowV32.probability_push)} compact />
                <Stat label="v3 empirical more" value={fmtPct(maybeNumber(shadowV32Probability.current_empirical_hybrid_more))} compact />
                <Stat label="v3 empirical less" value={fmtPct(maybeNumber(shadowV32Probability.current_empirical_hybrid_less))} compact />
                <Stat label="Points" value={fmtNum(maybeNumber(shadowV32Means.points))} compact />
                <Stat label="Rebounds" value={fmtNum(maybeNumber(shadowV32Means.rebounds))} compact />
                <Stat label="Assists" value={fmtNum(maybeNumber(shadowV32Means.assists))} compact />
              </div>
              <FactList
                title="Opportunity regime"
                items={Object.entries(shadowV32Regimes).map(([key, regime]) => `${key}: ${regime.confirmed ? `${fmtNum((asNumber(regime.adjustment_factor, 1) - 1) * 100, 1)}% confirmed` : regime.detected ? "unconfirmed change" : "stable"}`)}
              />
            </>
          ) : <div className="empty-state">No v3.2 shadow exists for this prop. Production remains player_history_v3.</div>}
        </Panel>
        <Panel title="v3.3 Game Environment Shadow" icon={Activity}>
          {shadowV33 ? (
            <>
              <Alert tone="info" text="Shadow — not used for picks. Shared game-state draws and probability shrinkage are evaluation-only." />
              <div className="stat-grid mt-3">
                <Stat label="Mean" value={fmtNum(shadowV33.projected_mean)} compact />
                <Stat label="Median" value={fmtNum(shadowV33.projected_median)} compact />
                <Stat label="More" value={fmtPct(shadowV33.probability_more)} compact />
                <Stat label="Less" value={fmtPct(shadowV33.probability_less)} compact />
                <Stat label="Push" value={fmtPct(shadowV33.probability_push)} compact />
                <Stat label="Environment" value={asText(shadowV33Environment.status, "unknown")} compact />
                <Stat label="Pace factor" value={fmtNum(maybeNumber(shadowV33Factors.pace_multiplier?.mean), 3)} compact />
                <Stat label="Simulation weight" value={fmtPct(maybeNumber(shadowV33Probability.simulation_weight))} compact />
                <Stat label="Analytical more" value={fmtPct(maybeNumber(shadowV33Probability.analytical_more))} compact />
                <Stat label="Simulated more" value={fmtPct(maybeNumber(shadowV33Probability.simulated_more))} compact />
                <Stat label="Blended more" value={fmtPct(maybeNumber(shadowV33Probability.blended_more))} compact />
              </div>
              <FactList title="Environment notes" items={(shadowV33Environment.warnings as string[] | undefined) ?? []} />
            </>
          ) : <div className="empty-state">No v3.3 shadow exists for this prop. Production remains player_history_v3.</div>}
        </Panel>
        <Panel title="v3.4 Game Shock Reliability Shadow" icon={Activity}>
          {shadowV34 ? (
            <>
              <Alert tone="info" text="Shadow — not used for picks. This version adds empirical common game shocks and bounded team scoring coherence." />
              <div className="stat-grid mt-3">
                <Stat label="Mean" value={fmtNum(shadowV34.projected_mean)} compact />
                <Stat label="Median" value={fmtNum(shadowV34.projected_median)} compact />
                <Stat label="More" value={fmtPct(shadowV34.probability_more)} compact />
                <Stat label="Less" value={fmtPct(shadowV34.probability_less)} compact />
                <Stat label="Push" value={fmtPct(shadowV34.probability_push)} compact />
                <Stat label="Environment" value={asText(shadowV34Environment.status, "unknown")} compact />
                <Stat label="Shock p10" value={fmtNum(maybeNumber(shadowV34Factors.game_shock_multiplier?.p10), 3)} compact />
                <Stat label="Shock p90" value={fmtNum(maybeNumber(shadowV34Factors.game_shock_multiplier?.p90), 3)} compact />
                <Stat label="Residual games" value={String(asNumber(shadowV34Environment.market_residual_sample_size))} compact />
                <Stat label="Team coherence" value={asText(shadowV34Coherence.status, "inactive")} compact />
                <Stat label="Coherence factor" value={fmtNum(maybeNumber(shadowV34Coherence.multiplier), 3)} compact />
                <Stat label="Blended more" value={fmtPct(maybeNumber(shadowV34Probability.blended_more))} compact />
              </div>
              <FactList title="Environment notes" items={(shadowV34Environment.warnings as string[] | undefined) ?? []} />
            </>
          ) : <div className="empty-state">No v3.4 shadow exists for this prop. Production remains player_history_v3.</div>}
        </Panel>
        {detail.prop_type === "player_rebounds" && (
          <Panel title="v3.5 Rebound Opportunity Shadow" icon={Activity}>
            {shadowV35 ? (
              <>
                <Alert tone="info" text="Shadow only. This model separates offensive and defensive rebound chances and is not used for live picks." />
                <div className="stat-grid mt-3">
                  <Stat label="Mean" value={fmtNum(shadowV35.projected_mean)} compact />
                  <Stat label="Median" value={fmtNum(shadowV35.projected_median)} compact />
                  <Stat label="More" value={fmtPct(shadowV35.probability_more)} compact />
                  <Stat label="Less" value={fmtPct(shadowV35.probability_less)} compact />
                  <Stat label="Push" value={fmtPct(shadowV35.probability_push)} compact />
                  <Stat label="Own misses" value={fmtNum(maybeNumber(shadowV35Opportunity.expected_own_misses), 1)} compact />
                  <Stat label="Opponent misses" value={fmtNum(maybeNumber(shadowV35Opportunity.expected_opponent_misses), 1)} compact />
                  <Stat label="Offensive REB" value={fmtNum(maybeNumber(shadowV35Opportunity.offensive_rebound_mean), 2)} compact />
                  <Stat label="Defensive REB" value={fmtNum(maybeNumber(shadowV35Opportunity.defensive_rebound_mean), 2)} compact />
                  <Stat label="History" value={String(asNumber(shadowV35Opportunity.history_sample_size))} compact />
                  <Stat label="Simulation weight" value={fmtPct(maybeNumber(shadowV35Probability.simulation_weight))} compact />
                  <Stat label="Position prior" value={`${fmtPct(maybeNumber(shadowV35Posterior.position_oreb_prior))} O / ${fmtPct(maybeNumber(shadowV35Posterior.position_dreb_prior))} D`} compact />
                </div>
                <FactList title="Opportunity notes" items={(shadowV35Opportunity.warnings as string[] | undefined) ?? []} />
              </>
            ) : <div className="empty-state">No v3.5 rebound shadow exists for this prop. Production remains player_history_v3.</div>}
          </Panel>
        )}
        <Panel title="v4 Shadow Projection" icon={Gauge}>
          {shadowV4 ? (
            <>
              <Alert tone="info" text="Research-only shadow output. It does not affect this card's recommendation, readiness, watchlist, or grading." />
              <div className="stat-grid mt-3">
                <Stat label="Mean" value={fmtNum(shadowV4.projected_mean)} compact />
                <Stat label="Median" value={fmtNum(shadowV4.projected_median)} compact />
                <Stat label="10th" value={fmtNum(shadowV4.lower_bound)} compact />
                <Stat label="90th" value={fmtNum(shadowV4.upper_bound)} compact />
                <Stat label="More" value={fmtPct(shadowV4.probability_more)} compact />
                <Stat label="Less" value={fmtPct(shadowV4.probability_less)} compact />
                <Stat label="Push" value={fmtPct(shadowV4.probability_push)} compact />
                <Stat label="Market edge" value={fmtEdgePoints(shadowV4.model_market_edge == null ? null : shadowV4.model_market_edge * 100)} compact />
              </div>
            </>
          ) : <div className="empty-state">No v4 shadow exists for this historical prop. v3 remains the production model.</div>}
        </Panel>
        <Panel title="v5 Cross-Fitted Component Shadow" icon={Gauge}>
          {shadowV5 ? (
            <>
              <Alert tone="info" text="Shadow only. v5 uses time-safe component models and out-of-fold minutes; it cannot affect production picks." />
              <div className="stat-grid mt-3">
                <Stat label="Mean" value={fmtNum(shadowV5.projected_mean)} compact />
                <Stat label="Median" value={fmtNum(shadowV5.projected_median)} compact />
                <Stat label="10th" value={fmtNum(shadowV5.lower_bound)} compact />
                <Stat label="90th" value={fmtNum(shadowV5.upper_bound)} compact />
                <Stat label="More" value={fmtPct(shadowV5.probability_more)} compact />
                <Stat label="Less" value={fmtPct(shadowV5.probability_less)} compact />
                <Stat label="Push" value={fmtPct(shadowV5.probability_push)} compact />
                <Stat label="Reliability" value={`${asText(shadowV5.reliability?.label, "-")} ${asNumber(shadowV5.reliability?.score)}`} compact />
                <Stat label="Minutes" value={fmtNum(maybeNumber(shadowV5Minutes.mean), 1)} compact />
                <Stat label="FGA" value={fmtNum(maybeNumber(shadowV5Opportunity.field_goals_attempted), 1)} compact />
                <Stat label="3PA" value={fmtNum(maybeNumber(shadowV5Opportunity.three_pointers_attempted), 1)} compact />
                <Stat label="FTA" value={fmtNum(maybeNumber(shadowV5Opportunity.free_throws_attempted), 1)} compact />
              </div>
              <FactList title="Reliability notes" items={shadowV5.reliability?.warnings ?? shadowV5.warnings ?? []} />
            </>
          ) : <div className="empty-state">No trained v5 artifact/shadow exists for this prop. Production remains player_history_v3.</div>}
        </Panel>
        <Panel title="Drivers and risks" icon={Activity}>
          <FactList title="Drivers" items={detail.drivers} />
          <FactList title="Risks" items={detail.risks} />
        </Panel>
      </section>

      {(evidence?.minutes_projection || evidence?.component_projection || evidence?.mean_adjustments?.length || evidence?.projection_diagnostics) && (
        <section className="detail-grid">
          <Panel title="Minutes Projection" icon={Gauge}>
            <div className="stat-grid">
              <Stat label="Projected" value={fmtNum(maybeNumber(evidence.minutes_projection?.projected), 1)} compact />
              <Stat label="Confidence" value={String(evidence.minutes_projection?.minutes_confidence ?? "-")} compact />
              <Stat label="Volatility" value={String(evidence.minutes_projection?.volatility_score ?? "-")} compact />
              <Stat label="Floor" value={fmtNum(maybeNumber(evidence.minutes_projection?.minutes_floor), 1)} compact />
              <Stat label="Ceiling" value={fmtNum(maybeNumber(evidence.minutes_projection?.minutes_ceiling), 1)} compact />
              <Stat label="Trend" value={fmtNum(maybeNumber(evidence.minutes_projection?.recent_trend), 1)} compact />
              <Stat label="Regime" value={minutesRegime.confirmed ? "Confirmed" : minutesRegime.detected ? "Unconfirmed" : "Stable"} compact />
              <Stat label="Regime adj" value={fmtNum(maybeNumber(minutesRegime.adjustment), 1)} compact />
              <Stat label="Expected" value={fmtNum(maybeNumber(minutesScenarios.expected_minutes), 1)} compact />
              <Stat label="Normal" value={fmtNum(maybeNumber(normalScenario.minutes), 1)} compact />
              <Stat label="Blowout" value={fmtNum(maybeNumber(blowoutScenario.minutes), 1)} compact />
              <Stat label="Blowout weight" value={fmtPct(maybeNumber(blowoutScenario.weight))} compact />
            </div>
            {Boolean(minutesRegime.reason) && <p className="note">{String(minutesRegime.reason)}</p>}
            <FactList title="Minutes warnings" items={(evidence.minutes_projection?.warnings as string[] | undefined) ?? []} />
          </Panel>
          <Panel title="Component Projection" icon={BarChart3}>
            <div className="stat-grid">
              <Stat label="Kind" value={String(evidence.component_projection?.kind ?? "-").replace(/_/g, " ")} compact />
              <Stat label="Mean" value={fmtNum(maybeNumber(evidence.component_projection?.mean), 2)} compact />
              <Stat label="Per min" value={fmtNum(maybeNumber(evidence.component_projection?.projected_per_minute), 3)} compact />
              <Stat label="Uncertainty" value={String(evidence.uncertainty?.scale ?? "-")} compact />
            </div>
            <FactList
              title="Components"
              items={Object.entries((evidence.component_projection?.components as Record<string, Record<string, unknown>> | undefined) ?? {}).map(
                ([key, value]) => `${key.replace(/_/g, " ")}: ${fmtNum(maybeNumber(value.mean), 2)}`
              )}
            />
          </Panel>
          <Panel title="Role / Mean Adjustments" icon={Activity}>
            <FactList
              title="Adjustments"
              items={(evidence.mean_adjustments ?? []).map((item) => `${String(item.type ?? "adjustment").replace(/_/g, " ")} ${Number(item.percent ?? 0) >= 0 ? "+" : ""}${Math.round(Number(item.percent ?? 0) * 100)}%: ${String(item.reason ?? "")}`)}
            />
            <FactList title="Diagnostics" items={((evidence.projection_diagnostics?.warnings as string[] | undefined) ?? []).map(String)} />
          </Panel>
        </section>
      )}

      {evidence?.calibration?.changed && (
        <section className="detail-grid">
          <Panel title="Calibration guardrails" icon={ShieldCheck}>
            <div className="stat-grid">
              <Stat label="Raw label" value={String(evidence.calibration.original_label ?? "-")} compact />
              <Stat label="Raw conf" value={String(evidence.calibration.original_confidence ?? "-")} compact />
              <Stat label="Calibrated" value={String(evidence.calibration.calibrated_label ?? "-")} compact />
              <Stat label="Cal conf" value={String(evidence.calibration.calibrated_confidence ?? "-")} compact />
              <Stat label="Threshold" value={`${fmtPct(evidence.calibration.play_threshold?.probability)} · C${evidence.calibration.play_threshold?.confidence ?? "-"}`} compact />
              <Stat label="Changed" value={evidence.calibration.downgraded ? "Downgraded" : "Capped"} compact />
            </div>
            <FactList title="Reasons" items={evidence.calibration.reasons ?? []} />
            <FactList title="Caps" items={(evidence.calibration.caps ?? []).map((cap) => `${cap.reason ?? "Confidence cap"} (${cap.cap ?? "-"})`)} />
          </Panel>
        </section>
      )}

      <section className="detail-grid">
        <Panel title="Market vs Model" icon={BarChart3}>
          <div className="stat-grid">
            <Stat label="Model" value={fmtPct(evidence?.market_vs_model?.model_probability)} />
            <Stat label="Market" value={fmtPct(evidence?.market_vs_model?.market_probability)} />
            <Stat label="Edge" value={fmtEdgePoints(evidence?.market_vs_model?.edge_percentage_points)} />
            <Stat label="Line edge" value={fmtNum(evidence?.market_vs_model?.line_edge)} />
            <Stat label="Side" value={sideText(evidence?.market_vs_model?.model_side)} compact />
            <Stat label="Market quality" value={String(evidence?.market_vs_model?.market_quality ?? "-")} compact />
          </div>
          <FactList title="Market warnings" items={evidence?.market_vs_model?.warnings ?? []} />
        </Panel>
        <Panel title="Market Benchmark" icon={Database}>
          {evidence?.market_consensus?.available ? (
            <>
              <Alert tone="info" text="Stored same-sync sportsbook consensus for evaluation only. It does not change this projection or recommendation." />
              <div className="stat-grid mt-3">
                <Stat label="Main line" value={fmtNum(evidence.market_consensus.median_line)} compact />
                <Stat label="Books" value={String(evidence.market_consensus.bookmaker_count ?? 0)} compact />
                <Stat label="Line spread" value={fmtNum(evidence.market_consensus.line_dispersion, 2)} compact />
                <Stat label="Same-line books" value={String(evidence.market_consensus.same_line_book_count ?? 0)} compact />
                <Stat label="Consensus More" value={fmtPct(evidence.market_consensus.consensus_probability_more)} compact />
                <Stat label="Consensus Less" value={fmtPct(evidence.market_consensus.consensus_probability_less)} compact />
                <Stat label="Best More" value={`${asText(evidence.market_consensus.best_more?.bookmaker, "-")} ${fmtNum(maybeNumber(evidence.market_consensus.best_more?.line))}`} compact />
                <Stat label="Best Less" value={`${asText(evidence.market_consensus.best_less?.bookmaker, "-")} ${fmtNum(maybeNumber(evidence.market_consensus.best_less?.line))}`} compact />
              </div>
              <FactList title="Benchmark notes" items={evidence.market_consensus.warnings ?? []} />
            </>
          ) : (
            <div className="empty-state">No trusted same-sync market benchmark is available for this offer.</div>
          )}
        </Panel>
        <Panel title="Conviction breakdown" icon={Sparkles}>
          {evidence?.conviction ? (
            <>
              <div className="stat-grid">
                <Stat label="Conviction" value={`${evidence.conviction.score}`} />
                <Stat label="Label" value={evidence.conviction.label.replace(/_/g, " ")} compact />
                <Stat label="Edge" value={String(evidence.conviction.components.edge)} />
                <Stat label="Data quality" value={String(evidence.conviction.components.data_quality)} />
                <Stat label="Corroboration" value={String(evidence.conviction.components.corroboration)} />
                <Stat label="Movement" value={String(evidence.conviction.components.market_movement)} />
              </div>
              <p className="note">{evidence.conviction.reason}</p>
              <FactList title="Caps" items={evidence.conviction.caps} />
            </>
          ) : (
            <div className="empty-state">Conviction evidence unavailable.</div>
          )}
        </Panel>
      </section>

      <section className="detail-grid">
        <Panel title="Corroboration signals" icon={ShieldCheck}>
          <div className="signal-list">
            {(evidence?.corroboration?.signals ?? []).map((signal) => (
              <div className="signal-row" key={signal.name}>
                <div>
                  <strong>{signal.label}</strong>
                  <span>{signal.direction.replace(/_/g, " ")} · {signal.strength} · score {signal.score}</span>
                </div>
                <p>{signal.reason}</p>
              </div>
            ))}
            {!evidence?.corroboration?.signals?.length && <div className="empty-state">No corroboration signals generated.</div>}
          </div>
        </Panel>
        <Panel title="Known gaps" icon={AlertTriangle}>
          <FactList title="Conviction gaps" items={evidence?.conviction?.known_gaps ?? evidence?.corroboration?.known_gaps ?? []} />
          {evidence?.data_quality && (
            <div className="readiness-callout">
              <strong>{evidence.data_quality.label}</strong>
              <span>Data quality {evidence.data_quality.score}</span>
              <FactList title="Data-quality reasons" items={evidence.data_quality.reasons} />
            </div>
          )}
        </Panel>
      </section>

      <section className="detail-grid">
        <Panel title="Evidence" icon={Database}>
          <div className="stat-grid">
            <Stat label="Season rate" value={fmtNum(detail.season_rate, 3)} />
            <Stat label="Last 5 rate" value={fmtNum(detail.last5_rate, 3)} />
            <Stat label="Last 10 rate" value={fmtNum(detail.last10_rate, 3)} />
            <Stat label="Stat key" value={String(evidence?.rates?.stat_key ?? "-")} compact />
            <Stat label="Match" value={String(evidence?.match_provenance?.match_method ?? "-")} compact />
            <Stat label="Log sample" value={String(evidence?.match_provenance?.logs_sample_size ?? "-")} />
            <Stat label="Team" value={String(evidence?.team_assignment?.team_name ?? "-")} compact />
            <Stat label="Team source" value={String(evidence?.team_assignment?.assignment_method ?? "-")} compact />
          </div>
          <p className="note">{evidence?.formula ?? "Evidence packet unavailable."}</p>
        </Panel>
        <Panel title="Missing data" icon={ShieldCheck}>
          {evidence?.readiness && (
            <div className="readiness-callout">
              <strong>{evidence.readiness.status.replace("_", " ")}</strong>
              <span>Score {evidence.readiness.score}</span>
              <FactList title="Readiness reasons" items={evidence.readiness.reasons} />
            </div>
          )}
          <FactList title="Warnings" items={evidence?.missing_data?.length ? evidence.missing_data : detail.missing_data} />
        </Panel>
      </section>

      <section className="detail-grid">
        <Panel title="Availability" icon={AlertTriangle}>
          <div className="stat-grid">
            <Stat label="Status" value={String(evidence?.availability?.player_status ?? "unknown")} compact />
            <Stat label="Freshness" value={String(evidence?.availability?.freshness_status ?? "missing")} compact />
            <Stat label="Source" value={String(evidence?.availability?.source ?? "-")} compact />
            <Stat label="Fetched" value={fmtDate(evidence?.availability?.fetched_at)} compact />
          </div>
          <FactList title="Availability notes" items={evidence?.availability?.warnings ?? []} />
        </Panel>
        <Panel title="Pre-game context" icon={History}>
          <div className="stat-grid">
            <Stat label="Last refresh" value={fmtDate(evidence?.context_refresh?.latest_run?.finished_at ?? evidence?.context_refresh?.latest_run?.started_at)} compact />
            <Stat label="AI status" value={String(evidence?.context_refresh?.latest_run?.ai_status ?? "not run")} compact />
            <Stat label="Impacts" value={String(evidence?.context_refresh?.prop_impacts?.length ?? 0)} compact />
            <Stat label="Run status" value={String(evidence?.context_refresh?.latest_run?.status ?? "-")} compact />
            <Stat label="Context" value={String(evidence?.context_refresh?.context_review?.context_review_status ?? "missing")} compact />
            <Stat label="Hermes notes" value={String((evidence?.context_refresh?.context_review?.hermes_warning_count ?? 0) + (evidence?.context_refresh?.context_review?.hermes_role_note_count ?? 0))} compact />
          </div>
          {evidence?.context_refresh?.context_review && contextReviewStatus(evidence.context_refresh.context_review) !== "clean" && (
            <div className="readiness-callout">
              <strong>{contextReviewLabel(evidence.context_refresh.context_review)}</strong>
              <span>{evidence.context_refresh.context_review.messages?.[0] ?? "Review latest pre-game context before acting."}</span>
            </div>
          )}
          <FactList
            title="Context impacts"
            items={(evidence?.context_refresh?.prop_impacts ?? []).map((impact) =>
              `${asText(impact.impact_type, "context")}: ${asText(impact.message, "Review latest context before action.")}`
            )}
          />
          <FactList title="Refresh warnings" items={evidence?.context_refresh?.latest_run?.warnings ?? []} />
        </Panel>
      </section>

      <section className="detail-grid">
        <Panel title="Game environment" icon={Trophy}>
          <div className="stat-grid">
            <Stat label="Spread" value={fmtNum(evidence?.game_context?.spread)} />
            <Stat label="Spread team" value={String(evidence?.game_context?.spread_team ?? "-")} compact />
            <Stat label="Total" value={fmtNum(evidence?.game_context?.total)} />
            <Stat label="Home total" value={fmtNum(evidence?.game_context?.home_implied_total)} />
            <Stat label="Away total" value={fmtNum(evidence?.game_context?.away_implied_total)} />
            <Stat label="Team total" value={fmtNum(evidence?.game_context?.team_implied_total)} />
            <Stat label="Books" value={String(evidence?.game_context?.book_count ?? "-")} compact />
            <Stat label="Home/Away" value={String(evidence?.game_context?.home_away ?? "-")} compact />
          </div>
          <FactList title="Game notes" items={evidence?.game_context?.notes ?? []} />
        </Panel>
        <Panel title="Focused Hermes analysis" icon={Zap}>
          <HermesEdgeAnalysisPanel analysis={evidence?.hermes_edge_analysis} propSnapshotId={detail.id} onComplete={() => void load()} />
        </Panel>
      </section>

      <section className="detail-grid">
        <Panel title="AI analyst notes" icon={Sparkles}>
          {evidence?.context_refresh?.latest_run?.metadata?.hermes ? (
            <>
              <HermesFindings metadata={evidence.context_refresh.latest_run.metadata.hermes as Record<string, unknown>} />
              <details className="review-details">
                <summary>Show raw Hermes metadata</summary>
                <pre className="status-json compact-json">{JSON.stringify(evidence.context_refresh.latest_run.metadata.hermes, null, 2)}</pre>
              </details>
            </>
          ) : evidence?.context_refresh?.latest_run?.metadata?.ai_output ? (
            <pre className="status-json compact-json">{JSON.stringify(evidence.context_refresh.latest_run.metadata.ai_output, null, 2)}</pre>
          ) : (
            <div className="empty-state">No pre-game AI or Hermes review output stored for the latest context run.</div>
          )}
        </Panel>
      </section>

      <section className="detail-grid">
        <Panel title="Teammate context" icon={Activity}>
          <FactList title="Notes" items={((evidence?.teammate_context?.notes as string[] | undefined) ?? [])} />
          <pre className="status-json compact-json">{JSON.stringify(evidence?.teammate_context ?? {}, null, 2)}</pre>
        </Panel>
        <Panel title="Matchup context" icon={ShieldCheck}>
          <div className="stat-grid">
            <Stat label="Role" value={String(evidence?.role_matchup_context?.player_role?.label ?? "-")} compact />
            <Stat label="Rating" value={String(evidence?.role_matchup_context?.rating ?? "unknown")} compact />
            <Stat label="Stat" value={String(evidence?.role_matchup_context?.stat_label ?? "-")} compact />
            <Stat label="Opponent" value={String(evidence?.role_matchup_context?.opponent?.name ?? "-")} compact />
            <Stat label="Season" value={fmtNum(evidence?.role_matchup_context?.allowance?.season_avg)} />
            <Stat label="Last 10" value={fmtNum(evidence?.role_matchup_context?.allowance?.last_10_avg)} />
            <Stat label="Last 5" value={fmtNum(evidence?.role_matchup_context?.allowance?.last_5_avg)} />
            <Stat label="Sample" value={String(evidence?.role_matchup_context?.allowance?.season_sample_size ?? 0)} compact />
            <Stat
              label="Rank"
              value={
                evidence?.role_matchup_context?.allowance?.rank_high_allowed
                  ? `${evidence.role_matchup_context.allowance.rank_high_allowed}/${evidence.role_matchup_context.allowance.teams_ranked ?? "-"}`
                  : "-"
              }
              compact
            />
          </div>
          {evidence?.role_matchup_context?.fact && <p className="note">{evidence.role_matchup_context.fact}</p>}
          <FactList title="Role reasons" items={evidence?.role_matchup_context?.player_role?.reasons ?? []} />
          <FactList title="Warnings" items={evidence?.role_matchup_context?.warnings ?? []} />
        </Panel>
        <Panel title="Opponent context" icon={ShieldCheck}>
          <FactList title="Notes" items={((evidence?.opponent_context?.notes as string[] | undefined) ?? [])} />
          <pre className="status-json compact-json">{JSON.stringify(evidence?.opponent_context ?? {}, null, 2)}</pre>
        </Panel>
      </section>

      <section className="panel">
        <div className="panel-heading">
          <Gauge size={18} />
          <h2>Context adjustments</h2>
        </div>
        <pre className="status-json compact-json">{JSON.stringify(evidence?.context_adjustments ?? {}, null, 2)}</pre>
      </section>

      <section className="panel">
        <div className="panel-heading">
          <BarChart3 size={18} />
          <h2>Recent logs</h2>
        </div>
        <RecentLogTable logs={evidence?.recent_logs ?? []} statKey={String(evidence?.rates?.stat_key ?? "points")} />
      </section>

      <section className="panel">
        <div className="panel-heading">
          <Sparkles size={18} />
          <h2>AI explanation</h2>
          <button className="ghost-button ml-auto" onClick={analyze} disabled={analyzing}>
            {analyzing ? <Loader2 className="animate-spin" size={16} /> : <Sparkles size={16} />}
            <span>{analyzing ? "Analyzing" : "Analyze"}</span>
          </button>
        </div>
        {detail.ai ? (
          <div className="ai-block">
            <p>{detail.ai.verdict}</p>
            <FactList title="AI drivers" items={detail.ai.drivers} />
            <FactList title="AI risks" items={detail.ai.risks} />
            <FactList title="Changes" items={detail.ai.change_triggers} />
          </div>
        ) : (
          <div className="empty-state">Run AI analysis to generate a fact-packet explanation.</div>
        )}
      </section>
    </div>
  );
}

function GamePage() {
  const { gameId } = useParams();
  const [data, setData] = useState<{ game: Record<string, unknown>; props: PropDetail[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!gameId) return;
    api.game(gameId).then(setData).catch((err) => setError(err.message));
  }, [gameId]);
  if (error) return <Alert tone="danger" text={error} />;
  if (!data) return <LoadingBlock label="Loading game" />;
  return (
    <div className="space-y-5">
      <section className="hero-band">
        <div>
          <div className="eyebrow">Game research</div>
          <h1>
            {String(data.game.away_team)} @ {String(data.game.home_team)}
          </h1>
          <p>{fmtTime(String(data.game.commence_time ?? ""))}</p>
        </div>
      </section>
      <PropTable props={data.props} />
    </div>
  );
}

function PlayerPage() {
  const { playerName } = useParams();
  const navigate = useNavigate();
  const [logs, setLogs] = useState<EvidenceLog[]>([]);
  const [splits, setSplits] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!playerName || Number.isNaN(Number(playerName))) return;
    Promise.all([api.playerLogs(playerName), api.playerSplits(playerName)])
      .then(([logData, splitData]) => {
        setLogs((logData.logs as EvidenceLog[]) ?? []);
        setSplits(splitData);
      })
      .catch((err) => setError(err.message));
  }, [playerName]);
  return (
    <section className="panel">
      <div className="panel-heading">
        <Activity size={18} />
        <h2>{playerName ? `Player ${decodeURIComponent(playerName)}` : "Player"}</h2>
      </div>
      {error && <Alert tone="danger" text={error} />}
      {splits ? (
        <div className="space-y-4">
          <div className="stat-grid">
            <Stat label="Games" value={String(splits.games ?? 0)} />
            <Stat label="Last 5 min" value={fmtNum((splits.minutes as Record<string, number | null>)?.last_5_avg)} />
          </div>
          <RecentLogTable logs={logs} statKey="points" />
        </div>
      ) : (
        <div className="empty-state large">Player logs appear after an ESPN stat refresh matches this player.</div>
      )}
      <button className="primary-button mt-4" onClick={() => navigate("/dashboard")}>
        <span>Back to board</span>
      </button>
    </section>
  );
}

function WatchlistPage() {
  const [data, setData] = useState<WatchlistData | null>(null);
  const [history, setHistory] = useState<WatchlistHistory | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(async () => {
    setData(await api.watchlist());
  }, []);

  useEffect(() => {
    setLoading(true);
    load()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [load]);

  async function refreshAll() {
    setRefreshing(true);
    setError(null);
    setMessage(null);
    try {
      const board = await api.refreshCurrentBoard();
      await api.refreshWatchlist();
      await load();
      const warnings = ((board.warnings as unknown[]) ?? []).length;
      setMessage(warnings ? `Updated watchlist with ${warnings} board warnings.` : "Board and watchlist updated.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Watchlist refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  async function refreshItem(item: WatchlistItem) {
    setError(null);
    await api.refreshWatchlistItem(item.id);
    await load();
  }

  async function editNotes(item: WatchlistItem) {
    const next = window.prompt("Watchlist notes", item.notes ?? "");
    if (next === null) return;
    await api.updateWatchlist(item.id, { notes: next });
    await load();
  }

  async function archiveItem(item: WatchlistItem) {
    await api.archiveWatchlist(item.id);
    if (history?.item.id === item.id) setHistory(null);
    await load();
  }

  async function viewHistory(item: WatchlistItem) {
    setHistory(await api.watchlistHistory(item.id));
  }

  if (loading) return <LoadingBlock label="Loading watchlist" />;
  const summary = data?.summary;
  return (
    <div className="space-y-5">
      <section className="hero-band">
        <div>
          <div className="eyebrow">Watchlist</div>
          <h1>Line movement tracker</h1>
          <p>Save props from the board or detail page, then track line, price, model, readiness, availability, and result changes.</p>
        </div>
        <button className="primary-button" onClick={refreshAll} disabled={refreshing}>
          {refreshing ? <Loader2 className="animate-spin" size={18} /> : <RefreshCcw size={18} />}
          <span>{refreshing ? "Refreshing" : "Refresh board + watchlist"}</span>
        </button>
      </section>
      {error && <Alert tone="danger" text={error} />}
      {message && <Alert tone="warning" text={message} />}
      {data?.latest_offer_updated_at && <Alert tone="info" text={`Latest stored watchlist offer: ${fmtDate(data.latest_offer_updated_at)}.`} />}
      <section className="metric-grid">
        <Metric title="Active" value={String(summary?.active ?? 0)} detail="Watched items" icon={Bookmark} />
        <Metric title="Actionable" value={String(summary?.actionable ?? 0)} detail="Ready right now" icon={Sparkles} />
        <Metric title="Moved" value={String(summary?.line_moved ?? 0)} detail="Best line changed" icon={Activity} />
        <Metric title="Graded" value={String(summary?.graded ?? 0)} detail="Has result data" icon={Trophy} />
      </section>
      <section className="metric-grid">
        <Metric title="Needs review" value={String(summary?.needs_review ?? 0)} detail="Identity/readiness blocked" icon={ShieldCheck} />
        <Metric title="Rec changed" value={String(summary?.recommendation_changed ?? 0)} detail="Model label shifted" icon={Gauge} />
        <Metric title="Availability" value={String(summary?.availability_changed ?? 0)} detail="Status changed" icon={AlertTriangle} />
        <Metric title="History" value={String(data?.items.reduce((sum, item) => sum + item.event_count, 0) ?? 0)} detail="Stored events" icon={History} />
      </section>
      {data?.items.length ? (
        <div className="watchlist-grid">
          {data.items.map((item) => (
            <WatchlistCard
              key={item.id}
              item={item}
              onRefresh={() => refreshItem(item)}
              onHistory={() => viewHistory(item)}
              onEdit={() => editNotes(item)}
              onArchive={() => archiveItem(item)}
            />
          ))}
        </div>
      ) : (
        <div className="empty-state large">No active watched props yet. Use Watch on a dashboard card, sportsbook offer slot, or prop detail page.</div>
      )}
      {history && <WatchlistHistoryPanel history={history} onClose={() => setHistory(null)} />}
    </div>
  );
}

function WatchlistCard({
  item,
  onRefresh,
  onHistory,
  onEdit,
  onArchive
}: {
  item: WatchlistItem;
  onRefresh: () => void;
  onHistory: () => void;
  onEdit: () => void;
  onArchive: () => void;
}) {
  const best = item.current_best_offer;
  const sameBook = item.same_book_offer;
  const movement = item.movement;
  const clv = item.clv;
  const atWatch = item.at_watch_context;
  const hermesEdge = item.hermes_edge_analysis;
  const chips = [
    atWatch?.evaluation_sample ? "evaluation sample" : null,
    hermesEdge ? hermesEdgeLabel(hermesEdge) : null,
    atWatch?.context_review && contextReviewStatus(atWatch.context_review) !== "clean" ? contextReviewLabel(atWatch.context_review) : null,
    movement.line_moved ? `${movement.line_direction} line` : null,
    movement.price_moved ? "price moved" : null,
    movement.best_book_changed ? "book changed" : null,
    movement.recommendation_changed ? "rec changed" : null,
    movement.readiness_changed ? "readiness changed" : null,
    movement.availability_changed ? "availability changed" : null,
    clv?.available ? (clv.beat_closing_line ? "beat close" : "missed close") : clv?.missing_reason ? "CLV missing" : null
  ].filter(Boolean) as string[];
  return (
    <article className="watch-card">
      <div className="watch-card-top">
        <div>
          <InfoTip text={marketHelp(item.market_label, item.prop_type)}>
            <div className="grouped-kicker">{item.market_label}</div>
          </InfoTip>
          <h3>{item.player_name}</h3>
          <p>{sideText(item.watched_side)} · watched {item.watched_bookmaker ?? "any book"} at {item.watched_line_value ?? "-"}</p>
        </div>
        <span className={`context-chip context-${best?.actionable ? "info" : best?.readiness_status === "unavailable" ? "danger" : "warning"}`}>
          {best?.readiness_status ?? "no offer"}
        </span>
      </div>
      {atWatch && (
        <div className="conviction-strip">
          {atWatch.conviction?.label && <strong>Watched as {atWatch.conviction.label.replace(/_/g, " ")} {asText(atWatch.conviction.score)}</strong>}
          {atWatch.readiness?.status && <span>readiness {atWatch.readiness.status}</span>}
          {atWatch.availability?.source && (
            <span>{availabilitySourceLabel(atWatch.availability.source, atWatch.availability.freshness)} · {asText(atWatch.availability.status)}</span>
          )}
          {atWatch.market_vs_model?.edge !== null && atWatch.market_vs_model?.edge !== undefined && (
            <span>edge {fmtEdgePoints(Number(atWatch.market_vs_model.edge) * 100)}</span>
          )}
          {atWatch.context_review && <span>{contextReviewLabel(atWatch.context_review)}</span>}
        </div>
      )}
      <div className="watch-stats">
        <Stat label="Current best" value={best ? `${best.bookmaker} ${best.line_value}` : "-"} compact />
        <Stat label="Same book" value={sameBook ? `${sameBook.bookmaker} ${sameBook.line_value}` : "-"} compact />
        <Stat label="Projection" value={fmtNum(best?.projected_mean)} compact />
        <Stat label="Prob" value={fmtPct(best?.probability)} compact />
        <Stat label="Conf" value={String(best?.confidence ?? "-")} compact />
        <Stat label="Result" value={asText(item.result?.result)} compact />
        <Stat label="CLV" value={clv?.available ? fmtNum(clv.side_adjusted_clv ?? undefined, 2) : asText(clv?.missing_reason, "No close")} compact />
      </div>
      <div className="movement-chips">
        {chips.length ? chips.map((chip) => <span key={chip}>{chip}</span>) : <span>No major movement</span>}
      </div>
      <p className="watch-summary">{movement.summary}</p>
      {clv?.available && (
        <p className="watch-summary">Closing proxy: {asText(clv.closing_bookmaker)} {asText(clv.closing_line)} · {clv.beat_closing_line ? "beat close" : "did not beat close"}</p>
      )}
      {!clv?.available && clv?.missing_reason && <p className="watch-note">CLV unavailable: {clv.missing_reason}</p>}
      {atWatch?.context_review && contextReviewStatus(atWatch.context_review) !== "clean" && (
        <p className="watch-note">Context review: {atWatch.context_review.messages?.[0] ?? "Review Hermes/context warnings before evaluating this watched prop."}</p>
      )}
      {atWatch?.evaluation_sample && <p className="watch-note">Next: refresh before tip, compute closing proxy, then grade after final.</p>}
      {Boolean(item.supplemental_offers?.length) && (
        <p className="watch-note">
          Experimental {item.supplemental_offers?.[0]?.bookmaker ?? "source"}:
          {" "}line {asText(item.supplemental_offers?.[0]?.line_value)}
          {" "}O {asText(item.supplemental_offers?.[0]?.over_price, "-")}
          {" "}U {asText(item.supplemental_offers?.[0]?.under_price, "-")}
          {" "}· fetched {fmtDate(item.supplemental_offers?.[0]?.fetched_at)}
          {" "}· not used for recommendations
        </p>
      )}
      {item.notes && <p className="watch-note">{item.notes}</p>}
      <div className="watch-actions">
        <Link className="tiny-button" to={`/props/${best?.prop_snapshot_id ?? item.prop_snapshot_id}`}>View prop</Link>
        <HermesEdgeButton
          propSnapshotId={best?.prop_snapshot_id ?? item.prop_snapshot_id}
          groupId={item.group_key}
          watchlistItemId={item.id}
          analysis={hermesEdge}
          compact
        />
        <button className="tiny-button" onClick={onHistory}><History size={13} /> History</button>
        <button className="tiny-button" onClick={onRefresh}><RefreshCcw size={13} /> Refresh</button>
        <button className="tiny-button" onClick={onEdit}><Pencil size={13} /> Notes</button>
        <button className="tiny-button" onClick={onArchive}><Archive size={13} /> Archive</button>
      </div>
    </article>
  );
}

function WatchlistHistoryPanel({ history, onClose }: { history: WatchlistHistory; onClose: () => void }) {
  return (
    <section className="panel">
      <div className="panel-heading">
        <History size={18} />
        <h2>Watch history: {history.item.player_name}</h2>
        <button className="ghost-button ml-auto" onClick={onClose}>Close</button>
      </div>
      <div className="detail-grid">
        <div>
          <h3 className="mini-heading">Events</h3>
          <div className="event-list">
            {history.events.map((event) => (
              <div key={event.id} className={`event-row event-${event.severity}`}>
                <strong>{event.event_type.replace(/_/g, " ")}</strong>
                <span>{fmtTime(event.event_time)}</span>
                <p>{event.message}</p>
              </div>
            ))}
            {!history.events.length && <div className="empty-state">No events yet.</div>}
          </div>
        </div>
        <div>
          <h3 className="mini-heading">Offer snapshots</h3>
          <div className="event-list">
            {history.snapshots.map((snapshot, index) => (
              <div key={`${snapshot.id ?? index}`} className="event-row">
                <strong>{asText(snapshot.bookmaker)} {asText(snapshot.line_value)}</strong>
                <span>{fmtTime(asText(snapshot.created_at, ""))}</span>
                <p>{asText(snapshot.recommendation)} · {sideText(asText(snapshot.recommended_side, ""))} · C{asText(snapshot.confidence)}</p>
              </div>
            ))}
            {!history.snapshots.length && <div className="empty-state">No snapshots yet.</div>}
          </div>
        </div>
      </div>
    </section>
  );
}

function ModelQualityPage() {
  const [calibration, setCalibration] = useState<ModelQualityCalibration | null>(null);
  const [performance, setPerformance] = useState<ModelQualityPerformance | null>(null);
  const [groupedPerformance, setGroupedPerformance] = useState<ModelQualityGroupedPerformance | null>(null);
  const [projectionDiagnostics, setProjectionDiagnostics] = useState<ProjectionDiagnostics | null>(null);
  const [probabilityCalibration, setProbabilityCalibration] = useState<ProbabilityCalibrationStatus | null>(null);
  const [modelComparison, setModelComparison] = useState<ModelComparison | null>(null);
  const [v4Validation, setV4Validation] = useState<V4Validation | null>(null);
  const [v5Validation, setV5Validation] = useState<V5Validation | null>(null);
  const [v32Validation, setV32Validation] = useState<V32Validation | null>(null);
  const [v33Validation, setV33Validation] = useState<V33Validation | null>(null);
  const [v34Validation, setV34Validation] = useState<V34Validation | null>(null);
  const [v35Validation, setV35Validation] = useState<V35Validation | null>(null);
  const [reboundPriceReliability, setReboundPriceReliability] = useState<ReboundPriceReliability | null>(null);
  const [gameEnvironmentReliability, setGameEnvironmentReliability] = useState<GameEnvironmentReliability | null>(null);
  const [gameShockReliability, setGameShockReliability] = useState<GameShockReliability | null>(null);
  const [marketBaseline, setMarketBaseline] = useState<MarketBaselineStatus | null>(null);
  const [prospectiveReliability, setProspectiveReliability] = useState<ProspectiveReliability | null>(null);
  const [slateReview, setSlateReview] = useState<SlateReview | null>(null);
  const [conviction, setConviction] = useState<ModelQualityConviction | null>(null);
  const [coverage, setCoverage] = useState<ResultsCoverage | null>(null);
  const [closing, setClosing] = useState<ClosingLinesData | null>(null);
  const [reconciliation, setReconciliation] = useState<ReconciliationAudit | null>(null);
  const [probabilityCoverage, setProbabilityCoverage] = useState<ProbabilityCoverage | null>(null);
  const [clvReadiness, setClvReadiness] = useState<ClvReadiness | null>(null);
  const [activation, setActivation] = useState<ModelQualityActivation | null>(null);
  const [evaluationRun, setEvaluationRun] = useState<ConvictionEvaluationRun | null>(null);
  const [productionSkill, setProductionSkill] = useState<ProductionSkillCheck | null>(null);
  const [captureReadiness, setCaptureReadiness] = useState<CaptureReadiness | null>(null);
  const [captureSelfCheck, setCaptureSelfCheck] = useState<CaptureSelfCheck | null>(null);
  const [rateBacktest, setRateBacktest] = useState<RateBacktest | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    const reviewDate = chicagoDate();
    const [nextCalibration, nextPerformance, nextGroupedPerformance, nextProjectionDiagnostics, nextProbabilityCalibration, nextModelComparison, nextV4Validation, nextV5Validation, nextV32Validation, nextV33Validation, nextV34Validation, nextV35Validation, nextReboundPriceReliability, nextGameEnvironment, nextGameShock, nextSlateReview, nextConviction, nextCoverage, nextClosing, nextReconciliation, nextProbability, nextClv] = await Promise.all([
      api.modelQualityCalibration(),
      api.modelQualityPerformance(),
      api.modelQualityGroupedPerformance(),
      api.modelQualityProjectionDiagnostics(),
      api.modelQualityProbabilityCalibration(),
      api.modelQualityModelComparison(),
      api.modelQualityV4Validation(),
      api.modelQualityV5Validation(),
      api.modelQualityV32Validation(),
      api.modelQualityV33Validation(),
      api.modelQualityV34Validation(),
      api.modelQualityV35Validation(),
      api.modelQualityReboundPriceReliability(),
      api.modelQualityGameEnvironmentReliability(),
      api.modelQualityGameShockReliability(),
      api.modelQualitySlateReview(reviewDate),
      api.modelQualityConviction(),
      api.resultsCoverage(),
      api.closingLines(),
      api.reconciliationAudit(),
      api.modelQualityProbabilityCoverage(),
      api.modelQualityClvReadiness()
    ]);
    const [nextMarketBaseline, nextProspectiveReliability, nextProductionSkill, nextCaptureReadiness, nextCaptureSelfCheck, nextRateBacktest] = await Promise.all([
      api.modelQualityMarketBaseline(),
      api.modelQualityProspectiveReliability(),
      api.modelQualityProductionSkill(),
      api.modelQualityCaptureReadiness(),
      api.modelQualityCaptureSelfCheck(),
      api.modelQualityRateBacktest()
    ]);
    setProductionSkill(nextProductionSkill);
    setCaptureReadiness(nextCaptureReadiness);
    setCaptureSelfCheck(nextCaptureSelfCheck);
    setRateBacktest(nextRateBacktest);
    setCalibration(nextCalibration);
    setPerformance(nextPerformance);
    setGroupedPerformance(nextGroupedPerformance);
    setProjectionDiagnostics(nextProjectionDiagnostics);
    setProbabilityCalibration(nextProbabilityCalibration);
    setModelComparison(nextModelComparison);
    setV4Validation(nextV4Validation);
    setV5Validation(nextV5Validation);
    setV32Validation(nextV32Validation);
    setV33Validation(nextV33Validation);
    setV34Validation(nextV34Validation);
    setV35Validation(nextV35Validation);
    setReboundPriceReliability(nextReboundPriceReliability);
    setGameEnvironmentReliability(nextGameEnvironment);
    setGameShockReliability(nextGameShock);
    setMarketBaseline(nextMarketBaseline);
    setProspectiveReliability(nextProspectiveReliability);
    setSlateReview(nextSlateReview);
    setConviction(nextConviction);
    setCoverage(nextCoverage);
    setClosing(nextClosing);
    setReconciliation(nextReconciliation);
    setProbabilityCoverage(nextProbability);
    setClvReadiness(nextClv);
  }, []);
  useEffect(() => {
    setLoading(true);
    load()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [load]);
  async function computeClosing() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.computeClosingLines();
      setMessage(`Closing proxies processed: ${asNumber(result.processed)} groups, ${asNumber(result.unavailable)} unavailable.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Closing-line computation failed");
    } finally {
      setBusy(false);
    }
  }
  async function rebuildProbabilityCalibration(dryRun: boolean) {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildProbabilityCalibration({ model_version: "player_history_v3", dry_run: dryRun });
      setMessage(`${dryRun ? "Calibration dry run" : "Calibration rebuilt"}: ${asNumber(result.training_rows)} grouped rows, ${asNumber(result.active_profiles)} active profiles.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Probability calibration rebuild failed");
    } finally {
      setBusy(false);
    }
  }
  async function dryRunV4() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildV4(true);
      const validation = (result.validation as Record<string, unknown> | undefined) ?? {};
      setMessage(`v4 shadow validation: ${asNumber(validation.prediction_count)} predictions across ${asNumber(validation.heldout_game_date_count)} held-out dates. No model was activated.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "v4 shadow validation failed");
    } finally {
      setBusy(false);
    }
  }
  async function dryRunV5() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildV5(true);
      const validation = (result.validation as Record<string, unknown> | undefined) ?? {};
      setMessage(`v5 dry validation: ${asNumber(validation.prediction_count)} predictions across ${asNumber(validation.heldout_game_date_count)} held-out dates. No artifact or production pick was changed.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "v5 shadow validation failed");
    } finally {
      setBusy(false);
    }
  }
  async function dryRunV32() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildV32(true);
      setMessage(`v3.2 dry run projected ${asNumber(result.projected_rows)} shadow rows with no provider calls or writes.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "v3.2 shadow validation failed");
    } finally {
      setBusy(false);
    }
  }
  async function dryRunV33() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildV33(true);
      setMessage(`v3.3 dry run projected ${asNumber(result.projected_rows)} shadow rows with no provider calls or writes.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "v3.3 shadow validation failed");
    } finally {
      setBusy(false);
    }
  }
  async function dryRunV34() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildV34(true);
      setMessage(`v3.4 dry run projected ${asNumber(result.projected_rows)} shadow rows with no provider calls or writes.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "v3.4 shadow validation failed");
    } finally {
      setBusy(false);
    }
  }
  async function dryRunV35() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildV35(true);
      setMessage(`v3.5 dry run projected ${asNumber(result.projected_rows)} rebound shadows with no provider calls or writes.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "v3.5 rebound shadow validation failed");
    } finally {
      setBusy(false);
    }
  }
  async function rebuildMarketBaseline(dryRun: boolean) {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.rebuildMarketBaseline(dryRun);
      setMessage(
        `${dryRun ? "Market baseline dry run" : "Market baseline rebuilt"}: ${asNumber(result.candidate_rows)} candidates, ${asNumber(result.written)} written, no provider calls.`
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Market baseline rebuild failed");
    } finally {
      setBusy(false);
    }
  }
  async function activateQuality() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.activateModelQuality({ auto_reconcile: true, compute_closing: true, grade_finals: true, refresh_board: false });
      setActivation(result);
      setMessage(`Activation complete: ${asNumber(result.after.linked_games)} linked games, ${asNumber(result.after.closing_snapshots)} closing snapshots, ${asNumber(result.after.graded_results)} graded results.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Model Quality activation failed");
    } finally {
      setBusy(false);
    }
  }
  async function runConvictionEvaluation(dryRun: boolean) {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.convictionEvaluationRun({
        dry_run: dryRun,
        watch_ready_edges: !dryRun,
        max_watch_count: 5,
        min_conviction_score: 58,
        labels: ["lean", "play", "strong_play"]
      });
      setEvaluationRun(result);
      setMessage(
        dryRun
          ? `Evaluation dry run found ${asNumber(result.coverage_summary.selected_candidates)} candidates.`
          : `Evaluation sample updated: ${asNumber(result.created_count)} added, ${asNumber(result.duplicate_count)} duplicates.`
      );
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Conviction evaluation failed");
    } finally {
      setBusy(false);
    }
  }
  async function gradeFromQuality() {
    setBusy(true);
    setMessage(null);
    setError(null);
    try {
      const result = await api.gradeFinalGames();
      setMessage(`Grading complete: ${asNumber(result.graded)} graded, ${asNumber(result.skipped)} skipped.`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Grading failed");
    } finally {
      setBusy(false);
    }
  }
  async function linkCandidate(oddsGameId: number, candidate: Record<string, unknown>) {
    setBusy(true);
    setError(null);
    try {
      await api.createGameLink({
        odds_game_id: oddsGameId,
        espn_game_id: Number(candidate.espn_game_id),
        confidence: Number(candidate.confidence ?? 1),
        notes: "linked_from_model_quality",
        linked_by: "model_quality"
      });
      setMessage("Game linked. Recomputed reconciliation and grading coverage.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Game link failed");
    } finally {
      setBusy(false);
    }
  }
  async function unlinkGameLink(id: number) {
    setBusy(true);
    setError(null);
    try {
      await api.deleteGameLink(id);
      setMessage("Game link removed.");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Game unlink failed");
    } finally {
      setBusy(false);
    }
  }
  if (loading) return <LoadingBlock label="Loading model quality" />;
  const summary = calibration?.summary ?? {};
  const coverageSummary = coverage?.summary ?? {};
  const closingSummary = closing?.summary ?? {};
  const reconciliationSummary = reconciliation?.summary ?? {};
  const v31Comparison = (projectionDiagnostics?.v3_1_shadow_comparison ?? {}) as Record<string, unknown>;
  const v31Shadow = (v31Comparison.shadow ?? {}) as Record<string, unknown>;
  const v31Active = (v31Comparison.active_v3 ?? {}) as Record<string, unknown>;
  const v31Gates = (v31Comparison.activation_gates ?? {}) as Record<string, unknown>;
  const v32Prospective = (v32Validation?.prospective ?? {}) as Record<string, unknown>;
  const v32Active = (v32Prospective.active_v3 ?? {}) as Record<string, unknown>;
  const v32Shadow = (v32Prospective.shadow_v3_2 ?? {}) as Record<string, unknown>;
  const v32Gates = v32Validation?.activation_gates ?? {};
  const v33Prospective = (v33Validation?.prospective ?? {}) as Record<string, unknown>;
  const v33Active = (v33Prospective.active_v3 ?? {}) as Record<string, unknown>;
  const v33Shadow = (v33Prospective.shadow_v3_3 ?? {}) as Record<string, unknown>;
  const v33Gates = v33Validation?.activation_gates ?? {};
  const v34Prospective = (v34Validation?.prospective ?? {}) as Record<string, unknown>;
  const v34Active = (v34Prospective.active_v3 ?? {}) as Record<string, unknown>;
  const v34Shadow = (v34Prospective.shadow_v3_4 ?? {}) as Record<string, unknown>;
  const v34Gates = v34Validation?.activation_gates ?? {};
  const v35Prospective = (v35Validation?.prospective ?? {}) as Record<string, unknown>;
  const v35Active = (v35Prospective.active_v3 ?? {}) as Record<string, unknown>;
  const v35Shadow = (v35Prospective.shadow_v3_5 ?? {}) as Record<string, unknown>;
  const v35Retrospective = (v35Validation?.retrospective_observational ?? {}) as Record<string, unknown>;
  const v35RetrospectiveActive = (v35Retrospective.active_v3 ?? {}) as Record<string, unknown>;
  const v35RetrospectiveShadow = (v35Retrospective.shadow_v3_5 ?? {}) as Record<string, unknown>;
  const v35Gates = v35Validation?.activation_gates ?? {};
  const reboundPriceSummary = reboundPriceReliability?.summary ?? {};
  const reboundSelected = reboundPriceReliability?.selected_offer ?? {};
  const reboundConsensus = reboundPriceReliability?.consensus_line ?? {};
  const reboundSelectedV3 = reboundSelected.active_v3 ?? {};
  const reboundConsensusV3 = reboundConsensus.active_v3 ?? {};
  const environmentSummary = gameEnvironmentReliability?.summary ?? {};
  const gameShockSummary = gameShockReliability?.summary ?? {};
  const baselineSummary = marketBaseline?.summary ?? {};
  const prospectiveSummary = prospectiveReliability?.summary ?? {};
  const prospectiveModels = prospectiveReliability?.models ?? {};
  const prospectiveActive = prospectiveModels.active_v3 ?? {};
  const prospectiveShadow = prospectiveModels.shadow_v3_2 ?? {};
  const prospectiveMarket = prospectiveModels.market_consensus ?? {};
  const prospectiveEarlyReview = prospectiveReliability?.early_review;
  const prospectiveActivation = prospectiveReliability?.activation;
  const v5Comparison = v5Validation?.comparison;
  const v5Active = v5Comparison?.active_v3 ?? {};
  const v5Shadow = v5Comparison?.shadow_v5 ?? {};
  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      {message && <Alert tone="warning" text={message} />}
      {productionSkill?.notice && <Alert tone="danger" text={productionSkill.notice} />}
      {captureReadiness && !captureReadiness.chain_proven && <Alert tone="warning" text={captureReadiness.message} />}
      {closingSummary.last_computed_at && <Alert tone="info" text={`Closing-line proxies last computed ${fmtDate(asText(closingSummary.last_computed_at))}. Metrics below use stored grades and closing snapshots.`} />}
      <section className="hero-band">
        <div>
          <div className="eyebrow">Model Quality</div>
          <h1>Calibration + CLV</h1>
          <p>Measure grading coverage, calibration, performance segments, reconciliation health, and closing-line proxy quality.</p>
        </div>
        <div className="button-row">
          <button className="ghost-button" onClick={gradeFromQuality} disabled={busy}>
            <Trophy size={18} />
            <span>Grade finals</span>
          </button>
          <button className="ghost-button" onClick={computeClosing} disabled={busy}>
            <RefreshCcw size={18} />
            <span>Compute closing</span>
          </button>
          <button className="primary-button" onClick={activateQuality} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={18} /> : <Sparkles size={18} />}
            <span>{busy ? "Running" : "Activate data"}</span>
          </button>
        </div>
      </section>
      {activation && <ActivationImpact activation={activation} />}
      <section className="metric-grid">
        <Metric title="Graded" value={String(summary.graded_count ?? coverageSummary.graded ?? 0)} detail="Quality sample" icon={Trophy} />
        <Metric title="Hit rate" value={fmtPct(summary.hit_rate as number | null | undefined)} detail="Graded hit/miss" icon={ShieldCheck} />
        <Metric title="MAE" value={fmtNum(summary.mae as number | null | undefined)} detail="Abs projection error" icon={Gauge} />
        <Metric title="CLV cover" value={String(asNumber(summary.clv_available_count))} detail={`${fmtPct(summary.beat_closing_line_rate as number | null | undefined)} beat close`} icon={Activity} />
      </section>
      <section className="detail-grid">
        <Panel title="Capture Chain Proof" icon={ShieldCheck}>
          <EvidenceNote category="prospective_t60" />
          <p className="panel-note">
            Snapshot to projection to immutable decision to evaluation sample to learning-eligible cluster primary.
            Every link must hold or a capture produces no usable evidence.
          </p>
          <div className="stat-grid mt-3">
            <Stat label="Chain proven" value={captureReadiness?.chain_proven ? "Yes" : "No"} compact />
            <Stat label="Trusted decisions" value={String(captureReadiness?.trusted_immutable_decisions ?? 0)} compact />
            <Stat label="T-60 samples" value={String(captureReadiness?.prospective_t60_samples ?? 0)} compact />
            <Stat label="Learning eligible" value={String(captureReadiness?.learning_eligible_cluster_primary ?? 0)} compact />
            <Stat label="Samples to go" value={String(captureReadiness?.samples_remaining ?? 200)} compact />
            <Stat label="Dates to go" value={String(captureReadiness?.game_dates_remaining ?? 20)} compact />
          </div>
          {captureSelfCheck ? (
            <>
              <h4 className="mt-4">
                Last trusted capture{captureSelfCheck.sync_run_id ? ` (sync ${captureSelfCheck.sync_run_id})` : ""}:{" "}
                {captureSelfCheck.status}
              </h4>
              <div className="summary-rows mt-2">
                {captureSelfCheck.checks.map((check) => (
                  <div className="summary-row" key={check.check}>
                    <span>{check.check.replace(/_/g, " ")}</span>
                    <strong className={check.passed ? "text-emerald-300" : "text-rose-300"}>
                      {check.passed ? "pass" : "fail"}
                    </strong>
                  </div>
                ))}
              </div>
              {captureSelfCheck.warnings.length ? (
                <ul className="note-list mt-2">
                  {captureSelfCheck.warnings.map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </ul>
              ) : null}
            </>
          ) : null}
        </Panel>
        <Panel title="Production Skill Check" icon={Gauge}>
          <EvidenceNote category="retrospective" />
          <p className="panel-note">
            Does the production model's probability beat a coin flip and the price it is betting into? Deduplicated to
            one offer per game, player, and market.
          </p>
          <div className="stat-grid mt-3">
            <Stat label="Rows" value={String(productionSkill?.count ?? 0)} compact />
            <Stat label="Hit rate" value={fmtPct(productionSkill?.hit_rate)} compact />
            <Stat label="Model Brier" value={fmtNum(productionSkill?.model?.brier, 4)} compact />
            <Stat label="Market Brier" value={fmtNum(productionSkill?.market_no_vig?.brier, 4)} compact />
            <Stat label="Coin flip Brier" value={fmtNum(productionSkill?.coin_flip_baseline?.brier, 4)} compact />
            <Stat label="Model log loss" value={fmtNum(productionSkill?.model?.log_loss, 4)} compact />
            <Stat label="Beats coin flip" value={productionSkill?.beats_coin_flip === null ? "-" : productionSkill?.beats_coin_flip ? "Yes" : "No"} compact />
            <Stat label="Beats market" value={productionSkill?.beats_market === null ? "-" : productionSkill?.beats_market ? "Yes" : "No"} compact />
            <Stat label="PLAY rows" value={String(productionSkill?.play_count ?? 0)} compact />
            <Stat label="PLAY hit rate" value={fmtPct(productionSkill?.play_hit_rate)} compact />
          </div>
        </Panel>
        <Panel title="Rate Projection Backtest" icon={BarChart3}>
          <div className="evidence-note">
            <span className="evidence-chip evidence-chip-muted">Component backtest</span>
            <span>Walk-forward on stored ESPN logs. No market data, no API credits, and it cannot activate a model.</span>
          </div>
          <p className="panel-note">
            The per-minute rate carries roughly three quarters of single-stat projection error, and unlike
            model-versus-market it stays measurable without odds. Every estimator sees only games before the
            target date; error is measured against actual minutes played to isolate the rate term.
          </p>
          <div className="stat-grid mt-3">
            <Stat label="Rows" value={String(rateBacktest?.sample.rows ?? 0)} compact />
            <Stat label="Players" value={String(rateBacktest?.sample.players ?? 0)} compact />
            <Stat label="Game dates" value={String(rateBacktest?.sample.game_dates ?? 0)} compact />
            <Stat label="Baseline MAE" value={fmtNum(rateBacktest?.ceiling.baseline_mae, 4)} compact />
            <Stat label="Oracle MAE" value={fmtNum(rateBacktest?.ceiling.oracle_mae, 4)} compact />
            <Stat label="Estimable" value={fmtPct(rateBacktest?.ceiling.estimable_share)} compact />
          </div>
          {rateBacktest?.ceiling.irreducible_share != null ? (
            <Alert
              tone="info"
              text={`${fmtPct(rateBacktest.ceiling.irreducible_share)} of rate error is within-game randomness that no estimator can remove. That bounds how much any rate work can ever recover.`}
            />
          ) : null}
          {rateBacktest?.methods.length ? (
            <div className="mini-table-wrap mt-3">
              <table className="mini-table">
                <thead>
                  <tr><th>Method</th><th>MAE</th><th>vs baseline</th><th>95% CI</th><th>Dates better</th></tr>
                </thead>
                <tbody>
                  {rateBacktest.methods.map((row) => (
                    <tr key={row.method}>
                      <td>{row.label}</td>
                      <td>{fmtNum(row.mae, 4)}</td>
                      <td>{row.is_baseline ? "baseline" : row.delta_percent == null ? "-" : `${row.delta_percent > 0 ? "+" : ""}${row.delta_percent.toFixed(2)}%`}</td>
                      <td>
                        {row.confidence_interval?.low == null
                          ? "-"
                          : `${row.confidence_interval.low.toFixed(2)}% to ${row.confidence_interval.high?.toFixed(2)}%${row.confidence_interval.excludes_zero ? "" : " (spans 0)"}`}
                      </td>
                      <td>{row.dates_improved == null ? "-" : `${row.dates_improved}/${rateBacktest.sample.game_dates}`}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="empty-state">No player logs available for a backtest yet.</div>
          )}
          <ul className="note-list mt-3">
            {(rateBacktest?.warnings ?? []).map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Panel>
        <Panel title="Prospective T-60 Reliability" icon={History}>
          <EvidenceNote category="prospective_t60" />
          <Alert tone="info" text="Only prospective, pre-tip, T-60-qualified, cluster-primary rows are compared. Market consensus is a benchmark and never changes picks." />
          <div className="stat-grid mt-3">
            <Stat label="Samples" value={String(asNumber(prospectiveSummary.prospective_t60_count))} compact />
            <Stat label="Game dates" value={String(asNumber(prospectiveSummary.game_date_count))} compact />
            <Stat label="Avg min to tip" value={fmtNum(maybeNumber(prospectiveSummary.average_minutes_to_tip), 1)} compact />
            <Stat label="Consensus cover" value={fmtPct(maybeNumber(prospectiveSummary.market_consensus_coverage_rate))} compact />
            <Stat label="v3 MAE" value={fmtNum(maybeNumber(prospectiveActive.mae), 3)} compact />
            <Stat label="v3 Brier" value={fmtNum(maybeNumber(prospectiveActive.brier), 3)} compact />
            <Stat label="v3.2 MAE" value={fmtNum(maybeNumber(prospectiveShadow.mae), 3)} compact />
            <Stat label="v3.2 Brier" value={fmtNum(maybeNumber(prospectiveShadow.brier), 3)} compact />
            <Stat label="Market MAE" value={fmtNum(maybeNumber(prospectiveMarket.mae), 3)} compact />
            <Stat label="Market Brier" value={fmtNum(maybeNumber(prospectiveMarket.brier), 3)} compact />
            <Stat label="Early review" value={prospectiveEarlyReview?.ready ? "Ready" : "Collecting"} compact />
            <Stat label="Activation" value={prospectiveActivation?.eligible ? "Gates pass" : "Blocked"} compact />
          </div>
          <div className="mini-table-wrap mt-3">
            <table className="mini-table quality-table">
              <thead>
                <tr><th>Probability</th><th>N</th><th>v3 hit</th><th>v3 Brier</th></tr>
              </thead>
              <tbody>
                {(prospectiveReliability?.by_probability_bucket ?? []).map((row) => (
                  <tr key={row.bucket}>
                    <td>{row.bucket.replace(/_/g, " ")}</td>
                    <td>{row.count}</td>
                    <td>{fmtPct(maybeNumber(row.active_v3.hit_rate))}</td>
                    <td>{fmtNum(maybeNumber(row.active_v3.brier), 3)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mini-table-wrap mt-3">
            <table className="mini-table quality-table">
              <thead>
                <tr><th>Model edge</th><th>N</th><th>v3 hit</th><th>v3 Brier</th></tr>
              </thead>
              <tbody>
                {(prospectiveReliability?.by_edge_bucket ?? []).map((row) => (
                  <tr key={row.bucket}>
                    <td>{row.bucket.replace(/_/g, " ")}</td>
                    <td>{row.count}</td>
                    <td>{fmtPct(maybeNumber(row.active_v3.hit_rate))}</td>
                    <td>{fmtNum(maybeNumber(row.active_v3.brier), 3)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {prospectiveEarlyReview && !prospectiveEarlyReview.ready && (
            <Alert
              tone="info"
              text={`Directional review needs ${prospectiveEarlyReview.remaining_samples} more samples and ${prospectiveEarlyReview.remaining_game_dates} more game dates. It cannot activate a model.`}
            />
          )}
          <FactList title="Activation blockers" items={prospectiveReliability?.activation_blockers ?? []} />
          <FactList title="Capture notes" items={prospectiveReliability?.warnings ?? []} />
        </Panel>
        <Panel title="Market Baseline Coverage" icon={Database}>
          <div className="stat-grid">
            <Stat label="Snapshots" value={String(asNumber(baselineSummary.snapshot_count))} compact />
            <Stat label="Sync runs" value={String(asNumber(baselineSummary.sync_run_count))} compact />
            <Stat label="Games" value={String(asNumber(baselineSummary.game_count))} compact />
            <Stat label="Avg books" value={fmtNum(maybeNumber(baselineSummary.average_bookmakers), 1)} compact />
            <Stat label="Same-line prices" value={String(asNumber(baselineSummary.probability_count))} compact />
            <Stat label="T-60 coverage" value={fmtPct(maybeNumber(baselineSummary.prospective_coverage_rate))} compact />
          </div>
          <div className="button-row mt-3">
            <button className="ghost-button" onClick={() => rebuildMarketBaseline(true)} disabled={busy}>Dry run baseline</button>
            <button className="ghost-button" onClick={() => rebuildMarketBaseline(false)} disabled={busy}>Rebuild from stored offers</button>
          </div>
          <FactList title="Baseline notes" items={marketBaseline?.warnings ?? []} />
        </Panel>
        <Panel title="Projection Accuracy" icon={Gauge}>
          <div className="stat-grid">
            <Stat label="Rows" value={String(asNumber(projectionDiagnostics?.summary.graded_count))} compact />
            <Stat label="Hit rate" value={fmtPct(projectionDiagnostics?.summary.hit_rate as number | null | undefined)} compact />
            <Stat label="MAE" value={fmtNum(projectionDiagnostics?.summary.mae as number | null | undefined, 2)} compact />
            <Stat label="Bias" value={fmtNum(projectionDiagnostics?.summary.bias as number | null | undefined, 2)} compact />
            <Stat label="Minutes misses" value={String(asNumber(projectionDiagnostics?.summary.minutes_driven_misses))} compact />
            <Stat label="Rate misses" value={String(asNumber(projectionDiagnostics?.summary.rate_driven_misses))} compact />
            <Stat label="Large-edge fails" value={String(asNumber(projectionDiagnostics?.summary.large_edge_failures))} compact />
            <Stat label="Role conflicts" value={String(asNumber(projectionDiagnostics?.summary.role_position_conflicts))} compact />
          </div>
          <FactList title="Notes" items={projectionDiagnostics?.warnings ?? []} />
        </Panel>
        <Panel title="v3.1 Shadow Reliability" icon={ShieldCheck}>
          <div className="stat-grid">
            <Stat label="Paired rows" value={String(asNumber(v31Comparison.count))} compact />
            <Stat label="Game dates" value={String(asNumber(v31Comparison.game_date_count))} compact />
            <Stat label="v3.1 MAE" value={fmtNum(maybeNumber(v31Shadow.mae), 3)} compact />
            <Stat label="v3 MAE" value={fmtNum(maybeNumber(v31Active.mae), 3)} compact />
            <Stat label="v3.1 min MAE" value={fmtNum(maybeNumber(v31Shadow.minutes_mae), 3)} compact />
            <Stat label="v3 min MAE" value={fmtNum(maybeNumber(v31Active.minutes_mae), 3)} compact />
            <Stat label="v3.1 Brier" value={fmtNum(maybeNumber(v31Shadow.brier), 3)} compact />
            <Stat label="Activation" value={v31Comparison.activation_eligible ? "Eligible" : "Shadow only"} compact />
          </div>
          <FactList title="Activation blockers" items={Object.entries(v31Gates).filter(([, passed]) => !passed).map(([key]) => key.replace(/_/g, " "))} />
        </Panel>
        <Panel title="v3.2 Opportunity Reliability" icon={Activity}>
          <Alert tone="info" text="Shadow-only opportunity model. Activation gates use prospective T-60 cluster-primary samples, not retrospective volume." />
          <div className="stat-grid mt-3">
            <Stat label="Paired offers" value={String(v32Validation?.paired_offer_count ?? 0)} compact />
            <Stat label="T-60 rows" value={String(v32Validation?.prospective_t60_count ?? 0)} compact />
            <Stat label="T-60 dates" value={String(v32Validation?.prospective_t60_game_date_count ?? 0)} compact />
            <Stat label="v3 MAE" value={fmtNum(maybeNumber(v32Active.mae), 3)} compact />
            <Stat label="v3.2 MAE" value={fmtNum(maybeNumber(v32Shadow.mae), 3)} compact />
            <Stat label="v3 Brier" value={fmtNum(maybeNumber(v32Active.brier), 3)} compact />
            <Stat label="v3.2 Brier" value={fmtNum(maybeNumber(v32Shadow.brier), 3)} compact />
            <Stat label="Activation" value={v32Validation?.activation_eligible ? "Eligible" : "Shadow only"} compact />
          </div>
          <FactList title="Activation blockers" items={Object.entries(v32Gates).filter(([, passed]) => !passed).map(([key]) => key.replace(/_/g, " "))} />
          <button className="ghost-button mt-3" onClick={dryRunV32} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>Dry run v3.2 shadows</span>
          </button>
        </Panel>
        <Panel title="v3.3 Game Environment Reliability" icon={Activity}>
          <Alert tone="info" text="Shadow-only shared game-state simulation. Production remains player_history_v3." />
          <div className="stat-grid mt-3">
            <Stat label="Paired offers" value={String(v33Validation?.paired_offer_count ?? 0)} compact />
            <Stat label="T-60 rows" value={String(v33Validation?.prospective_t60_count ?? 0)} compact />
            <Stat label="T-60 dates" value={String(v33Validation?.prospective_t60_game_date_count ?? 0)} compact />
            <Stat label="v3 MAE" value={fmtNum(maybeNumber(v33Active.mae), 3)} compact />
            <Stat label="v3.3 MAE" value={fmtNum(maybeNumber(v33Shadow.mae), 3)} compact />
            <Stat label="v3 Brier" value={fmtNum(maybeNumber(v33Active.brier), 3)} compact />
            <Stat label="v3.3 Brier" value={fmtNum(maybeNumber(v33Shadow.brier), 3)} compact />
            <Stat label="Activation" value={v33Validation?.activation_eligible ? "Eligible" : "Shadow only"} compact />
          </div>
          <QualityTable rows={v33Validation?.probability_sources ?? []} labelKey="source" />
          <FactList title="Activation blockers" items={Object.entries(v33Gates).filter(([, passed]) => !passed).map(([key]) => key.replace(/_/g, " "))} />
          <button className="ghost-button mt-3" onClick={dryRunV33} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>Dry run v3.3 shadows</span>
          </button>
        </Panel>
        <Panel title="v3.4 Game Shock Reliability" icon={Activity}>
          <Alert tone="info" text="Shadow-only heavy-tail game environment model. It does not affect production recommendations or pick volume." />
          <div className="stat-grid mt-3">
            <Stat label="Paired offers" value={String(v34Validation?.paired_offer_count ?? 0)} compact />
            <Stat label="T-60 rows" value={String(v34Validation?.prospective_t60_count ?? 0)} compact />
            <Stat label="T-60 dates" value={String(v34Validation?.prospective_t60_game_date_count ?? 0)} compact />
            <Stat label="v3 MAE" value={fmtNum(maybeNumber(v34Active.mae), 3)} compact />
            <Stat label="v3.4 MAE" value={fmtNum(maybeNumber(v34Shadow.mae), 3)} compact />
            <Stat label="v3 Brier" value={fmtNum(maybeNumber(v34Active.brier), 3)} compact />
            <Stat label="v3.4 Brier" value={fmtNum(maybeNumber(v34Shadow.brier), 3)} compact />
            <Stat label="Shock games" value={String(asNumber(gameShockSummary.active_environment_games))} compact />
            <Stat label="Activation" value={v34Validation?.activation_eligible ? "Eligible" : "Shadow only"} compact />
          </div>
          <QualityTable rows={v34Validation?.probability_sources ?? []} labelKey="source" />
          <FactList title="Activation blockers" items={Object.entries(v34Gates).filter(([, passed]) => !passed).map(([key]) => key.replace(/_/g, " "))} />
          <FactList title="Shock notes" items={gameShockReliability?.warnings ?? []} />
          <button className="ghost-button mt-3" onClick={dryRunV34} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>Dry run v3.4 shadows</span>
          </button>
        </Panel>
        <Panel title="v3.5 Rebound Opportunity Reliability" icon={Activity}>
          <Alert tone="info" text="Rebound-only shadow. Production v3, recommendation thresholds, board ordering, and pick volume are unchanged." />
          <div className="stat-grid mt-3">
            <Stat label="Paired rebounds" value={String(v35Validation?.paired_rebound_count ?? 0)} compact />
            <Stat label="T-60 rebounds" value={String(v35Validation?.prospective_t60_count ?? 0)} compact />
            <Stat label="T-60 dates" value={String(v35Validation?.prospective_t60_game_date_count ?? 0)} compact />
            <Stat label="T-60 v3 MAE" value={fmtNum(maybeNumber(v35Active.mae), 3)} compact />
            <Stat label="T-60 v3.5 MAE" value={fmtNum(maybeNumber(v35Shadow.mae), 3)} compact />
            <Stat label="Observed v3 MAE" value={fmtNum(maybeNumber(v35RetrospectiveActive.mae), 3)} compact />
            <Stat label="Observed v3.5 MAE" value={fmtNum(maybeNumber(v35RetrospectiveShadow.mae), 3)} compact />
            <Stat label="Activation" value={v35Validation?.activation_eligible ? "Eligible" : "Shadow only"} compact />
          </div>
          <FactList
            title="MORE / LESS observations"
            items={(v35Validation?.by_side ?? []).map((row) => {
              const active = (row.active_v3 ?? {}) as Record<string, unknown>;
              const shadow = (row.shadow_v3_5 ?? {}) as Record<string, unknown>;
              return `${asText(row.side)}: v3 ${fmtNum(maybeNumber(active.mae), 3)} MAE vs v3.5 ${fmtNum(maybeNumber(shadow.mae), 3)} across ${asNumber(active.count)} rows`;
            })}
          />
          <FactList title="Activation blockers" items={Object.entries(v35Gates).filter(([, passed]) => !passed).map(([key]) => key.replace(/_/g, " "))} />
          <button className="ghost-button mt-3" onClick={dryRunV35} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>Dry run rebound shadows</span>
          </button>
        </Panel>
        <Panel title="Rebound Price Reliability" icon={Database}>
          <Alert tone="info" text="Consensus is an evaluation benchmark only. It does not enter the projected mean or alter live picks." />
          <div className="stat-grid mt-3">
            <Stat label="Rebound rows" value={String(asNumber(reboundPriceSummary.paired_rebound_count))} compact />
            <Stat label="Consensus cover" value={fmtPct(maybeNumber(reboundPriceSummary.consensus_coverage_rate))} compact />
            <Stat label="2+ same-line books" value={String(asNumber(reboundPriceSummary.multiple_same_line_books))} compact />
            <Stat label="Avg books" value={fmtNum(maybeNumber(reboundPriceSummary.average_bookmakers), 1)} compact />
            <Stat label="Line dispersion" value={fmtNum(maybeNumber(reboundPriceSummary.average_line_dispersion), 2)} compact />
            <Stat label="Selected v3 hit" value={fmtPct(maybeNumber(reboundSelectedV3.hit_rate))} compact />
            <Stat label="Consensus v3 hit" value={fmtPct(maybeNumber(reboundConsensusV3.hit_rate))} compact />
            <Stat label="Consensus v3 Brier" value={fmtNum(maybeNumber(reboundConsensusV3.brier), 3)} compact />
          </div>
          <FactList
            title="Selected line vs consensus"
            items={(reboundPriceReliability?.by_selected_consensus_line_gap ?? []).map((row) => `${asText(row.line_gap).replace(/_/g, " ")}: ${asNumber(row.count)} rows`)}
          />
          <FactList title="Recommendation" items={reboundPriceReliability?.recommendation ? [reboundPriceReliability.recommendation] : []} />
          <FactList title="Price notes" items={reboundPriceReliability?.warnings ?? []} />
        </Panel>
        <Panel title="Game Environment Diagnostics" icon={Gauge}>
          <div className="stat-grid">
            <Stat label="Games" value={String(asNumber(environmentSummary.game_count))} compact />
            <Stat label="Cluster rows" value={String(asNumber(environmentSummary.cluster_primary_count))} compact />
            <Stat label="Normal games" value={String(asNumber(environmentSummary.normal_games))} compact />
            <Stat label="Elevated shocks" value={String(asNumber(environmentSummary.elevated_games))} compact />
            <Stat label="Extreme shocks" value={String(asNumber(environmentSummary.extreme_games))} compact />
          </div>
          <QualityTable rows={gameEnvironmentReliability?.segments ?? []} labelKey="classification" />
          <FactList title="Environment notes" items={gameEnvironmentReliability?.warnings ?? []} />
        </Panel>
        <Panel title={`Slate Review · ${slateReview?.game_date ?? "today"}`} icon={Trophy}>
          <div className="stat-grid">
            <Stat label="Selected offers" value={String(slateReview?.selected_offer_count ?? 0)} compact />
            <Stat label="Cluster primary" value={String(slateReview?.cluster_primary_count ?? 0)} compact />
            <Stat label="Correlated excluded" value={String(slateReview?.correlated_offers_excluded ?? 0)} compact />
            <Stat label="v3 hit rate" value={fmtPct(maybeNumber(slateReview?.active_v3.hit_rate))} compact />
            <Stat label="v3 ROI" value={fmtPct(maybeNumber(slateReview?.active_v3.listed_price_roi))} compact />
            <Stat label="v3 MAE" value={fmtNum(maybeNumber(slateReview?.active_v3.mae), 3)} compact />
            <Stat label="v3.2 MAE" value={fmtNum(maybeNumber(slateReview?.shadow_v3_2.mae), 3)} compact />
            <Stat label="v3.3 MAE" value={fmtNum(maybeNumber(slateReview?.shadow_v3_3?.mae), 3)} compact />
            <Stat label="v3.3 cover" value={fmtPct(slateReview?.shadow_v3_3_coverage?.rate)} compact />
            <Stat label="v3.4 MAE" value={fmtNum(maybeNumber(slateReview?.shadow_v3_4?.mae), 3)} compact />
            <Stat label="v3.4 cover" value={fmtPct(slateReview?.shadow_v3_4_coverage?.rate)} compact />
            <Stat label="Minutes misses" value={String(slateReview?.miss_attribution.minutes_driven ?? 0)} compact />
            <Stat label="Game shocks" value={String(slateReview?.miss_attribution.game_environment_shock ?? 0)} compact />
            <Stat label="Shooting misses" value={String(slateReview?.miss_attribution.shooting_variance ?? 0)} compact />
            <Stat label="Opportunity misses" value={String(slateReview?.miss_attribution.opportunity_rate ?? 0)} compact />
          </div>
          <FactList title="Review notes" items={slateReview?.warnings ?? []} />
        </Panel>
        <Panel title="Projection Segments" icon={BarChart3}>
          <QualityTable rows={projectionDiagnostics?.by_model_version ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_market_family ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_minutes_volatility ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_minutes_regime ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_minutes_scenario ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_minutes_error ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_role_position ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_position_source ?? []} labelKey="key" />
          <QualityTable rows={projectionDiagnostics?.by_context_adjustment ?? []} labelKey="key" />
        </Panel>
        <Panel title="Probability Reliability" icon={Activity}>
          <div className="stat-grid">
            <Stat label="Raw Brier" value={fmtNum(projectionDiagnostics?.summary.raw_brier as number | null | undefined, 3)} compact />
            <Stat label="Empirical Brier" value={fmtNum(projectionDiagnostics?.summary.empirical_brier as number | null | undefined, 3)} compact />
            <Stat label="Final Brier" value={fmtNum(projectionDiagnostics?.summary.calibrated_brier as number | null | undefined, 3)} compact />
            <Stat label="Active profiles" value={String(probabilityCalibration?.active_count ?? 0)} compact />
          </div>
          <QualityTable
            rows={(projectionDiagnostics?.probability_reliability ?? []).map((row) => ({
              ...row,
              key: row.bucket,
              graded_count: row.count,
              hit_rate: row.actual_hit_rate,
              average_probability: row.average_calibrated_probability
            }))}
            labelKey="key"
          />
          <div className="button-row mt-3">
            <button className="ghost-button" onClick={() => rebuildProbabilityCalibration(true)} disabled={busy}>Dry run profiles</button>
            <button className="ghost-button" onClick={() => rebuildProbabilityCalibration(false)} disabled={busy}>Rebuild profiles</button>
          </div>
          <FactList title="Profile notes" items={probabilityCalibration?.warnings ?? []} />
        </Panel>
        <Panel title="v2 vs v3" icon={Gauge}>
          <QualityTable
            rows={(modelComparison?.models ?? []).map((row) => ({ ...row, key: row.model_version, graded_count: row.count, hit_rate: row.hit_rate }))}
            labelKey="key"
          />
          <FactList title="Comparison notes" items={modelComparison?.warnings ?? []} />
        </Panel>
        <Panel title="v4 Shadow Validation" icon={Gauge}>
          <Alert
            tone={v4Validation?.activation.eligible ? "info" : "warning"}
            text={v4Validation?.activation.eligible
              ? "Historical gates pass, but prospective activation requirements still apply."
              : "v4 is blocked and remains research-only. v3 continues to drive every production workflow."}
          />
          <div className="stat-grid mt-3">
            <Stat label="Held-out rows" value={String(asNumber(v4Validation?.walk_forward?.prediction_count))} compact />
            <Stat label="Held-out dates" value={String(asNumber(v4Validation?.walk_forward?.heldout_game_date_count))} compact />
            <Stat label="v3 component MAE" value={fmtNum(v4Validation?.walk_forward?.aggregate_component_mae?.v3 ?? null, 3)} compact />
            <Stat label="v4 component MAE" value={fmtNum(v4Validation?.walk_forward?.aggregate_component_mae?.v4 ?? null, 3)} compact />
            <Stat label="v3 minutes MAE" value={fmtNum(v4Validation?.walk_forward?.targets?.minutes?.v3_baseline_mae ?? null, 3)} compact />
            <Stat label="v4 minutes MAE" value={fmtNum(v4Validation?.walk_forward?.targets?.minutes?.v4_mae ?? null, 3)} compact />
            <Stat label="Prospective rows" value={String(asNumber(v4Validation?.prospective.count))} compact />
            <Stat label="Prospective dates" value={String(asNumber(v4Validation?.prospective.game_date_count))} compact />
          </div>
          <FactList title="Activation blockers" items={v4Validation?.activation.blockers ?? ["Train and validate a v4 shadow before considering activation."]} />
          <button className="ghost-button mt-3" onClick={dryRunV4} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>Run local dry validation</span>
          </button>
        </Panel>
        <Panel title="v5 Reliability Rebuild" icon={Gauge}>
          <Alert
            tone="info"
            text="v5 is a cross-fitted, time-safe shadow model. It separates prediction reliability from model-versus-market edge and has no activation endpoint."
          />
          <div className="stat-grid mt-3">
            <Stat label="Eligible T-60" value={String(v5Comparison?.eligible_sample_count ?? 0)} compact />
            <Stat label="Paired shadows" value={String(v5Comparison?.paired_sample_count ?? 0)} compact />
            <Stat label="Shadow cover" value={fmtPct(v5Comparison?.shadow_coverage_rate)} compact />
            <Stat label="T-60 dates" value={String(v5Comparison?.game_date_count ?? 0)} compact />
            <Stat label="v3 MAE" value={fmtNum(v5Active.mae, 3)} compact />
            <Stat label="v5 MAE" value={fmtNum(v5Shadow.mae, 3)} compact />
            <Stat label="v3 Brier" value={fmtNum(v5Active.brier, 3)} compact />
            <Stat label="v5 Brier" value={fmtNum(v5Shadow.brier, 3)} compact />
            <Stat label="Status" value="Shadow only" compact />
          </div>
          <V5ComparisonTable rows={v5Comparison?.by_market_family ?? []} />
          <FactList title="Activation blockers" items={v5Validation?.activation.blockers ?? ["Train v5 and collect prospective T-60 shadows."]} />
          <button className="ghost-button mt-3" onClick={dryRunV5} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>Run time-safe dry validation</span>
          </button>
        </Panel>
        <Panel title="Large Edge Failures" icon={AlertTriangle}>
          <MiniRows rows={projectionDiagnostics?.large_edge_examples ?? []} labelKey="player_name" valueKey="projection_error" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Conviction Evaluation" icon={Star}>
          <div className="stat-grid">
            <Stat label="Candidates" value={String(asNumber(evaluationRun?.coverage_summary.selected_candidates))} compact />
            <Stat label="Ready edges" value={String(asNumber(evaluationRun?.coverage_summary.ready_edges))} compact />
            <Stat label="Clean" value={String(asNumber(evaluationRun?.coverage_summary.clean_candidates))} compact />
            <Stat label="Need review" value={String(asNumber(evaluationRun?.coverage_summary.context_review_candidates))} compact />
            <Stat label="Policy default" value={String(asNumber(evaluationRun?.coverage_summary.policy_default_availability_candidates))} compact />
            <Stat label="Created" value={String(asNumber(evaluationRun?.created_count))} compact />
          </div>
          <div className="button-row mt-3">
            <button className="ghost-button" onClick={() => runConvictionEvaluation(true)} disabled={busy}>
              <Search size={16} />
              <span>Dry-run candidates</span>
            </button>
            <button className="ghost-button" onClick={() => runConvictionEvaluation(false)} disabled={busy}>
              <Bookmark size={16} />
              <span>Watch top 5</span>
            </button>
          </div>
          <MiniRows rows={evaluationRun?.candidates.slice(0, 5) ?? []} labelKey="player_name" valueKey="market_label" />
          <FactList title="Next actions" items={evaluationRun?.next_actions ?? ["Dry-run candidates before watching an evaluation sample."]} />
        </Panel>
        <Panel title="Probability coverage" icon={Gauge}>
          <div className="stat-grid">
            <Stat label="Graded rows" value={String(asNumber(probabilityCoverage?.summary.graded_rows))} compact />
            <Stat label="With probability" value={String(asNumber(probabilityCoverage?.summary.with_probability))} compact />
            <Stat label="Coverage" value={fmtPct(probabilityCoverage?.summary.coverage_rate as number | null | undefined)} compact />
            <Stat label="Missing" value={String(asNumber(probabilityCoverage?.summary.missing_probability))} compact />
          </div>
          <MiniRows rows={probabilityCoverage?.missing_reasons ?? []} labelKey="reason" valueKey="count" />
        </Panel>
        <Panel title="CLV readiness" icon={Activity}>
          <div className="stat-grid">
            <Stat label="Closing snapshots" value={String(asNumber(clvReadiness?.summary.closing_snapshots))} compact />
            <Stat label="Graded overlap" value={`${asNumber(clvReadiness?.summary.graded_with_closing)}/${asNumber(clvReadiness?.summary.graded_results)}`} compact />
            <Stat label="Watch overlap" value={`${asNumber(clvReadiness?.summary.watchlist_with_closing)}/${asNumber(clvReadiness?.summary.watchlist_items)}`} compact />
            <Stat label="Overlap rate" value={fmtPct(clvReadiness?.summary.overlap_rate as number | null | undefined)} compact />
          </div>
          <MiniRows rows={clvReadiness?.missing_reasons ?? []} labelKey="reason" valueKey="count" />
          <FactList title="Next actions" items={clvReadiness?.next_actions ?? []} />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Grading coverage" icon={Database}>
          <div className="stat-grid">
            <Stat label="Eligible" value={String(asNumber(coverageSummary.eligible_for_grading))} compact />
            <Stat label="Graded" value={String(asNumber(coverageSummary.graded))} compact />
            <Stat label="Coverage" value={fmtPct(coverageSummary.coverage_rate as number | null | undefined)} compact />
            <Stat label="Voided" value={String(asNumber(coverageSummary.voided))} compact />
            <Stat label="Settled" value={String(asNumber(coverageSummary.settled))} compact />
            <Stat label="Unreconciled" value={String(asNumber(coverageSummary.unreconciled))} compact />
          </div>
          <MiniRows rows={coverage?.by_reason ?? []} labelKey="reason" valueKey="count" />
        </Panel>
        <Panel title="Reconciliation health" icon={ShieldCheck}>
          <div className="stat-grid">
            <Stat label="Linked" value={String(asNumber(reconciliationSummary.linked_games))} compact />
            <Stat label="Unlinked Odds" value={String(asNumber(reconciliationSummary.unlinked_odds_games))} compact />
            <Stat label="Unlinked ESPN" value={String(asNumber(reconciliationSummary.unlinked_espn_games))} compact />
            <Stat label="Ambiguous" value={String(asNumber(reconciliationSummary.ambiguous_candidates))} compact />
          </div>
          <FactList title="Recommendations" items={reconciliation?.recommendations ?? []} />
        </Panel>
      </section>
      <ReconciliationRepairCard reconciliation={reconciliation} busy={busy} onLink={linkCandidate} onUnlink={unlinkGameLink} />
      <section className="layout-grid">
        <Panel title="Grouped calibration" icon={ShieldCheck}>
          <div className="stat-grid">
            <Stat label="Grouped" value={String(asNumber(groupedPerformance?.grouped_count))} compact />
            <Stat label="Raw rows" value={String(asNumber(groupedPerformance?.raw_duplicate_count))} compact />
            <Stat label="Reduced" value={String(asNumber(groupedPerformance?.duplicate_reduction))} compact />
            <Stat label="Hit rate" value={fmtPct(groupedPerformance?.summary.hit_rate as number | null | undefined)} compact />
            <Stat label="MAE" value={fmtNum(groupedPerformance?.summary.mae as number | null | undefined, 2)} compact />
            <Stat label="Avg conf" value={fmtNum(groupedPerformance?.summary.average_confidence as number | null | undefined, 1)} compact />
          </div>
          <QualityTable rows={groupedPerformance?.by_recommendation ?? []} labelKey="key" />
          <FactList title="Warnings" items={groupedPerformance?.warnings ?? []} />
        </Panel>
        <Panel title="Calibration stability" icon={Gauge}>
          <div className="stat-grid">
            <Stat label="Primary clusters" value={String(asNumber(groupedPerformance?.by_cluster_primary?.find((row) => row.key === "primary")?.count))} compact />
            <Stat label="Secondary clusters" value={String(asNumber(groupedPerformance?.by_cluster_primary?.find((row) => row.key === "secondary")?.count))} compact />
          </div>
          <QualityTable rows={groupedPerformance?.by_calibration_transition ?? []} labelKey="key" />
          <QualityTable rows={groupedPerformance?.by_market_family ?? []} labelKey="key" />
        </Panel>
        <Panel title="Conviction analytics" icon={Star}>
          <div className="stat-grid">
            <Stat label="Snapshots" value={`${asNumber(conviction?.summary.with_conviction)}/${asNumber(conviction?.summary.total_prop_snapshots)}`} compact />
            <Stat label="Coverage" value={fmtPct(conviction?.summary.coverage_rate as number | null | undefined)} compact />
            <Stat label="Avg conviction" value={fmtNum(conviction?.summary.average_conviction as number | null | undefined)} compact />
            <Stat label="Graded cover" value={fmtPct(conviction?.summary.graded_conviction_coverage_rate as number | null | undefined)} compact />
          </div>
          <QualityTable rows={conviction?.by_conviction_label ?? []} labelKey="key" />
          <FactList title="Warnings" items={conviction?.warnings ?? []} />
        </Panel>
        <Panel title="Probability calibration" icon={BarChart3}>
          <QualityTable rows={calibration?.probability_buckets ?? []} labelKey="bucket" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Grouped by calibrated confidence" icon={Gauge}>
          <QualityTable rows={groupedPerformance?.by_calibrated_confidence_bucket ?? []} labelKey="key" />
        </Panel>
        <Panel title="Grouped by cluster" icon={ShieldCheck}>
          <QualityTable rows={groupedPerformance?.by_cluster_primary ?? []} labelKey="key" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Grouped by availability source" icon={AlertTriangle}>
          <QualityTable rows={groupedPerformance?.by_availability_source ?? []} labelKey="key" />
        </Panel>
        <Panel title="Grouped by context status" icon={Sparkles}>
          <QualityTable rows={groupedPerformance?.by_context_status ?? []} labelKey="key" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Conviction buckets" icon={Sparkles}>
          <QualityTable rows={conviction?.by_conviction_bucket ?? []} labelKey="bucket" />
        </Panel>
        <Panel title="Corroboration buckets" icon={ShieldCheck}>
          <QualityTable rows={conviction?.by_corroboration_bucket ?? []} labelKey="bucket" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Data quality labels" icon={Database}>
          <QualityTable rows={conviction?.by_data_quality_label ?? []} labelKey="key" />
        </Panel>
        <Panel title="Availability segments" icon={AlertTriangle}>
          <QualityTable rows={conviction?.by_availability_segment ?? []} labelKey="key" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Confidence calibration" icon={Gauge}>
          <QualityTable rows={calibration?.confidence_buckets ?? []} labelKey="bucket" />
        </Panel>
        <Panel title="Performance by readiness" icon={ShieldCheck}>
          <QualityTable rows={performance?.by_readiness ?? []} labelKey="key" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="Performance by recommendation" icon={Sparkles}>
          <QualityTable rows={performance?.by_recommendation ?? []} labelKey="key" />
        </Panel>
        <Panel title="Performance by market" icon={Database}>
          <QualityTable rows={performance?.by_market_type ?? []} labelKey="key" />
        </Panel>
      </section>
      <section className="layout-grid">
        <Panel title="CLV coverage" icon={Activity}>
          <div className="stat-grid">
            <Stat label="Closing groups" value={String(asNumber(closingSummary.total))} compact />
            <Stat label="Available" value={String(asNumber(closingSummary.available))} compact />
            <Stat label="Coverage" value={fmtPct(closingSummary.coverage_rate as number | null | undefined)} compact />
            <Stat label="Unavailable" value={String(asNumber(closingSummary.unavailable))} compact />
          </div>
          <MiniRows rows={closing?.by_method ?? []} labelKey="selection_method" valueKey="count" />
          <details className="debug-details mt-3">
            <summary>Coverage by market and book</summary>
            <MiniRows rows={closing?.by_market ?? []} labelKey="prop_type" valueKey="available" />
            <MiniRows rows={closing?.by_bookmaker ?? []} labelKey="bookmaker" valueKey="available" />
          </details>
        </Panel>
        <Panel title="Performance by readiness" icon={ShieldCheck}>
          <QualityTable rows={performance?.by_readiness ?? []} labelKey="key" />
        </Panel>
      </section>
    </div>
  );
}

function ActivationImpact({ activation }: { activation: ModelQualityActivation }) {
  return (
    <section className="panel">
      <div className="panel-heading">
        <Sparkles size={18} />
        <h2>Activation result</h2>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Linked games" value={`${asNumber(activation.before.linked_games)} -> ${asNumber(activation.after.linked_games)}`} compact />
        <Stat label="Closing rows" value={`${asNumber(activation.before.closing_snapshots)} -> ${asNumber(activation.after.closing_snapshots)}`} compact />
        <Stat label="Graded" value={`${asNumber(activation.before.graded_results)} -> ${asNumber(activation.after.graded_results)}`} compact />
        <Stat label="CLV available" value={`${asNumber(activation.before.clv_available)} -> ${asNumber(activation.after.clv_available)}`} compact />
      </div>
      {activation.warnings.length > 0 && <FactList title="Warnings" items={activation.warnings} />}
      <FactList title="Next actions" items={activation.next_actions} />
      <details className="debug-details mt-3">
        <summary>Activation steps</summary>
        <pre className="status-json compact-json">{JSON.stringify(activation.steps, null, 2)}</pre>
      </details>
    </section>
  );
}

function ReconciliationRepairCard({
  reconciliation,
  busy,
  onLink,
  onUnlink
}: {
  reconciliation: ReconciliationAudit | null;
  busy: boolean;
  onLink: (oddsGameId: number, candidate: Record<string, unknown>) => Promise<void>;
  onUnlink: (id: number) => Promise<void>;
}) {
  const unlinked = reconciliation?.unlinked_odds_games ?? [];
  const linked = reconciliation?.linked ?? [];
  return (
    <section className="panel">
      <div className="panel-heading">
        <ShieldCheck size={18} />
        <h2>Reconciliation repair</h2>
      </div>
      <div className="layout-grid">
        <div>
          <h3 className="mini-heading">Candidate links</h3>
          <div className="event-list">
            {unlinked.slice(0, 8).map((game) => {
              const candidates = (game.candidates as Array<Record<string, unknown>> | undefined) ?? [];
              const first = candidates[0];
              return (
                <div className="event-row" key={String(game.game_id)}>
                  <strong>{asText(game.away_team)} @ {asText(game.home_team)}</strong>
                  <span>{asText(game.game_date)} · {asNumber(game.prop_count)} props · {asText(game.reason)}</span>
                  {first ? (
                    <p>
                      Suggested: {asText(first.away_team)} @ {asText(first.home_team)} · score {asText(first.candidate_score)} · {asText(first.reason)}
                    </p>
                  ) : (
                    <p>{((game.failure_reasons as string[] | undefined) ?? ["No candidate found."]).join(", ")}</p>
                  )}
                  {candidates.length > 1 && <p>Ambiguous: {candidates.length} candidates. Confirm manually before linking.</p>}
                  {first && (
                    <button className="tiny-button" disabled={busy || Boolean(game.ambiguous)} onClick={() => onLink(Number(game.game_id), first)}>
                      Link suggested
                    </button>
                  )}
                </div>
              );
            })}
            {!unlinked.length && <div className="empty-state">All Odds games are linked or no Odds games exist.</div>}
          </div>
        </div>
        <div>
          <h3 className="mini-heading">Existing links</h3>
          <div className="event-list">
            {linked.slice(0, 8).map((link) => (
              <div className="event-row" key={String(link.id)}>
                <strong>{asText(link.away_team_name)} @ {asText(link.home_team_name)}</strong>
                <span>{asText(link.match_method)} · confidence {asText(link.confidence)}</span>
                <p>Odds #{asText(link.odds_game_id)} to ESPN #{asText(link.espn_game_id)}</p>
                <button className="tiny-button" disabled={busy} onClick={() => onUnlink(Number(link.id))}>
                  Unlink
                </button>
              </div>
            ))}
            {!linked.length && <div className="empty-state">No linked games yet.</div>}
          </div>
        </div>
      </div>
    </section>
  );
}

function ResultsPage() {
  const [data, setData] = useState<ResultsData | null>(null);
  const [grading, setGrading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => api.results().then(setData), []);
  useEffect(() => {
    load();
  }, [load]);
  async function grade() {
    setGrading(true);
    setError(null);
    try {
      await api.gradeFinalGames();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Grading failed");
    } finally {
      setGrading(false);
    }
  }
  if (!data) return <LoadingBlock label="Loading results" />;
  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      <section className="hero-band">
        <div>
          <div className="eyebrow">Grading Coverage</div>
          <h1>Results</h1>
          <p>{data.grading.graded_count ?? 0} graded props tracked across every stored bookmaker offer.</p>
        </div>
        <div className="button-row">
          <Link className="ghost-button" to="/model-quality">
            <Activity size={18} />
            <span>Model Quality</span>
          </Link>
          <button className="primary-button" onClick={grade} disabled={grading}>
            {grading ? <Loader2 className="animate-spin" size={18} /> : <Trophy size={18} />}
            <span>{grading ? "Grading" : "Grade finals"}</span>
          </button>
        </div>
      </section>
      <Alert
        tone="warning"
        text={
          "These numbers are grading coverage, not model evidence. Every bookmaker offer on a market is counted " +
          "separately and older model versions are included, so the same prediction appears several times. " +
          "Model Quality reports the frozen prospective T-60 sample, which is why its graded count is different."
        }
      />
      <section className="metric-grid">
        <Metric title="Graded offers" value={String(data.grading.graded_count ?? 0)} detail="Includes duplicate books" icon={Trophy} />
        <Metric title="Hit rate" value={fmtPct(data.grading.hit_rate)} detail="Coverage only, not skill" icon={ShieldCheck} />
        <Metric title="Avg error" value={fmtNum(data.grading.avg_projection_error)} detail="Absolute projection error" icon={Gauge} />
        <Metric title="Skipped" value={String(data.skipped?.skipped_count ?? 0)} detail="Needs link or player log" icon={Database} />
      </section>
      <div className="layout-grid">
        <Panel title="Hit rate by label" icon={BarChart3}>
          <SummaryRows rows={data.hitRateByLabel.length ? data.hitRateByLabel : data.byLabel} labelKey="label" />
        </Panel>
        <Panel title="Hit rate by market" icon={Database}>
          <SummaryRows rows={data.hitRateByType.length ? data.hitRateByType : data.byMarket} labelKey="prop_type" />
        </Panel>
      </div>
    </div>
  );
}

function SettingsPage() {
  const [data, setData] = useState<Record<string, unknown> | null>(null);
  const [dailyPrep, setDailyPrep] = useState<Record<string, unknown> | null>(null);
  const [matching, setMatching] = useState<MatchingStatus | null>(null);
  const [matchingReview, setMatchingReview] = useState<MatchingReviewQueue | null>(null);
  const [audit, setAudit] = useState<ProjectionAudit | null>(null);
  const [injuries, setInjuries] = useState<InjuryStatusData | null>(null);
  const [availabilityReview, setAvailabilityReview] = useState<AvailabilityReviewQueue | null>(null);
  const [sourceCoverage, setSourceCoverage] = useState<SourceCoverage | null>(null);
  const [sourceValidation, setSourceValidation] = useState<SourceValidation | null>(null);
  const [scheduler, setScheduler] = useState<SchedulerStatus | null>(null);
  const [notifications, setNotifications] = useState<NotificationsData | null>(null);
  const [contextStatus, setContextStatus] = useState<ContextStatus | null>(null);
  const [retention, setRetention] = useState<RetentionPlan | null>(null);
  const [repairPlan, setRepairPlan] = useState<ReadinessRepairPlan | null>(null);
  const [refreshingCurrent, setRefreshingCurrent] = useState(false);
  const [refreshingStats, setRefreshingStats] = useState(false);
  const [refreshingInjuries, setRefreshingInjuries] = useState(false);
  const [probingBovada, setProbingBovada] = useState(false);
  const [refreshResult, setRefreshResult] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    const settings = await api.settings();
    setData(settings);

    // Render core settings immediately, then prioritize lightweight operational controls.
    const quickDiagnostics = await Promise.allSettled([
      api.matchingStatus().then(setMatching),
      api.matchingReviewQueue().then(setMatchingReview),
      api.injuriesStatus().then(setInjuries),
      api.injuriesReviewQueue().then(setAvailabilityReview),
      api.sourceCoverage().then(setSourceCoverage),
      api.sourceValidation().then(setSourceValidation),
      api.schedulerStatus().then(setScheduler),
      api.notifications().then(setNotifications),
      api.contextStatus().then(setContextStatus),
      api.retentionPlan().then(setRetention)
    ]);
    const heavyDiagnostics = await Promise.allSettled([
      api.dailyPrep().then(setDailyPrep),
      api.projectionAudit().then(setAudit),
      api.readinessRepairPlan().then(setRepairPlan)
    ]);
    if ([...quickDiagnostics, ...heavyDiagnostics].some((result) => result.status === "rejected")) {
      setError("Some Settings diagnostics could not be loaded. Core controls remain available.");
    }
  }, []);
  useEffect(() => {
    load().catch((err) => setError(err.message));
  }, [load]);
  async function refreshStats() {
    setRefreshingStats(true);
    setError(null);
    try {
      setRefreshResult(await api.refreshStats(45));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Stats refresh failed");
    } finally {
      setRefreshingStats(false);
    }
  }
  async function refreshCurrentBoard(payload: OddsRefreshPayload = { market_mode: "core" }) {
    setRefreshingCurrent(true);
    setError(null);
    try {
      let finalPayload = payload;
      if (!payload.dry_run) {
        const estimate = await api.estimateOddsRefresh(payload);
        const confirmed = window.confirm(
          `Run ${String(payload.market_mode ?? "core").replace(/_/g, " ")} refresh? Estimated cost: ${estimate.estimated_total_credits} credits across ${estimate.event_count} games. Known remaining: ${estimate.latest_requests_remaining ?? "unknown"}.`
        );
        if (!confirmed) return;
        finalPayload = { ...payload, confirm_spend_quota: true };
      }
      setRefreshResult(await api.refreshCurrentBoard(finalPayload));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Current-board refresh failed");
    } finally {
      setRefreshingCurrent(false);
    }
  }
  async function refreshInjuries() {
    setRefreshingInjuries(true);
    setError(null);
    try {
      setRefreshResult(await api.refreshInjuries());
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Injury refresh failed");
    } finally {
      setRefreshingInjuries(false);
    }
  }
  async function refreshContext(includeAi = false, includeHermes = false) {
    setRefreshingCurrent(true);
    setError(null);
    try {
      setRefreshResult(await api.preGameContextRefresh({ include_ai: includeAi, include_hermes: includeHermes, dry_run: false, refresh_injury_report: false }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Context refresh failed");
    } finally {
      setRefreshingCurrent(false);
    }
  }
  async function runPrepAction(payload: Record<string, boolean | string | number | null | undefined | string[]>) {
    setRefreshingCurrent(true);
    setError(null);
    try {
      setRefreshResult(await api.runDailyPrep(payload));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Daily prep action failed");
    } finally {
      setRefreshingCurrent(false);
    }
  }
  async function runReadinessRepair(payload: { dry_run?: boolean; actions?: string[]; watch_ready_edges?: boolean }) {
    setRefreshingCurrent(true);
    setError(null);
    try {
      setRefreshResult(await api.runReadinessRepair(payload));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Readiness repair failed");
    } finally {
      setRefreshingCurrent(false);
    }
  }
  async function probeBovada(payload: { dry_run?: boolean; max_events?: number; store_raw?: boolean }) {
    setProbingBovada(true);
    setError(null);
    try {
      setRefreshResult(await api.probeBovada({ sport: "wnba", ...payload }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Bovada probe failed");
    } finally {
      setProbingBovada(false);
    }
  }
  async function activateBovadaFallback(dryRun = false) {
    setProbingBovada(true);
    setError(null);
    try {
      if (!dryRun && !window.confirm("Activate the latest Bovada run as an experimental provisional board? It will not enter trusted grading or model learning.")) return;
      setRefreshResult(await api.activateBovadaBoardFallback({
        dry_run: dryRun,
        confirm_experimental: !dryRun
      }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Bovada fallback activation failed");
    } finally {
      setProbingBovada(false);
    }
  }
  async function deactivateBovadaFallback() {
    if (!window.confirm("Return the board to the latest successful trusted Odds API sync?")) return;
    setProbingBovada(true);
    setError(null);
    try {
      setRefreshResult(await api.deactivateBovadaBoardFallback());
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Bovada fallback deactivation failed");
    } finally {
      setProbingBovada(false);
    }
  }
  async function captureSource(cadenceSlot: string, dryRun = false) {
    setProbingBovada(true);
    setError(null);
    try {
      setRefreshResult(await api.sourceCapture({
        cadence_slot: cadenceSlot,
        dry_run: dryRun,
        max_events: 6,
        store_raw: !dryRun,
        run_bovada: true
      }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Source capture failed");
    } finally {
      setProbingBovada(false);
    }
  }
  async function runSchedulerJob(jobName: string, dryRun = false) {
    setRefreshingCurrent(true);
    setError(null);
    try {
      const paidOddsJob = ["trusted_major_board_refresh", "trusted_game_context_refresh", "trusted_watchlist_refresh", "secondary_markets_refresh"].includes(jobName);
      if (!dryRun && paidOddsJob && !window.confirm("This manual operation can spend Odds API credits. Run it now?")) return;
      setRefreshResult(await api.runSchedulerJob(jobName, { dry_run: dryRun, confirm_spend_quota: !dryRun && paidOddsJob }));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Scheduler job failed");
    } finally {
      setRefreshingCurrent(false);
    }
  }
  async function readNotification(id: number) {
    await api.markNotificationRead(id);
    await load();
  }
  async function dismissNotification(id: number) {
    await api.dismissNotification(id);
    await load();
  }
  async function readAllNotifications() {
    await api.markAllNotificationsRead();
    await load();
  }
  if (!data) return <LoadingBlock label="Checking settings" />;
  const coverage = (data.coverage as Record<string, Record<string, unknown>> | undefined) ?? (audit?.coverage as Record<string, Record<string, unknown>> | undefined);
  const readiness = (data.currentBoardReadiness as Record<string, unknown> | undefined) ?? {};
  const quality = (data.modelQuality as Record<string, unknown> | undefined) ?? (dailyPrep?.model_quality as Record<string, unknown> | undefined);
  const hermes = (data.hermes as HermesStatus | undefined) ?? null;
  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      <DailyPrepCard
        data={dailyPrep}
        busy={refreshingCurrent}
        onRefresh={() => refreshCurrentBoard({ market_mode: "core" })}
        onVerify={() => runPrepAction({ verify_safe_identities: true })}
        onRepairTeams={() => runPrepAction({ repair_teams: true })}
        onInfer={() => runPrepAction({ infer_availability: true })}
        onWatchReady={() => runPrepAction({ watch_ready_edges: true })}
      />
      <FixReadyEdgesCard
        plan={repairPlan ?? (dailyPrep?.repair_plan as ReadinessRepairPlan | undefined) ?? null}
        busy={refreshingCurrent}
        onDryRun={() => runReadinessRepair({ dry_run: true })}
        onVerify={() => runReadinessRepair({ dry_run: false, actions: ["verify_safe_identities", "recompute_readiness"] })}
        onRepairTeams={() => runReadinessRepair({ dry_run: false, actions: ["repair_current_board_teams", "recompute_readiness"] })}
        onInfer={() => runReadinessRepair({ dry_run: false, actions: ["infer_availability", "recompute_readiness"] })}
        onWatchReady={() => runReadinessRepair({ dry_run: false, actions: ["watch_ready_edges"], watch_ready_edges: true })}
      />
      <PreGameContextCard
        latestRun={contextStatus?.latestRun ?? null}
        result={(refreshResult?.status_counts ? refreshResult : null) as PreGameContextResult | null}
        busy={refreshingCurrent}
        onRefresh={() => refreshContext(false)}
        onAiRefresh={() => refreshContext(true)}
        onHermesRefresh={() => refreshContext(false, true)}
        hermesStatus={hermes}
      />
      <HermesStatusCard hermes={hermes} />
      <CurrentBoardReadiness
        coverage={coverage}
        nextRepairAction={asText(readiness.nextRepairAction, "Refresh current board and review readiness warnings.")}
        onRefresh={() => refreshCurrentBoard({ market_mode: "core" })}
        onRepairTeams={() => runPrepAction({ repair_teams: true })}
        refreshing={refreshingCurrent}
      />
      <OddsRefreshModeCard
        data={dailyPrep}
        busy={refreshingCurrent}
        onRefresh={(payload) => refreshCurrentBoard(payload)}
      />
      <section className="metric-grid">
        <Metric title="Matched" value={String(matching?.matched_players ?? "-")} detail={`${matching?.unmatched_players ?? "-"} unmatched players`} icon={ShieldCheck} />
        <Metric title="Low conf" value={String(matching?.low_confidence_matches ?? "-")} detail={`${matching?.manual_overrides ?? 0} manual overrides`} icon={Activity} />
        <Metric title="Latest props" value={String(audit?.total_latest_props ?? "-")} detail={`${(audit?.player_history_v1 ?? 0) + (audit?.player_history_v2 ?? 0) + (audit?.player_history_v3 ?? 0)} player-history`} icon={Gauge} />
        <Metric title="Injuries" value={String(injuries?.playersCovered ?? "-")} detail={`${injuries?.staleOrMissingCount ?? "-"} stale or missing`} icon={AlertTriangle} />
      </section>
      {coverage && <CoverageSection coverage={coverage} />}
      {quality && <ModelQualityReadiness quality={quality} />}
      {sourceCoverage && (
        <SourceCoverageSection
          coverage={sourceCoverage}
          boardSource={(data.boardSource as BoardSourceState | undefined) ?? null}
          busy={probingBovada}
          onDryRun={() => probeBovada({ dry_run: true, max_events: 6, store_raw: false })}
          onProbe={() => probeBovada({ dry_run: false, max_events: 6, store_raw: true })}
          onFallbackDryRun={() => activateBovadaFallback(true)}
          onActivateFallback={() => activateBovadaFallback(false)}
          onDeactivateFallback={deactivateBovadaFallback}
        />
      )}
      {sourceValidation && (
        <SourceValidationSection
          validation={sourceValidation}
          busy={probingBovada}
          onCapture={(slot) => captureSource(slot, false)}
          onDryRun={() => captureSource("manual", true)}
        />
      )}
      {scheduler && (
        <SchedulerAutomationSection
          scheduler={scheduler}
          busy={refreshingCurrent}
          onRunJob={runSchedulerJob}
          notifications={notifications}
          retention={retention}
          onReadNotification={readNotification}
          onDismissNotification={dismissNotification}
          onReadAllNotifications={readAllNotifications}
        />
      )}
      <BlockerSummaryCard blockers={(dailyPrep?.blockers as BlockerSummary | undefined) ?? (audit?.blockers as BlockerSummary | undefined)} />
      {matching && <IdentityMatchingSection matching={matching} reviewQueue={matchingReview} onChanged={load} />}
      {injuries && (
        <AvailabilitySection
          injuries={injuries}
          reviewQueue={availabilityReview}
          onChanged={load}
          onRefresh={refreshInjuries}
          refreshing={refreshingInjuries}
        />
      )}
      <section className="panel">
        <div className="panel-heading">
          <Settings size={18} />
          <h2>Operations</h2>
          <button className="ghost-button ml-auto" onClick={() => refreshCurrentBoard({ market_mode: "core" })} disabled={refreshingCurrent}>
            {refreshingCurrent ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>{refreshingCurrent ? "Checking" : "Refresh board + readiness"}</span>
          </button>
          <button className="ghost-button" onClick={refreshStats} disabled={refreshingStats}>
            {refreshingStats ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>{refreshingStats ? "Refreshing" : "Refresh ESPN stats"}</span>
          </button>
          <button className="ghost-button" onClick={refreshInjuries} disabled={refreshingInjuries}>
            {refreshingInjuries ? <Loader2 className="animate-spin" size={16} /> : <AlertTriangle size={16} />}
            <span>{refreshingInjuries ? "Refreshing" : "Refresh injuries"}</span>
          </button>
        </div>
        <details className="debug-details">
          <summary>Debug payloads</summary>
          <pre className="status-json compact-json">{JSON.stringify({ settings: data, audit }, null, 2)}</pre>
        </details>
      </section>
      {refreshResult && (
        <section className="panel">
          <div className="panel-heading">
            <Database size={18} />
            <h2>Last operation</h2>
          </div>
          <ReadinessImpact impact={refreshResult.readiness_impact as Record<string, unknown> | undefined} />
          <details className="debug-details" open>
            <summary>Operation response</summary>
            <pre className="status-json">{JSON.stringify(refreshResult, null, 2)}</pre>
          </details>
        </section>
      )}
    </div>
  );
}

function CurrentBoardReadiness({
  coverage,
  nextRepairAction,
  onRefresh,
  onRepairTeams,
  refreshing
}: {
  coverage: Record<string, Record<string, unknown>> | undefined;
  nextRepairAction: string;
  onRefresh: () => Promise<void>;
  onRepairTeams: () => Promise<void>;
  refreshing: boolean;
}) {
  const sync = coverage?.sync ?? {};
  const readiness = coverage?.readiness ?? {};
  const identity = coverage?.identity ?? {};
  const availability = coverage?.availability ?? {};
  const game = coverage?.gameEnvironment ?? {};
  return (
    <section className="panel readiness-panel">
      <div className="panel-heading">
        <Gauge size={18} />
        <h2>Current board readiness</h2>
        <button className="primary-button ml-auto" onClick={onRefresh} disabled={refreshing}>
          {refreshing ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
          <span>{refreshing ? "Refreshing" : "Refresh current board + check readiness"}</span>
        </button>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Actionable" value={`${asNumber(readiness.actionable_markets)}/${asNumber(identity.total_markets)}`} compact />
        <Stat label="Needs review" value={String(asNumber(readiness.needs_review_markets))} compact />
        <Stat label="Limited" value={String(asNumber(readiness.limited_markets))} compact />
        <Stat label="Sync tagged" value={`${asNumber(sync.props_with_sync_run_id)}/${asNumber(sync.latest_props)}`} compact />
        <Stat label="Availability gaps" value={String(asNumber(availability.unknown_or_missing_markets) + asNumber(availability.stale_markets))} compact />
        <Stat label="Game context gaps" value={String(asNumber(game.missing_spread_or_total_markets))} compact />
      </div>
      <div className="note">{nextRepairAction}</div>
      <div className="button-row mt-3">
        <button className="ghost-button" onClick={onRepairTeams} disabled={refreshing}>
          <ShieldCheck size={16} />
          <span>Repair current-board teams</span>
        </button>
      </div>
      {Boolean(sync.legacy_fallback_active) && <Alert tone="warning" text="Latest board is using legacy timestamp fallback because current rows are not sync-run tagged." />}
    </section>
  );
}

function OddsRefreshModeCard({
  data,
  busy,
  onRefresh
}: {
  data: Record<string, unknown> | null;
  busy: boolean;
  onRefresh: (payload: OddsRefreshPayload) => Promise<void>;
}) {
  const odds = (data?.odds as Record<string, unknown> | undefined) ?? {};
  const estimates = (odds.estimates as Record<string, OddsRefreshEstimate> | undefined) ?? {};
  const core = estimates.core;
  const coreProps = estimates.core_props_only;
  const major = estimates.major;
  const all = estimates.all;
  const watchlist = estimates.watchlist_only;
  const secondary = estimates.secondary_only;
  const context = estimates.game_context_only;
  async function run(payload: OddsRefreshPayload, confirmAll = false) {
    if (confirmAll && !window.confirm("All Markets can spend significantly more Odds API quota. Continue to the final cost confirmation?")) return;
    await onRefresh(payload);
  }
  return (
    <section className="panel readiness-panel">
      <div className="panel-heading">
        <Database size={18} />
        <h2>Manual odds refresh</h2>
        <span className="status-chip">No background refreshes</span>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Default mode" value={asText(odds.default_market_mode, "core")} compact />
        <Stat label="Last mode" value={asText(odds.last_market_mode, "-")} compact />
        <Stat label="Quota left" value={asText((odds.quota as Record<string, unknown> | undefined)?.remaining, "-")} compact />
        <Stat label="Last estimate" value={asText(odds.last_estimated_credits, "-")} compact />
        <Stat label="Last actual" value={asText((odds.last_sync as Record<string, unknown> | undefined)?.actual_credits, "-")} compact />
        <Stat label="Untracked gap" value={asText((odds.last_sync as Record<string, unknown> | undefined)?.untracked_quota_gap, "0")} compact />
        <Stat label="Core est." value={core ? String(core.estimated_total_credits) : "-"} compact />
        <Stat label="All est." value={all ? String(all.estimated_total_credits) : "-"} compact />
      </div>
      <div className="button-row">
        <button className="primary-button" onClick={() => run({ market_mode: "core" })} disabled={busy}>
          <RefreshCcw size={16} />
          <span>Core + Context</span>
        </button>
        <button className="ghost-button" onClick={() => run({ market_mode: "core_props_only" })} disabled={busy}>
          <RefreshCcw size={16} />
          <span>Core Props Only</span>
        </button>
        <button className="ghost-button" onClick={() => run({ market_mode: "major" })} disabled={busy}>
          <ListFilter size={16} />
          <span>Major + Context</span>
        </button>
        <button className="ghost-button" onClick={() => run({ market_mode: "game_context_only" })} disabled={busy}>
          <Gauge size={16} />
          <span>Game Context Only</span>
        </button>
        <button className="ghost-button" onClick={() => run({ market_mode: "watchlist_only" })} disabled={busy || Boolean(watchlist?.no_op)}>
          <Bookmark size={16} />
          <span>Watchlist Markets</span>
        </button>
        <button className="ghost-button" onClick={() => run({ market_mode: "secondary_only" })} disabled={busy}>
          <ListFilter size={16} />
          <span>Secondary Markets</span>
        </button>
        <button className="ghost-button danger-text" onClick={() => run({ market_mode: "all", force: true }, true)} disabled={busy}>
          <AlertTriangle size={16} />
          <span>All Markets</span>
        </button>
        <button className="ghost-button" onClick={() => run({ market_mode: "core", dry_run: true })} disabled={busy}>
          <Search size={16} />
          <span>Dry Run / Estimate</span>
        </button>
      </div>
      <div className="note">
        Core uses {core?.player_markets.length ?? 4} player markets plus spreads/totals. Core Props Only skips game context; Major adds combo and fantasy markets.
        {asText(odds.include_h2h_default) === "true" ? " H2H is included by default." : " H2H is skipped by default."}
      </div>
      {all?.warnings?.length ? <Alert tone="warning" text={`All mode warning: ${all.warnings[0]}`} /> : null}
      {watchlist?.no_op_reason ? <div className="note">Watchlist-only: {watchlist.no_op_reason}</div> : null}
      <details className="debug-details">
        <summary>Refresh estimates</summary>
        <div className="mini-table-wrap">
          <table className="mini-table settings-table">
            <thead>
              <tr>
                <th>Mode</th>
                <th>Events</th>
                <th>Markets/event</th>
                <th>Estimate</th>
                <th>Safe</th>
              </tr>
            </thead>
            <tbody>
              {[
                ["core", core],
                ["core_props_only", coreProps],
                ["major", major],
                ["game_context_only", context],
                ["watchlist_only", watchlist],
                ["secondary_only", secondary],
                ["all", all]
              ].map(([mode, estimate]) => {
                const row = estimate as OddsRefreshEstimate | undefined;
                return (
                  <tr key={String(mode)}>
                    <td>{String(mode)}</td>
                    <td>{row?.event_count ?? "-"}</td>
                    <td>{row ? row.player_markets.length + row.game_markets.length : "-"}</td>
                    <td>{row?.estimated_total_credits ?? "-"}</td>
                    <td>{row?.quota_safe ? "Yes" : "Warn"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}

function FixReadyEdgesCard({
  plan,
  grouped,
  busy,
  onDryRun,
  onVerify,
  onRepairTeams,
  onInfer,
  onWatchReady
}: {
  plan: ReadinessRepairPlan | null;
  grouped?: GroupedDashboardData | null;
  busy: boolean;
  onDryRun: () => Promise<void>;
  onVerify: () => Promise<void>;
  onRepairTeams: () => Promise<void>;
  onInfer: () => Promise<void>;
  onWatchReady: () => Promise<void>;
}) {
  const blockers = plan?.blockers ?? [];
  const topBlocker = blockers[0];
  const next = plan?.recommended_next_action;
  const readyEdges = asNumber(plan?.ready_edges_count ?? grouped?.ready_edges?.length);
  const reviewEdges = asNumber(plan?.edges_needing_review_count ?? grouped?.edges_needing_review?.length);
  const safeIdentities = asNumber(plan?.matching?.safe_to_verify);
  const missingTeams = asNumber(blockers.find((row) => row.reason === "missing_team")?.players);
  const inferredAvailable = asNumber((plan?.availability?.inference_decision_summary as Record<string, unknown> | undefined)?.inferred_available);
  return (
    <section className="panel readiness-panel fix-ready-card">
      <div className="panel-heading">
        <Sparkles size={18} />
        <h2>Fix ready edges</h2>
        {readyEdges > 0 && <span className="status-chip ml-auto">{readyEdges} ready</span>}
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Ready edges" value={String(readyEdges)} compact />
        <Stat label="Need review" value={String(reviewEdges)} compact />
        <Stat label="Safe IDs" value={String(safeIdentities)} compact />
        <Stat label="Missing teams" value={String(missingTeams)} compact />
        <Stat label="Safe availability" value={String(inferredAvailable)} compact />
        <Stat label="Blockers" value={String(blockers.length)} compact />
      </div>
      {topBlocker ? (
        <div className="readiness-callout">
          <strong>{readyEdges ? `${readyEdges} ready edges available` : "No ready edges yet"}</strong>
          <span>
            {readyEdges
              ? `Remaining blocker: ${topBlocker.label} (${topBlocker.markets} markets, ${topBlocker.players} players).`
              : `Top blocker: ${topBlocker.label} (${topBlocker.markets} markets, ${topBlocker.players} players).`}
          </span>
        </div>
      ) : (
        <div className="readiness-callout">
          <strong>{readyEdges ? "Ready edges are available" : "No major blockers found"}</strong>
          <span>{readyEdges ? "Save ready edges to the watchlist when you are ready to track movement." : "Wait for stronger model edges or refresh current board data."}</span>
        </div>
      )}
      <div className="button-row">
        <button className="ghost-button" onClick={onDryRun} disabled={busy}>
          <Search size={16} />
          <span>Dry Run Repair</span>
        </button>
        <button className="ghost-button" onClick={onVerify} disabled={busy || !safeIdentities}>
          <ShieldCheck size={16} />
          <span>Fix Safe Identities</span>
        </button>
        <button className="ghost-button" onClick={onRepairTeams} disabled={busy || !missingTeams}>
          <ShieldCheck size={16} />
          <span>Repair Teams</span>
        </button>
        <button className="ghost-button" onClick={onInfer} disabled={busy || !inferredAvailable}>
          <AlertTriangle size={16} />
          <span>Infer Availability</span>
        </button>
        <a className="ghost-button" href="/settings#availability-review">
          <ListFilter size={16} />
          <span>Open Availability Checklist</span>
        </a>
        {readyEdges > 0 && (
          <button className="primary-button" onClick={onWatchReady} disabled={busy}>
            <Bookmark size={16} />
            <span>Watch Ready Edges</span>
          </button>
        )}
      </div>
      <div className="note">{next?.description ?? next?.label ?? "Load the current board to see readiness repair actions."}</div>
      {blockers.length > 0 && (
        <div className="blocker-grid compact-blockers">
          {blockers.slice(0, 4).map((blocker) => (
            <div className="blocker-item" key={blocker.reason}>
              <div>
                <strong>{blocker.label}</strong>
                <span>{blocker.safe_to_repair ? "Safe action available" : blocker.next_action}</span>
              </div>
              <b>{blocker.markets}</b>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function DailyPrepCard({
  data,
  busy,
  onRefresh,
  onVerify,
  onRepairTeams,
  onInfer,
  onWatchReady
}: {
  data: Record<string, unknown> | null;
  busy: boolean;
  onRefresh: () => Promise<void>;
  onVerify: () => Promise<void>;
  onRepairTeams: () => Promise<void>;
  onInfer: () => Promise<void>;
  onWatchReady: () => Promise<void>;
}) {
  const identity = (data?.identity as Record<string, unknown> | undefined) ?? {};
  const availability = (data?.availability as Record<string, unknown> | undefined) ?? {};
  const readiness = (data?.readiness as Record<string, unknown> | undefined) ?? {};
  const sync = (data?.sync as Record<string, unknown> | undefined) ?? {};
  const game = (data?.game_context as Record<string, unknown> | undefined) ?? {};
  const watchlist = (data?.watchlist as Record<string, unknown> | undefined) ?? {};
  // Without data every stat renders as 0, which reads as "nothing to prepare" and
  // contradicts the current-board panel directly below it.
  if (!data) {
    return (
      <section className="panel readiness-panel">
        <div className="panel-heading">
          <Sparkles size={18} />
          <h2>Today's board prep</h2>
        </div>
        <div className="empty-state">Daily prep status has not loaded yet.</div>
      </section>
    );
  }
  return (
    <section className="panel readiness-panel">
      <div className="panel-heading">
        <Sparkles size={18} />
        <h2>Today's board prep</h2>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Sync tagged" value={`${asNumber(sync.props_with_sync_run_id)}/${asNumber(sync.latest_props)}`} compact />
        <Stat label="Safe IDs" value={String(asNumber(identity.safe_verify_count))} compact />
        <Stat label="Availability review" value={String(asNumber(availability.review_count))} compact />
        <Stat label="Game gaps" value={String(asNumber(game.missing_spread_or_total_markets))} compact />
        <Stat label="Ready edges" value={String(asNumber(readiness.ready_edge_count))} compact />
        <Stat label="Watchlist" value={String(asNumber(watchlist.active))} compact />
      </div>
      <div className="button-row">
        <button className="primary-button" onClick={onRefresh} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
          <span>Refresh + check readiness</span>
        </button>
        <button className="ghost-button" onClick={onVerify} disabled={busy || !asNumber(identity.safe_verify_count)}>
          <ShieldCheck size={16} />
          <span>Verify safe identities</span>
        </button>
        <button className="ghost-button" onClick={onRepairTeams} disabled={busy}>
          <ShieldCheck size={16} />
          <span>Repair teams</span>
        </button>
        <button className="ghost-button" onClick={onInfer} disabled={busy}>
          <AlertTriangle size={16} />
          <span>Infer availability</span>
        </button>
        <a className="ghost-button" href="#availability-review">
          <ListFilter size={16} />
          <span>Open availability review</span>
        </a>
        <button className="ghost-button" onClick={onWatchReady} disabled={busy || !asNumber(readiness.ready_edge_count)}>
          <Bookmark size={16} />
          <span>Watch ready edges</span>
        </button>
      </div>
      <div className="note">{asText(data?.recommended_next_action, "Refresh current board and review readiness warnings.")}</div>
    </section>
  );
}

function CoverageSection({ coverage }: { coverage: Record<string, Record<string, unknown>> }) {
  const identity = coverage.identity ?? {};
  const availability = coverage.availability ?? {};
  const game = coverage.gameEnvironment ?? {};
  const sync = coverage.sync ?? {};
  return (
    <section className="panel">
      <div className="panel-heading">
        <Gauge size={18} />
        <h2>Model readiness</h2>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="High identity" value={`${asNumber(identity.high_confidence_markets)}/${asNumber(identity.total_markets)}`} compact />
        <Stat label="Low identity" value={String(asNumber(identity.low_confidence_markets))} compact />
        <Stat label="Known status" value={`${asNumber(availability.known_status_markets)}/${asNumber(identity.total_markets)}`} compact />
        <Stat label="Policy default" value={String(asNumber(availability.policy_default_markets))} compact />
        <Stat label="Stale status" value={String(asNumber(availability.stale_markets))} compact />
        <Stat label="Spread/total missing" value={String(asNumber(game.missing_spread_or_total_markets))} compact />
        <Stat label="Sync tagged" value={`${asNumber(sync.props_with_sync_run_id)}/${asNumber(sync.latest_props)}`} compact />
      </div>
      {asNumber(availability.policy_default_markets) > 0 && (
        <div className="note">
          Availability policy is {asText(availability.availability_default_policy)}; policy-default players are assumed available unless explicitly listed.
        </div>
      )}
      {Boolean(sync.legacy_fallback_active) && <div className="note">Latest board is using legacy timestamp fallback because current rows are not sync-run tagged.</div>}
    </section>
  );
}

function ModelQualityReadiness({ quality }: { quality: Record<string, unknown> }) {
  const grading = (quality.grading_coverage as Record<string, unknown> | undefined) ?? {};
  const closing = (quality.closing_lines as Record<string, unknown> | undefined) ?? {};
  const reconciliation = (quality.reconciliation as Record<string, unknown> | undefined) ?? {};
  const performance = (quality.performance as Record<string, unknown> | undefined) ?? {};
  return (
    <section className="panel">
      <div className="panel-heading">
        <Activity size={18} />
        <h2>Model Quality readiness</h2>
        <Link className="ghost-button ml-auto" to="/model-quality">
          <BarChart3 size={16} />
          <span>Open analytics</span>
        </Link>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Grading coverage" value={fmtPct(grading.coverage_rate as number | null | undefined)} compact />
        <Stat label="Graded" value={String(asNumber(grading.graded))} compact />
        <Stat label="Closing coverage" value={fmtPct(closing.coverage_rate as number | null | undefined)} compact />
        <Stat label="Linked games" value={String(asNumber(reconciliation.linked_games))} compact />
        <Stat label="Hit rate" value={fmtPct(performance.hit_rate as number | null | undefined)} compact />
        <Stat label="CLV cover" value={String(asNumber(performance.clv_available_count))} compact />
      </div>
      <div className="note">{asText(quality.next_action, "Grade finished games and compute closing-line proxies after refreshes.")}</div>
    </section>
  );
}

function SourceCoverageSection({
  coverage,
  boardSource,
  busy,
  onDryRun,
  onProbe,
  onFallbackDryRun,
  onActivateFallback,
  onDeactivateFallback
}: {
  coverage: SourceCoverage;
  boardSource: BoardSourceState | null;
  busy: boolean;
  onDryRun: () => Promise<void>;
  onProbe: () => Promise<void>;
  onFallbackDryRun: () => Promise<void>;
  onActivateFallback: () => Promise<void>;
  onDeactivateFallback: () => Promise<void>;
}) {
  const bovada = coverage.sources.find((source) => asText(source.source) === "bovada_experimental") ?? {};
  const sevenDay = (bovada.seven_day as Record<string, unknown> | undefined) ?? {};
  const overlap = coverage.overlap ?? {};
  const enabled = bovada.enabled !== false;
  return (
    <section className="panel">
      <div className="panel-heading">
        <Database size={18} />
        <h2>Odds sources</h2>
        <button className="ghost-button ml-auto" onClick={onDryRun} disabled={busy || !enabled}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <Search size={16} />}
          <span>Bovada dry run</span>
        </button>
        <button
          className="ghost-button"
          onClick={() => {
            if (window.confirm("Run an experimental Bovada public-source probe? It writes only supplemental rows.")) void onProbe();
          }}
          disabled={busy || !enabled}
        >
          <RefreshCcw size={16} />
          <span>Probe Bovada</span>
        </button>
      </div>
      <div className="button-row source-fallback-actions">
        <button className="ghost-button" onClick={onFallbackDryRun} disabled={busy || !enabled}>
          <Search size={16} />
          <span>Preview fallback</span>
        </button>
        {boardSource?.provisional ? (
          <button className="ghost-button" onClick={onDeactivateFallback} disabled={busy}>
            <ShieldCheck size={16} />
            <span>Return to trusted board</span>
          </button>
        ) : (
          <button className="primary-button" onClick={onActivateFallback} disabled={busy || !enabled}>
            <AlertTriangle size={16} />
            <span>Activate provisional board</span>
          </button>
        )}
      </div>
      {boardSource?.provisional ? (
        <Alert
          tone="warning"
          text={`Active board: ${boardSource.label}. Experimental lines are excluded from trusted grading and model learning${boardSource.expires_at ? ` and expire ${fmtDate(boardSource.expires_at)}` : ""}.`}
        />
      ) : null}
      <div className="stat-grid readiness-grid">
        <Stat label="Bovada events" value={asText(bovada.events, "0")} compact />
        <Stat label="Prop events" value={asText(bovada.events_with_player_props, "0")} compact />
        <Stat label="Supp offers" value={asText(bovada.offers, "0")} compact />
        <Stat label="Matched players" value={asText(bovada.matched_players, "0")} compact />
        <Stat label="Trusted overlap" value={asText(overlap.offer_overlap, "0")} compact />
        <Stat label="7d probes" value={asText(sevenDay.probes, "0")} compact />
      </div>
      <div className="mini-table-wrap">
        <table className="mini-table settings-table">
          <thead>
            <tr>
              <th>Source</th>
              <th>Trust</th>
              <th>Enabled</th>
              <th>Events</th>
              <th>Markets</th>
              <th>Offers</th>
            </tr>
          </thead>
          <tbody>
            {coverage.sources.map((source) => (
              <tr key={asText(source.source)}>
                <td>{asText(source.source)}</td>
                <td>{asText(source.trusted_level)}</td>
                <td>{source.enabled === false ? "No" : "Yes"}</td>
                <td>{asText(source.events, "0")}</td>
                <td>{asText(source.markets, "0")}</td>
                <td>{asText(source.offers, "0")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="note">
        Bovada is experimental. Supplemental rows stay isolated unless the owner explicitly activates a provisional fallback board; fallback rows never enter trusted grading or model learning.
        {enabled ? " Preview before activation and return to the trusted board at any time." : " Set EXPERIMENTAL_BOVADA_ENABLED=true to enable probes."}
      </div>
      {Array.isArray(bovada.warnings) && bovada.warnings.length ? <Alert tone="warning" text={asText(bovada.warnings[0])} /> : null}
      {Array.isArray(bovada.offers_by_market) && bovada.offers_by_market.length ? (
        <details className="debug-details">
          <summary>Bovada market coverage</summary>
          <div className="mini-table-wrap">
            <table className="mini-table settings-table">
              <thead>
                <tr>
                  <th>Market</th>
                  <th>Offers</th>
                </tr>
              </thead>
              <tbody>
                {(bovada.offers_by_market as Array<Record<string, unknown>>).map((row) => (
                  <tr key={asText(row.prop_type)}>
                    <td>{asText(row.prop_type)}</td>
                    <td>{asText(row.offers, "0")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
    </section>
  );
}

function SourceValidationSection({
  validation,
  busy,
  onCapture,
  onDryRun
}: {
  validation: SourceValidation;
  busy: boolean;
  onCapture: (slot: string) => Promise<void>;
  onDryRun: () => Promise<void>;
}) {
  const summary = validation.summary ?? {};
  const snapshots = validation.history?.snapshots ?? [];
  const recommendation = asText(summary.recommendation, "not_enough_coverage").replace(/_/g, " ");
  return (
    <section className="panel">
      <div className="panel-heading">
        <Activity size={18} />
        <h2>Source validation</h2>
        <button className="ghost-button ml-auto" onClick={onDryRun} disabled={busy}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <Search size={16} />}
          <span>Dry-run capture</span>
        </button>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="7d captures" value={asText(summary.captures, "0")} compact />
        <Stat label="Prop events" value={`${asText(summary.prop_events_found, "0")}/${asText(summary.events_found, "0")}`} compact />
        <Stat label="Offers parsed" value={asText(summary.offers_found, "0")} compact />
        <Stat label="Trusted overlap" value={asText(summary.offer_overlap, "0")} compact />
        <Stat label="Matched players" value={fmtPct(asNumber(summary.matched_player_rate))} compact />
        <Stat label="Recommendation" value={recommendation} compact />
      </div>
      <div className="button-row">
        <button className="ghost-button" onClick={() => onCapture("morning")} disabled={busy}>Morning</button>
        <button className="ghost-button" onClick={() => onCapture("midday")} disabled={busy}>Midday</button>
        <button className="ghost-button" onClick={() => onCapture("pre_tip")} disabled={busy}>Pre-tip</button>
        <button className="ghost-button" onClick={() => onCapture("final_pre_tip")} disabled={busy}>Final pre-tip</button>
      </div>
      <div className="note">
        {validation.next_actions?.[0] ?? "Run 3-5 captures per game day before making source decisions."}
      </div>
      <div className="mini-table-wrap">
        <table className="mini-table settings-table">
          <thead>
            <tr>
              <th>Time</th>
              <th>Slot</th>
              <th>Mode</th>
              <th>Events</th>
              <th>Prop events</th>
              <th>Offers</th>
              <th>Overlap</th>
              <th>Warnings</th>
            </tr>
          </thead>
          <tbody>
            {snapshots.slice(0, 10).map((row) => (
              <tr key={asText(row.id)}>
                <td>{fmtDate(row.created_at as string | undefined)}</td>
                <td>{asText(row.cadence_slot)}</td>
                <td>{row.dry_run ? "Dry" : "Live"}</td>
                <td>{asText(row.events_found, "0")}</td>
                <td>{asText(row.prop_events_found, "0")}</td>
                <td>{asText(row.offers_found, "0")}</td>
                <td>{asText(row.offer_overlap, "0")}</td>
                <td>{Array.isArray(row.warnings) ? row.warnings.length : 0}</td>
              </tr>
            ))}
            {!snapshots.length && (
              <tr>
                <td colSpan={8}>No live capture snapshots yet.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function SchedulerAutomationSection({
  scheduler,
  busy,
  onRunJob,
  notifications,
  retention,
  onReadNotification,
  onDismissNotification,
  onReadAllNotifications
}: {
  scheduler: SchedulerStatus;
  busy: boolean;
  onRunJob: (jobName: string, dryRun?: boolean) => Promise<void>;
  notifications: NotificationsData | null;
  retention: RetentionPlan | null;
  onReadNotification: (id: number) => Promise<void>;
  onDismissNotification: (id: number) => Promise<void>;
  onReadAllNotifications: () => Promise<void>;
}) {
  const storageCounts = (scheduler.storage?.counts as Record<string, unknown> | undefined) ?? {};
  const sourceSummary = (scheduler.source_validation?.summary as Record<string, unknown> | undefined) ?? {};
  const retentionRows = retention?.candidates ?? [];
  return (
    <section className="panel automation-panel">
      <div className="panel-heading">
        <History size={18} />
        <h2>Manual Operations</h2>
        <span className="status-chip">Background scheduling removed</span>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Mode" value={asText(scheduler.mode, "manual only").replace(/_/g, " ")} compact />
        <Stat label="Timezone" value={asText(scheduler.timezone, "America/Chicago")} compact />
        <Stat label="Quota left" value={asText(scheduler.quota?.requests_remaining, "-")} compact />
        <Stat label="Recent runs" value={String(scheduler.recent_runs?.length ?? 0)} compact />
        <Stat label="Source captures" value={asText(sourceSummary.captures, "0")} compact />
        <Stat label="Operations" value={String(scheduler.jobs.length)} compact />
      </div>
      <div className="note">
        Nothing runs on startup or on a timer. Use Dry to inspect a plan, or Run for one explicit operation. Paid Odds operations require a separate confirmation.
      </div>
      {scheduler.warnings?.length ? <Alert tone="warning" text={scheduler.warnings[0]} /> : null}
      <div className="layout-grid">
        <div className="subpanel">
          <div className="panel-heading compact-heading">
            <h3>Notification history</h3>
            <span className="status-chip">{notifications?.unread_count ?? 0} unread</span>
            <button className="ghost-button ml-auto" onClick={onReadAllNotifications} disabled={!notifications?.unread_count}>
              Mark all read
            </button>
          </div>
          <div className="notification-list">
            {(notifications?.notifications ?? []).slice(0, 6).map((item) => (
              <div className={`notification-item notification-${item.level}`} key={item.id}>
                <div>
                  <strong>{item.title}</strong>
                  <span>{item.category} · {fmtDate(item.created_at)}</span>
                  <p>{item.message}</p>
                </div>
                <div className="button-row table-actions">
                  {!item.read && <button className="ghost-button" onClick={() => onReadNotification(item.id)}>Read</button>}
                  <button className="ghost-button" onClick={() => onDismissNotification(item.id)}>Dismiss</button>
                </div>
              </div>
            ))}
            {!(notifications?.notifications ?? []).length && <div className="empty-state">No retained notifications.</div>}
          </div>
        </div>
        <div className="subpanel">
          <h3>Retention dry run</h3>
          <div className="stat-grid readiness-grid">
            <Stat label="DB size" value={`${fmtNum(Number(retention?.db_size_bytes ?? scheduler.storage?.db_size_bytes ?? 0) / 1024 / 1024, 2)} MB`} compact />
            <Stat label="Candidate rows" value={String(retentionRows.reduce((sum, row) => sum + asNumber(row.rows_older_than_cutoff), 0))} compact />
          </div>
          <div className="mini-table-wrap">
            <table className="mini-table settings-table">
              <thead>
                <tr>
                  <th>Table</th>
                  <th>Rows</th>
                  <th>Cutoff</th>
                </tr>
              </thead>
              <tbody>
                {retentionRows.map((row) => (
                  <tr key={asText(row.table)}>
                    <td>{asText(row.table)}</td>
                    <td>{asText(row.rows_older_than_cutoff, "0")}</td>
                    <td>{fmtDate(row.cutoff as string | undefined)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="note">Reporting only. No rows are deleted automatically.</div>
        </div>
      </div>
      <div className="mini-table-wrap">
        <table className="mini-table settings-table">
          <thead>
            <tr>
              <th>Operation</th>
              <th>Last</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {scheduler.jobs.map((job) => (
              <tr key={job.job_name}>
                <td>
                  <strong>{job.label}</strong>
                  <span>{job.description}</span>
                </td>
                <td>{job.last_status ? `${job.last_status} ${fmtDate(job.last_run_at)}` : "-"}</td>
                <td>
                  <div className="button-row table-actions">
                    <button className="ghost-button" onClick={() => onRunJob(job.job_name, true)} disabled={busy}>
                      Dry
                    </button>
                    <button
                      className="ghost-button"
                      onClick={() => {
                        if (window.confirm(`Run ${job.label} now?`)) void onRunJob(job.job_name, false);
                      }}
                      disabled={busy}
                    >
                      Run
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="layout-grid">
        <div className="subpanel">
          <h3>Storage</h3>
          <div className="stat-grid readiness-grid">
            <Stat label="Props" value={asText(storageCounts.player_prop_snapshots, "0")} compact />
            <Stat label="Supp offers" value={asText(storageCounts.supplemental_prop_offers, "0")} compact />
            <Stat label="Raw rows" value={asText(storageCounts.raw_api_responses, "0")} compact />
            <Stat label="Captures" value={asText(storageCounts.source_coverage_snapshots, "0")} compact />
            <Stat label="Closing" value={asText(storageCounts.closing_line_snapshots, "0")} compact />
            <Stat label="Job runs" value={asText(storageCounts.scheduler_job_runs, "0")} compact />
          </div>
          <div className="note">DB size: {fmtNum(Number(scheduler.storage?.db_size_bytes ?? 0) / 1024 / 1024, 2)} MB. Storage is reported here; cleanup is never automatic.</div>
        </div>
      </div>
      <details className="debug-details">
        <summary>Legacy automation and manual operation history</summary>
        <div className="mini-table-wrap">
          <table className="mini-table settings-table">
            <thead>
              <tr>
                <th>Time</th>
                  <th>Operation</th>
                <th>Trigger</th>
                <th>Status</th>
                <th>Dry</th>
                <th>External</th>
                <th>DB</th>
                <th>Skipped</th>
                <th>Warnings</th>
                <th>Quota left</th>
              </tr>
            </thead>
            <tbody>
              {scheduler.recent_runs.slice(0, 12).map((run) => (
                <tr key={run.id}>
                  <td>{fmtDate(run.started_at)}</td>
                  <td>{run.job_name}</td>
                  <td>{run.trigger_type}</td>
                  <td>{run.status}</td>
                  <td>{run.dry_run ? "Yes" : "No"}</td>
                  <td>{run.summary?.external_calls_attempted ? "Yes" : "No"}</td>
                  <td>{run.summary?.db_mutations_performed ? "Yes" : "No"}</td>
                  <td>{Array.isArray(run.summary?.skipped_jobs) ? run.summary.skipped_jobs.length : 0}</td>
                  <td>{run.warnings?.length ?? 0}</td>
                  <td>{run.quota_remaining ?? "-"}</td>
                </tr>
              ))}
              {!scheduler.recent_runs.length && (
                <tr>
                  <td colSpan={10}>No operation runs recorded yet.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  );
}

function ReadinessImpact({ impact }: { impact?: Record<string, unknown> }) {
  if (!impact) return null;
  const before = (impact.before as Record<string, unknown> | undefined) ?? {};
  const after = (impact.after as Record<string, unknown> | undefined) ?? {};
  const newlyReady = (impact.newly_ready_markets as Array<Record<string, unknown>> | undefined) ?? [];
  const blockers = (impact.remaining_blockers as Array<Record<string, unknown>> | undefined) ?? [];
  return (
    <div className="impact-box">
      <div className="stat-grid readiness-grid">
        <Stat label="Ready before" value={String(asNumber(before.ready_edges))} compact />
        <Stat label="Ready after" value={String(asNumber(after.ready_edges))} compact />
        <Stat label="Newly ready" value={String(newlyReady.length)} compact />
        <Stat label="Unknown after" value={String(asNumber(after.availability_unknown))} compact />
      </div>
      {newlyReady.length > 0 && (
        <div className="note">New ready markets: {newlyReady.slice(0, 3).map((market) => asText(market.player_name)).join(", ")}</div>
      )}
      {blockers.length > 0 && (
        <div className="note">Remaining blocker: {asText(blockers[0].reason)} ({asNumber(blockers[0].count)} markets)</div>
      )}
    </div>
  );
}

function BlockerSummaryCard({ blockers }: { blockers?: BlockerSummary | null }) {
  const reasons = blockers?.reasons ?? [];
  if (!blockers || !reasons.length) return null;
  return (
    <section className="panel blocker-panel">
      <div className="panel-heading">
        <AlertTriangle size={18} />
        <h2>Why edges are blocked</h2>
      </div>
      <div className="blocker-grid">
        {reasons.slice(0, 6).map((reason) => (
          <div className="blocker-item" key={reason.reason}>
            <div>
              <strong>{reason.label}</strong>
              <span>{reason.players} players</span>
            </div>
            <b>{reason.markets}</b>
          </div>
        ))}
      </div>
      <div className="note">{blockers.next_action}</div>
    </section>
  );
}

function IdentityMatchingSection({
  matching,
  reviewQueue,
  onChanged
}: {
  matching: MatchingStatus;
  reviewQueue: MatchingReviewQueue | null;
  onChanged: () => Promise<void>;
}) {
  const [selected, setSelected] = useState<Record<string, unknown> | null>(null);
  const [query, setQuery] = useState("");
  const [team, setTeam] = useState("");
  const [notes, setNotes] = useState("");
  const [candidates, setCandidates] = useState<MatchingCandidate[]>([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [impact, setImpact] = useState<Record<string, unknown> | undefined>();
  const rows: Array<Record<string, unknown>> = [
    ...((reviewQueue?.rows ?? []).map((row) => ({ ...row, status: row.status ?? "review" }))),
    ...((matching.manual_override_rows ?? []).map((row) => ({ ...row, status: "manual" })))
  ].slice(0, 80);

  function choose(row: Record<string, unknown>) {
    setSelected(row);
    setQuery(asText(row.prop_player_name ?? row.player_name ?? row.current_prop_player_name, ""));
    setTeam(asText(row.prop_team ?? row.prop_team_name, ""));
    setNotes(asText(row.notes, ""));
    setCandidates([]);
    setMessage(null);
  }

  async function searchCandidates() {
    setBusy(true);
    setMessage(null);
    try {
      const result = await api.matchingCandidates(query, team);
      setCandidates(result.candidates);
      if (!result.candidates.length) setMessage("No candidates found.");
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Candidate search failed");
    } finally {
      setBusy(false);
    }
  }

  async function saveOverride(candidate: MatchingCandidate) {
    if (!selected) return;
    setBusy(true);
    setMessage(null);
    const payload = {
      prop_player_id: Number(selected.prop_player_id ?? selected.player_id),
      prop_player_name: asText(selected.prop_player_name ?? selected.player_name ?? selected.current_prop_player_name, ""),
      prop_team_name: team || null,
      stats_source_id: candidate.stats_source_id ?? candidate.latest_source_player_id,
      stats_player_id: candidate.stats_player_id,
      stats_player_name: candidate.stats_player_name,
      verified_by: "settings",
      notes
    };
    try {
      if (selected.status === "manual" && selected.id) {
        await api.updateMatchingOverride(Number(selected.id), payload);
      } else {
        await api.createMatchingOverride(payload);
      }
      setMessage("Override saved.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Override save failed");
    } finally {
      setBusy(false);
    }
  }

  async function verifyRow(row: Record<string, unknown>) {
    const propPlayerId = Number(row.prop_player_id ?? row.player_id);
    if (!propPlayerId) return;
    setBusy(true);
    setMessage(null);
    try {
      await api.verifyMatchingReview(propPlayerId);
      setMessage("Identity verified.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Verification failed");
    } finally {
      setBusy(false);
    }
  }

  async function verifySafeRows() {
    const safeCount = asNumber(reviewQueue?.summary?.safe_to_verify);
    if (!safeCount) return;
    if (!window.confirm(`Verify all ${safeCount} safe identity matches? Unsafe rows will be skipped.`)) return;
    setBusy(true);
    setMessage(null);
    try {
      const result = await api.verifySafeMatchingReviews();
      setImpact(result.readiness_impact as Record<string, unknown> | undefined);
      setMessage(`Verified ${asNumber(result.verified_count)} identities. ${asNumber(result.skipped_count)} skipped.`);
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Bulk verification failed");
    } finally {
      setBusy(false);
    }
  }

  async function removeOverride(row: Record<string, unknown>) {
    if (!row.id) return;
    setBusy(true);
    setMessage(null);
    try {
      await api.deleteMatchingOverride(Number(row.id));
      setSelected(null);
      setMessage("Override removed.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Override delete failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <div className="panel-heading">
        <ShieldCheck size={18} />
        <h2>Identity matching</h2>
        <button className="ghost-button ml-auto" onClick={verifySafeRows} disabled={busy || !asNumber(reviewQueue?.summary?.safe_to_verify)}>
          {busy ? <Loader2 className="animate-spin" size={16} /> : <ShieldCheck size={16} />}
          <span>Verify safe identities</span>
        </button>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Players" value={String(matching.total_prop_players ?? 0)} compact />
        <Stat label="High" value={String(matching.high_confidence_matches ?? 0)} compact />
        <Stat label="Low" value={String(matching.low_confidence_matches ?? 0)} compact />
        <Stat label="Safe verify" value={String(reviewQueue?.summary?.safe_to_verify ?? 0)} compact />
        <Stat label="Manual" value={String(matching.manual_overrides ?? 0)} compact />
      </div>
      <ReadinessImpact impact={impact} />
      <div className="settings-grid">
        <div className="mini-table-wrap">
          <table className="mini-table settings-table">
            <thead>
              <tr>
                <th>Prop player</th>
                <th>Current match</th>
                <th>Method</th>
                <th>Conf</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr key={`${row.status}-${asText(row.id ?? row.player_id)}-${index}`}>
                  <td>
                    <strong>{asText(row.prop_player_name ?? row.player_name ?? row.current_prop_player_name)}</strong>
                    <span>{asText(row.prop_team ?? row.prop_team_name ?? row.matchup_hint, "")}</span>
                  </td>
                  <td>{asText((row.current_match as Record<string, unknown> | undefined)?.stats_player_name ?? row.matched_player_name ?? row.matched_to ?? row.current_stats_player_name)}</td>
                  <td>{asText((row.current_match as Record<string, unknown> | undefined)?.match_method ?? row.match_method ?? row.reason ?? row.status)}</td>
                  <td>
                    {row.match_confidence === undefined
                      ? fmtNum(asNumber((row.current_match as Record<string, unknown> | undefined)?.match_confidence ?? row.confidence), 2)
                      : fmtNum(Number(row.match_confidence), 2)}
                  </td>
                  <td>
                    {Boolean(row.can_verify) && <button className="tiny-button" onClick={() => verifyRow(row)} disabled={busy}>Verify</button>}
                    <button className="tiny-button" onClick={() => choose(row)}>{row.status === "manual" ? "Edit" : "Fix"}</button>
                    {row.status === "manual" && <button className="tiny-button" onClick={() => removeOverride(row)}>Remove</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && <div className="empty-state">No identity rows need review.</div>}
        </div>
        <div className="settings-form">
          <h3>{selected ? "Override selected player" : "Select a row to override"}</h3>
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search ESPN player" />
          <input value={team} onChange={(event) => setTeam(event.target.value)} placeholder="Team filter" />
          <textarea value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Notes" />
          <button className="ghost-button" onClick={searchCandidates} disabled={!selected || busy}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <Search size={16} />}
            <span>Find candidates</span>
          </button>
          {message && <div className="form-message">{message}</div>}
          <div className="candidate-list">
            {candidates.map((candidate) => (
              <button key={candidate.stats_player_id} className="candidate-row" onClick={() => saveOverride(candidate)} disabled={busy}>
                <strong>{candidate.stats_player_name}</strong>
                <span>{candidate.team_name ?? "Team unknown"} · {candidate.logs_sample_size} logs · {candidate.stats_source_id ?? candidate.latest_source_player_id}</span>
              </button>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}

function AvailabilitySection({
  injuries,
  reviewQueue,
  onChanged,
  onRefresh,
  refreshing
}: {
  injuries: InjuryStatusData;
  reviewQueue: AvailabilityReviewQueue | null;
  onChanged: () => Promise<void>;
  onRefresh: () => Promise<void>;
  refreshing: boolean;
}) {
  const [form, setForm] = useState({ player_name: "", team_name: "", status: "questionable", injury_description: "", note: "", expires_at: "" });
  const [selectedRows, setSelectedRows] = useState<Set<number>>(new Set());
  const [bulkNote, setBulkNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const reviewRows = reviewQueue?.rows ?? [];
  const reportCoverage = ((injuries.latestReport?.coverage as Record<string, unknown> | undefined) ?? reviewQueue?.coverage ?? {}) as Record<string, unknown>;
  const parserStatus = asText(injuries.latestReport?.parser_status, "missing");
  const reviewGroups = useMemo(() => {
    const groups = new Map<string, { matchup: string; team: string; rows: Array<Record<string, unknown>> }>();
    for (const row of reviewRows) {
      const matchup = asText(row.matchup ?? row.matchup_hint, "Matchup unknown");
      const team = asText(row.team ?? row.team_name, "Team unknown");
      const key = `${matchup}__${team}`;
      if (!groups.has(key)) groups.set(key, { matchup, team, rows: [] });
      groups.get(key)?.rows.push(row);
    }
    return [...groups.values()].sort((a, b) => a.matchup.localeCompare(b.matchup) || a.team.localeCompare(b.team));
  }, [reviewRows]);

  async function saveStatus() {
    setBusy(true);
    setMessage(null);
    try {
      await api.createManualInjury({
        player_name: form.player_name,
        team_name: form.team_name || null,
        status: form.status,
        injury_description: form.injury_description || null,
        note: form.note || null,
        expires_at: form.expires_at || null,
        status_scope: "game_day"
      });
      setForm({ player_name: "", team_name: "", status: "questionable", injury_description: "", note: "", expires_at: "" });
      setMessage("Manual status saved.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Status save failed");
    } finally {
      setBusy(false);
    }
  }

  async function expireStatus(id: number) {
    setBusy(true);
    setMessage(null);
    try {
      await api.expireInjuryStatus(id);
      setMessage("Status expired.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Expire failed");
    } finally {
      setBusy(false);
    }
  }

  async function markAvailable(row: Record<string, unknown>) {
    setBusy(true);
    setMessage(null);
    try {
      await api.updateInjuryStatus(Number(row.id), { status: "available", injury_description: null, note: "Marked available in Settings" });
      setMessage("Status updated.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Update failed");
    } finally {
      setBusy(false);
    }
  }

  async function quickStatus(row: Record<string, unknown>, status: string) {
    if (status === "available" && !window.confirm("Mark this player available for today? This writes a manual game-day status that expires automatically.")) return;
    setBusy(true);
    setMessage(null);
    try {
      await api.createManualInjury({
        player_name: asText(row.player_name),
        team_name: asText(row.team_name, "") || null,
        status,
        game_id: Number(row.game_id) || null,
        note: `Marked ${status} from current-board availability review`,
        status_scope: "game_day"
      });
      setMessage("Manual status saved.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Status save failed");
    } finally {
      setBusy(false);
    }
  }

  async function bulkStatus(status: string) {
    await bulkStatusForIds([...selectedRows], status);
  }

  async function bulkStatusForIds(propPlayerIds: number[], status: string) {
    if (!propPlayerIds.length) return;
    if (status === "available" && !window.confirm("Mark selected players available for today? This writes manual game-day statuses that expire automatically.")) return;
    setBusy(true);
    setMessage(null);
    try {
      const result = await api.markAvailabilitySelected({
        prop_player_ids: propPlayerIds,
        status,
        note: bulkNote || `Marked ${status} from bulk availability review`,
        status_scope: "game_day"
      });
      setSelectedRows(new Set());
      setMessage(`Updated ${asNumber(result.updated_count)} statuses. ${asNumber(result.skipped_count)} skipped.`);
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Bulk status update failed");
    } finally {
      setBusy(false);
    }
  }

  async function clearSelected() {
    await clearIds([...selectedRows]);
  }

  async function clearIds(propPlayerIds: number[]) {
    if (!propPlayerIds.length) return;
    setBusy(true);
    setMessage(null);
    try {
      const result = await api.clearAvailabilitySelected({ prop_player_ids: propPlayerIds });
      setSelectedRows(new Set());
      setMessage(`Cleared ${asNumber(result.cleared_count)} statuses. ${asNumber(result.skipped_count)} skipped.`);
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Bulk clear failed");
    } finally {
      setBusy(false);
    }
  }

  function setRowsSelected(rows: Array<Record<string, unknown>>, selected: boolean) {
    setSelectedRows((current) => {
      const next = new Set(current);
      for (const row of rows) {
        const id = Number(row.prop_player_id);
        if (!id) continue;
        if (selected) next.add(id);
        else next.delete(id);
      }
      return next;
    });
  }

  return (
    <section className="panel" id="availability-review">
      <div className="panel-heading">
        <AlertTriangle size={18} />
        <h2>Availability / injury status</h2>
        <button className="ghost-button ml-auto" onClick={onRefresh} disabled={refreshing}>
          {refreshing ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
          <span>{refreshing ? "Refreshing" : "Refresh report"}</span>
        </button>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Feed health" value={asText(injuries.health, "unknown").replace(/_/g, " ")} compact />
        <Stat label="Source" value={asText(injuries.source, "-")} compact />
        <Stat label="Covered" value={String(injuries.playersCovered ?? 0)} compact />
        <Stat label="Entries parsed" value={String(injuries.entriesParsed ?? "-")} compact />
        <Stat label="Manual" value={String(injuries.manualStatuses ?? 0)} compact />
        <Stat label="Review queue" value={String(reviewQueue?.summary?.needs_review ?? 0)} compact />
        <Stat label="Fresh" value={String(injuries.freshStatusCount ?? injuries.freshnessSummary?.fresh ?? 0)} compact />
        <Stat label="Unmatched" value={String(injuries.unmatched?.length ?? 0)} compact />
      </div>
      {/* A feed that returns nothing must never read as a healthy one. */}
      {(injuries.warnings ?? []).map((warning) => (
        <Alert key={warning} tone={injuries.health === "failing" || injuries.health === "never_run" ? "danger" : "warning"} text={warning} />
      ))}
      {injuries.unmatched?.length ? (
        <div className="note">
          Skipped without creating players:{" "}
          {injuries.unmatched.map((row) => asText(row.player_name, "unknown")).join(", ")}.
        </div>
      ) : null}
      {injuries.source !== "espn" && parserStatus === "unsafe_shape" && (
        <Alert tone="warning" text="Official injury page was fetched, but no player statuses passed roster and report-shape validation. Policy-default or explicit manual statuses remain visible." />
      )}
      {/* Report-shape coverage is specific to the scraped official report. Under a
          structured feed it is always zero and reads as missing coverage. */}
      {injuries.source !== "espn" && (
        <div className="note">
          Latest report coverage: {(reportCoverage.teams_covered as unknown[] | undefined)?.length ?? 0} teams, {(reportCoverage.games_covered as unknown[] | undefined)?.length ?? 0} games.
          Parser {fmtNum(Number(reportCoverage.parser_confidence ?? 0), 2)}, coverage {fmtNum(Number(reportCoverage.coverage_confidence ?? 0), 2)}.
        </div>
      )}
      <div className="settings-grid">
        <div className="settings-form">
          <h3>Add manual status</h3>
          <input value={form.player_name} onChange={(event) => setForm({ ...form, player_name: event.target.value })} placeholder="Player name" />
          <input value={form.team_name} onChange={(event) => setForm({ ...form, team_name: event.target.value })} placeholder="Team" />
          <select value={form.status} onChange={(event) => setForm({ ...form, status: event.target.value })}>
            {["available", "probable", "questionable", "doubtful", "out", "inactive", "unknown"].map((status) => (
              <option key={status} value={status}>{status}</option>
            ))}
          </select>
          <input value={form.injury_description} onChange={(event) => setForm({ ...form, injury_description: event.target.value })} placeholder="Injury / reason" />
          <input value={form.expires_at} onChange={(event) => setForm({ ...form, expires_at: event.target.value })} placeholder="Expires at ISO, optional" />
          <textarea value={form.note} onChange={(event) => setForm({ ...form, note: event.target.value })} placeholder="Note" />
          <button className="primary-button" onClick={saveStatus} disabled={busy || !form.player_name || !form.status}>
            {busy ? <Loader2 className="animate-spin" size={16} /> : <AlertTriangle size={16} />}
            <span>Save status</span>
          </button>
          {message && <div className="form-message">{message}</div>}
        </div>
        <div className="mini-table-wrap">
          <h3>Game-day availability checklist</h3>
          <div className="button-row mb-3">
            <button className="tiny-button" onClick={() => bulkStatus("available")} disabled={busy || !selectedRows.size}>Mark selected available today</button>
            <button className="tiny-button" onClick={() => bulkStatus("questionable")} disabled={busy || !selectedRows.size}>Questionable</button>
            <button className="tiny-button" onClick={() => bulkStatus("doubtful")} disabled={busy || !selectedRows.size}>Doubtful</button>
            <button className="tiny-button" onClick={() => bulkStatus("out")} disabled={busy || !selectedRows.size}>Out</button>
            <button className="tiny-button" onClick={clearSelected} disabled={busy || !selectedRows.size}>Clear selected</button>
          </div>
          <input value={bulkNote} onChange={(event) => setBulkNote(event.target.value)} placeholder="Bulk note, optional" />
          {reviewGroups.map((group) => {
            const allSelected = group.rows.every((row) => selectedRows.has(Number(row.prop_player_id)));
            return (
              <div className="checklist-group" key={`${group.matchup}-${group.team}`}>
                <div className="checklist-heading">
                  <div>
                    <strong>{group.matchup}</strong>
                    <span>{group.team} · {group.rows.length} players</span>
                  </div>
                  <div className="button-row">
                    <button className="tiny-button" onClick={() => setRowsSelected(group.rows, !allSelected)}>
                      {allSelected ? "Unselect team" : "Select team"}
                    </button>
                    <button
                      className="tiny-button"
                      onClick={() => bulkStatusForIds(group.rows.map((row) => Number(row.prop_player_id)).filter(Boolean), "available")}
                      disabled={busy}
                    >
                      Team available today
                    </button>
                  </div>
                </div>
                <table className="mini-table settings-table">
                  <thead>
                    <tr>
                      <th>Select</th>
                      <th>Player</th>
                      <th>Status</th>
                      <th>Inference</th>
                      <th>Markets</th>
                      <th>Quick actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {group.rows.map((row, index) => {
                      const availability = (row.availability as Record<string, unknown> | undefined) ?? {};
                      return (
                        <tr key={`${row.prop_player_id}-${index}`}>
                          <td>
                            <input
                              type="checkbox"
                              checked={selectedRows.has(Number(row.prop_player_id))}
                              onChange={() => {
                                setSelectedRows((current) => {
                                  const next = new Set(current);
                                  const id = Number(row.prop_player_id);
                                  if (next.has(id)) next.delete(id);
                                  else next.add(id);
                                  return next;
                                });
                              }}
                            />
                          </td>
                          <td>
                            <strong>{asText(row.player_name)}</strong>
                            <span>{asText(row.team ?? row.team_name, "")}</span>
                          </td>
                          <td>
                            {asText(availability.player_status)} · {asText(availability.freshness_status)}
                            <span>{asText(row.status_source ?? availability.source, "")}</span>
                          </td>
                          <td>
                            {asText(row.inference_result, "skipped")}
                            <span>{asText(row.skip_reason ?? row.skip_details, "")}</span>
                          </td>
                          <td>{asText(row.markets_affected)}</td>
                          <td>
                            {["available", "questionable", "doubtful", "out"].map((status) => (
                              <button key={status} className="tiny-button" onClick={() => quickStatus(row, status)} disabled={busy}>{status}</button>
                            ))}
                            <button className="tiny-button" onClick={() => clearIds([Number(row.prop_player_id)])} disabled={busy}>Clear</button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            );
          })}
          {!reviewGroups.length && <div className="empty-state">No current-board availability rows need review.</div>}
          <h3>Stored statuses</h3>
          <table className="mini-table settings-table">
            <thead>
              <tr>
                <th>Player</th>
                <th>Status</th>
                <th>Fresh</th>
                <th>Expires</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {(injuries.currentStatuses ?? []).slice(0, 80).map((row) => (
                <tr key={row.id}>
                  <td>
                    <strong>{row.player_name ?? row.source_player_name}</strong>
                    <span>{row.team_name ?? ""}</span>
                  </td>
                  <td>{row.status}</td>
                  <td>{row.freshness_status}</td>
                  <td>{row.expires_at ? fmtDate(row.expires_at) : "-"}</td>
                  <td>
                    <button className="tiny-button" onClick={() => markAvailable(row as unknown as Record<string, unknown>)} disabled={busy}>Available</button>
                    <button className="tiny-button" onClick={() => expireStatus(row.id)} disabled={busy}>Expire</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!(injuries.currentStatuses ?? []).length && <div className="empty-state">No statuses stored yet.</div>}
        </div>
      </div>
    </section>
  );
}

function SummaryRows({ rows, labelKey }: { rows: Array<Record<string, unknown>>; labelKey: string }) {
  if (!rows.length) return <div className="empty-state">No rows yet.</div>;
  return (
    <div className="summary-rows">
      {rows.map((row) => {
        // A null hit rate means the rows were tracked but never graded. Rendering the
        // raw count here reads as a percentage, so say what the number actually is.
        const ungraded = row.hit_rate === undefined || row.hit_rate === null;
        return (
          <div className="summary-row" key={String(row[labelKey])}>
            <span>{String(row[labelKey])}</span>
            <strong>
              {ungraded ? `${String(row.total ?? 0)} tracked, not graded` : fmtPct(Number(row.hit_rate))}
            </strong>
          </div>
        );
      })}
    </div>
  );
}

function MiniRows({ rows, labelKey, valueKey }: { rows: Array<Record<string, unknown>>; labelKey: string; valueKey: string }) {
  if (!rows.length) return <div className="empty-state">No rows yet.</div>;
  return (
    <div className="summary-rows mt-3">
      {rows.slice(0, 8).map((row, index) => (
        <div className="summary-row" key={`${String(row[labelKey])}-${index}`}>
          <span>{String(row[labelKey] ?? "unknown").replace(/_/g, " ")}</span>
          <strong>{String(row[valueKey] ?? 0)}</strong>
        </div>
      ))}
    </div>
  );
}

function QualityTable({ rows, labelKey }: { rows: Array<Record<string, unknown>>; labelKey: string }) {
  if (!rows.length) return <div className="empty-state">No graded sample yet.</div>;
  return (
    <div className="mini-table-wrap">
      <table className="mini-table quality-table">
        <thead>
          <tr>
            <th>Segment</th>
            <th>Count</th>
            <th>Hit</th>
            <th>MAE</th>
            <th>Prob</th>
            <th>Conf</th>
            <th>CLV</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={`${String(row[labelKey])}-${index}`}>
              <td>
                <strong>{String(row[labelKey] ?? "unknown").replace(/_/g, " ")}</strong>
                {row.small_sample_warning ? <span>small sample</span> : null}
              </td>
              <td>{String(row.graded_count ?? row.count ?? 0)}</td>
              <td>{fmtPct(row.hit_rate as number | null | undefined)}</td>
              <td>{fmtNum(row.mae as number | null | undefined, 2)}</td>
              <td>{fmtPct(row.average_probability as number | null | undefined)}</td>
              <td>{fmtNum(row.average_confidence as number | null | undefined, 1)}</td>
              <td>{fmtNum(row.average_side_adjusted_clv as number | null | undefined, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function V5ComparisonTable({ rows }: { rows: NonNullable<V5Validation["comparison"]>["by_market_family"] }) {
  if (!rows.length) return <div className="empty-state">No paired prospective v5 shadows yet.</div>;
  return (
    <div className="mini-table-wrap">
      <table className="mini-table quality-table">
        <thead>
          <tr>
            <th>Market</th>
            <th>Pairs</th>
            <th>v3 MAE</th>
            <th>v5 MAE</th>
            <th>v3 Brier</th>
            <th>v5 Brier</th>
            <th>Market Brier</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.market_family}>
              <td><strong>{row.market_family.replace(/_/g, " ")}</strong></td>
              <td>{String(row.shadow_v5.count ?? 0)}</td>
              <td>{fmtNum(row.active_v3.mae, 3)}</td>
              <td>{fmtNum(row.shadow_v5.mae, 3)}</td>
              <td>{fmtNum(row.active_v3.brier, 3)}</td>
              <td>{fmtNum(row.shadow_v5.brier, 3)}</td>
              <td>{fmtNum(row.market_baseline.brier, 3)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function HermesFindings({ metadata }: { metadata: Record<string, unknown> }) {
  const output = (metadata.output as Record<string, unknown> | undefined) ?? {};
  const sources = (output.sources_checked as Array<Record<string, unknown>> | undefined) ?? [];
  const updates = (output.status_updates as Array<Record<string, unknown>> | undefined) ?? [];
  const roles = (output.role_shift_notes as Array<Record<string, unknown>> | undefined) ?? [];
  const edgeWarnings = (output.ready_edge_warnings as Array<Record<string, unknown>> | undefined) ?? [];
  const warnings = ((metadata.warnings as string[] | undefined) ?? (output.warnings as string[] | undefined) ?? []).map(String);
  return (
    <div className="mini-stack">
      <div className="stat-grid">
        <Stat label="Hermes status" value={String(metadata.status ?? "-")} compact />
        <Stat label="Confidence" value={String(output.confidence ?? "-")} compact />
        <Stat label="Sources" value={String(sources.length)} compact />
        <Stat label="Warnings" value={String(warnings.length)} compact />
      </div>
      {sources.length > 0 && (
        <div>
          <h3 className="mini-title">Sources checked</h3>
          <div className="chip-row">
            {sources.slice(0, 5).map((source, index) => (
              <a key={`${String(source.url ?? "source")}-${index}`} className="context-chip" href={String(source.url ?? "#")} target="_blank" rel="noreferrer">
                {String(source.label ?? source.url ?? "source")}
              </a>
            ))}
          </div>
        </div>
      )}
      <FactList
        title="Status notes"
        items={updates.map((row) => `${asText(row.player_name, "Player")}: ${asText(row.status, "status")} - ${asText(row.note || row.snippet, "source-backed note")}`)}
      />
      <FactList
        title="Role-shift notes"
        items={roles.map((row) => `${asText(row.affected_player_name, "Player")}: ${asText(row.reason, "Review role context.")}`)}
      />
      <FactList
        title="Ready-edge warnings"
        items={edgeWarnings.map((row) => `${asText(row.player_name, "Player")} ${asText(row.prop_type, "")}: ${asText(row.warning, "Review edge.")}`)}
      />
      <FactList title="Hermes warnings" items={warnings} />
    </div>
  );
}

function HermesEdgeAnalysisPanel({
  analysis,
  propSnapshotId,
  onComplete
}: {
  analysis?: HermesEdgeAnalysis | null;
  propSnapshotId: number;
  onComplete?: () => void;
}) {
  if (!analysis) {
    return (
      <div className="space-y-3">
        <div className="empty-state">No focused Hermes analysis has been run for this prop yet.</div>
        <HermesEdgeButton propSnapshotId={propSnapshotId} onComplete={onComplete} />
      </div>
    );
  }
  return (
    <div className="hermes-edge-panel">
      <div className="spotlight-tags">
        <span className={`context-chip context-${hermesEdgeTone(analysis)}`}>{hermesEdgeLabel(analysis)}</span>
        {analysis.confidence && <span className="status-chip">confidence {analysis.confidence}</span>}
        {analysis.recommended_action && <span className="status-chip">{analysis.recommended_action.replace(/_/g, " ")}</span>}
        {analysis.cached && <span className="status-chip">cached</span>}
      </div>
      <p className="note">{hermesEdgeSummary(analysis)}</p>
      <HermesEdgeButton propSnapshotId={propSnapshotId} analysis={analysis} onComplete={onComplete} />
      <FactList title="Warnings" items={analysis.warnings ?? []} />
      <HermesEvidenceRows title="Supporting context" rows={analysis.supporting_context ?? []} textKey="claim" />
      <HermesEvidenceRows title="Risk context" rows={analysis.risk_context ?? []} textKey="risk" />
      <FactList title="What would change" items={analysis.what_would_change ?? []} />
      {Boolean(analysis.sources_checked?.length) && (
        <div className="source-list">
          <h3 className="mini-heading">Sources checked</h3>
          {analysis.sources_checked?.map((source, index) => (
            <a key={`${source.url ?? source.label}-${index}`} href={source.url} target="_blank" rel="noreferrer">
              {source.label || source.url || "source"}
            </a>
          ))}
        </div>
      )}
      {analysis.error_message && <p className="watch-note">{analysis.error_message}</p>}
    </div>
  );
}

function HermesEvidenceRows({
  title,
  rows,
  textKey
}: {
  title: string;
  rows: Array<Record<string, unknown>>;
  textKey: "claim" | "risk";
}) {
  if (!rows.length) return null;
  return (
    <div className="event-list">
      <h3 className="mini-heading">{title}</h3>
      {rows.map((row, index) => (
        <div className="event-row" key={`${textKey}-${index}`}>
          <strong>{asText(row[textKey], title)}</strong>
          <span>{asText(row.confidence, "unknown confidence")}</span>
          <p>{asText(row.snippet)}</p>
          {Boolean(row.source_url) && (
            <a href={String(row.source_url)} target="_blank" rel="noreferrer">
              Source
            </a>
          )}
        </div>
      ))}
    </div>
  );
}

function FactList({ title, items }: { title: string; items: string[] }) {
  return (
    <div className="fact-list">
      <h3>{title}</h3>
      {items.length ? items.map((item) => <p key={item}>{item}</p>) : <p>No {title.toLowerCase()} recorded.</p>}
    </div>
  );
}

function RecentLogTable({ logs, statKey }: { logs: EvidenceLog[]; statKey: string }) {
  if (!logs.length) return <div className="empty-state">No recent logs are available for this player yet.</div>;
  return (
    <div className="mini-table-wrap">
      <table className="mini-table">
        <thead>
          <tr>
            <th>Date</th>
            <th>Min</th>
            <th>PTS</th>
            <th>REB</th>
            <th>AST</th>
            <th>3PM</th>
            <th>{statKey}</th>
          </tr>
        </thead>
        <tbody>
          {logs.slice(0, 10).map((log, index) => (
            <tr key={`${log.id ?? index}-${log.game_date ?? index}`}>
              <td>{fmtDate(log.game_date)}</td>
              <td>{fmtNum(log.minutes)}</td>
              <td>{fmtNum(log.points, 0)}</td>
              <td>{fmtNum(log.rebounds, 0)}</td>
              <td>{fmtNum(log.assists, 0)}</td>
              <td>{fmtNum(log.three_pointers_made, 0)}</td>
              <td>{fmtNum((log as Record<string, number | string | null | undefined>)[statKey] as number | null | undefined)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Stat({ label, value, compact = false, help = "" }: { label: string; value: string; compact?: boolean; help?: string }) {
  return (
    <div className="stat">
      <InfoTip text={help}>
        <span>{label}</span>
      </InfoTip>
      <strong className={compact ? "stat-compact" : ""}>{value}</strong>
    </div>
  );
}

function Alert({ tone, text }: { tone: string; text: string }) {
  const className = tone === "danger" ? "alert-danger" : tone === "info" || tone === "success" ? "alert-info" : "alert-warning";
  return <div className={`alert ${className}`}>{text}</div>;
}

const EVIDENCE_LABELS: Record<EvidenceDescriptor["category"], { label: string; tone: string; note: string }> = {
  prospective_t60: {
    label: "Prospective T-60",
    tone: "evidence-chip-primary",
    note: "Frozen, immutable, learning-eligible. The only evidence that can activate a model."
  },
  retrospective: {
    label: "Retrospective",
    tone: "evidence-chip-secondary",
    note: "Paired after the fact. Directional only and can never activate a model."
  },
  legacy_unfiltered: {
    label: "Legacy coverage",
    tone: "evidence-chip-muted",
    note: "Duplicated across bookmakers and model versions. Coverage tracking, not model evidence."
  },
  counterfactual: {
    label: "Counterfactual",
    tone: "evidence-chip-muted",
    note: "Today's rules replayed over old rows. Not evidence that those rules work."
  }
};

/** Names the evidence category a panel's numbers came from, so two panels showing
 *  different totals for "graded" can never be read as contradicting each other. */
function EvidenceNote({ category }: { category: EvidenceDescriptor["category"] }) {
  const meta = EVIDENCE_LABELS[category];
  if (!meta) return null;
  return (
    <div className="evidence-note">
      <span className={`evidence-chip ${meta.tone}`}>{meta.label}</span>
      <span>{meta.note}</span>
    </div>
  );
}

function LoadingBlock({ label }: { label: string }) {
  return (
    <div className="loading-block">
      <Loader2 className="animate-spin" size={22} />
      <span>{label}</span>
    </div>
  );
}

export default App;
