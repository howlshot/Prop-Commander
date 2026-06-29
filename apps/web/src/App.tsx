import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, NavLink, Route, Routes, useNavigate, useParams } from "react-router-dom";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Database,
  Gauge,
  ListFilter,
  Loader2,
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
  DashboardData,
  EvidenceLog,
  EvidencePacket,
  GroupedDashboardData,
  GroupedMarket,
  GroupedOffer,
  InjuryStatusData,
  MatchingCandidate,
  MatchingReviewQueue,
  MatchupSummary,
  MatchingStatus,
  ProjectionAudit,
  PropDetail,
  PropRow,
  ResultsData
} from "./types";

const labelClass: Record<string, string> = {
  PLAY: "label label-play",
  LEAN: "label label-lean",
  PASS: "label label-pass",
  AVOID: "label label-avoid"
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

function sideText(value: string | null | undefined) {
  if (!value) return "-";
  return value === "MORE" ? "More" : value === "LESS" ? "Less" : value;
}

function statusTone(status: string | null | undefined) {
  if (status === "out" || status === "inactive") return "danger";
  if (status === "questionable" || status === "doubtful" || status === "unknown") return "warning";
  return "info";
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

function Shell() {
  const nav = [
    { to: "/dashboard", label: "Board", icon: Gauge },
    { to: "/results", label: "Results", icon: BarChart3 },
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
          <Route path="/games/:gameId" element={<GamePage />} />
          <Route path="/props/:propId" element={<PropPage />} />
          <Route path="/players/:playerName" element={<PlayerPage />} />
          <Route path="/results" element={<ResultsPage />} />
          <Route path="/settings" element={<SettingsPage />} />
        </Routes>
      </main>
    </div>
  );
}

function App() {
  return <Shell />;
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
  const [showAllOffers, setShowAllOffers] = useState(true);

  const load = useCallback(async () => {
    setError(null);
    setFallbackMessage(null);
    try {
      const grouped = await api.dashboardGrouped(includeSecondary);
      setGroupedData(grouped);
      setRawData(null);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Grouped dashboard failed";
      setFallbackMessage(`Grouped board unavailable. Showing raw board fallback. ${message}`);
      setGroupedData(null);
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
    if (!query.trim()) return base;
    const needle = query.toLowerCase();
    return base.filter((market) =>
      [
        market.player_name,
        market.market_label,
        market.game.home_team,
        market.game.away_team,
        market.game.display_name,
        ...market.offers.map((offer) => offer.bookmaker)
      ]
        .join(" ")
        .toLowerCase()
        .includes(needle)
    );
  }, [book, groupedData?.markets, marketMatchesScope, propType, query, recommendation]);

  const rawProps = useMemo(() => {
    const base = rawData?.props ?? [];
    if (!query.trim()) return base;
    const needle = query.toLowerCase();
    return base.filter((prop) =>
      [prop.player_name, prop.market_label, prop.bookmaker, prop.home_team, prop.away_team].join(" ").toLowerCase().includes(needle)
    );
  }, [rawData?.props, query]);

  const topEdges = useMemo(() => {
    const base = groupedData?.top_edges ?? [];
    return scope.startsWith("game:") ? base.filter(marketMatchesScope) : base;
  }, [groupedData?.top_edges, marketMatchesScope, scope]);

  const topPasses = useMemo(() => {
    const base = groupedData?.top_passes ?? [];
    return scope.startsWith("game:") ? base.filter(marketMatchesScope) : base;
  }, [groupedData?.top_passes, marketMatchesScope, scope]);

  const edgesNeedingReview = useMemo(() => {
    const base = groupedData?.edges_needing_review ?? [];
    return scope.startsWith("game:") ? base.filter(marketMatchesScope) : base;
  }, [groupedData?.edges_needing_review, marketMatchesScope, scope]);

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
    try {
      await api.refreshToday();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Refresh failed");
    } finally {
      setRefreshing(false);
    }
  }

  if (loading) return <LoadingBlock label="Loading command board" />;

  const alerts = groupedData?.alerts ?? rawData?.alerts ?? [];
  const summary = groupedData?.summary;

  return (
    <div className="space-y-5">
      <section className="hero-band">
        <div>
          <div className="eyebrow">Prop Commander Today</div>
          <h1>WNBA prop board</h1>
          <p className="max-w-2xl text-sm text-white/65">
            Filtered first to the modelable markets: points, rebounds, assists, threes, combos, and fantasy.
          </p>
        </div>
        <button className="primary-button" onClick={refresh} disabled={refreshing}>
          {refreshing ? <Loader2 className="animate-spin" size={18} /> : <RefreshCcw size={18} />}
          <span>{refreshing ? "Refreshing" : "Refresh board"}</span>
        </button>
      </section>

      {error && <Alert tone="danger" text={error} />}
      {fallbackMessage && <Alert tone="warning" text={fallbackMessage} />}
      {alerts.map((alert) => <Alert key={alert.message} tone={alert.level} text={alert.message} />)}

      <section className="metric-grid">
        <Metric title="Games" value={String(summary?.games ?? rawData?.games.length ?? 0)} detail="Current WNBA slate" icon={Trophy} />
        <Metric title="Markets" value={String(summary?.markets ?? rawData?.props.length ?? 0)} detail={`${summary?.offers ?? rawData?.props.length ?? 0} sportsbook offers`} icon={Database} />
        <Metric title="Ready edges" value={String(topEdges.length || rawData?.topEdges.length || 0)} detail={`${edgesNeedingReview.length} need review`} icon={Sparkles} />
        <Metric title="Match risk" value={String(summary?.low_confidence_matches ?? "-")} detail="Low-confidence grouped markets" icon={ShieldCheck} />
      </section>

      {groupedData ? (
        <>
          <section className="layout-grid">
            <Panel title="Top model edges" icon={Star}>
              <GroupedSpotlight markets={topEdges} empty="No play or lean candidates yet." />
            </Panel>
            <Panel title="Edges needing review" icon={AlertTriangle}>
              <GroupedSpotlight markets={edgesNeedingReview} empty="No blocked edges right now." reviewMode />
            </Panel>
            <Panel title="Top passes" icon={ShieldCheck}>
              <GroupedSpotlight markets={topPasses} empty="Pass candidates appear after projections run." passMode />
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
              showAllOffers={showAllOffers}
              onShowAllOffersChange={setShowAllOffers}
            />
            <GroupedMarketBoard markets={filteredMarkets} showAllOffers={showAllOffers} />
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
      <button className="ghost-button" onClick={() => onShowAllOffersChange(!showAllOffers)}>
        <span>{showAllOffers ? "Best offer only" : "Show all offers"}</span>
      </button>
    </div>
  );
}

function GroupedSpotlight({
  markets,
  empty,
  passMode = false,
  reviewMode = false
}: {
  markets: GroupedMarket[];
  empty: string;
  passMode?: boolean;
  reviewMode?: boolean;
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
          <Link key={market.group_id} to={`/props/${offer.prop_snapshot_id}`} className="spotlight-card">
            <div className="spotlight-main">
              <span className={labelClass[offer.recommendation] ?? "label"}>{offer.recommendation}</span>
              {reviewMode && <span className="risk-badge">{market.readiness?.status ?? "review"}</span>}
              <strong>{market.player_name}</strong>
              <span>{market.market_label}</span>
            </div>
            <div className="spotlight-meta">
              <span>{market.game.display_name}</span>
              <span>
                {offer.bookmaker} {offer.line_value}
              </span>
            </div>
            <div className="spotlight-grid">
              <Stat label="Side" value={sideText(offer.recommended_side)} compact />
              <Stat label="Proj" value={fmtNum(offer.projection_mean)} compact />
              <Stat label="Prob" value={fmtPct(offer.probability)} compact />
              <Stat label="Conf" value={String(offer.confidence ?? "-")} compact />
            </div>
            <p>{drivers[0] ?? market.projection_summary.quick_reason ?? "Projection tracked for calibration."}</p>
          </Link>
        );
      })}
    </div>
  );
}

function GroupedMarketBoard({ markets, showAllOffers }: { markets: GroupedMarket[]; showAllOffers: boolean }) {
  if (!markets.length) return <div className="empty-state large">No grouped markets match the current filters.</div>;
  return (
    <div className="grouped-board">
      {markets.map((market) => (
        <GroupedMarketCard key={market.group_id} market={market} showAllOffers={showAllOffers} />
      ))}
    </div>
  );
}

function GroupedMarketCard({ market, showAllOffers }: { market: GroupedMarket; showAllOffers: boolean }) {
  const offer = market.best_offer;
  const visibleOffers = showAllOffers ? market.offers : [offer];
  return (
    <article className="grouped-card">
      <div className="grouped-card-top">
        <div className="min-w-0">
          <div className="grouped-kicker">{market.game.display_name}</div>
          <h3>{market.player_name}</h3>
          <p>
            {market.market_label} · {market.projection_summary.model_version ?? "No model"}
          </p>
        </div>
        <div className="grouped-labels">
          <span className={labelClass[offer.recommendation] ?? "label"}>{offer.recommendation}</span>
          {market.readiness && (
            <span className={`context-chip context-${market.readiness.status === "ready" ? "info" : market.readiness.status === "unavailable" ? "danger" : "warning"}`}>
              {market.readiness.status.replace("_", " ")}
            </span>
          )}
          {market.match.is_low_confidence && (
            <span className="risk-badge">
              <AlertTriangle size={13} />
              Low-conf match
            </span>
          )}
          {market.availability && (
            <span className={`context-chip context-${statusTone(market.availability.player_status)}`}>
              {market.availability.player_status}
              {market.availability.freshness_status !== "fresh" ? ` · ${market.availability.freshness_status}` : ""}
            </span>
          )}
        </div>
      </div>
      <div className="grouped-stats">
        <Stat label="Side" value={sideText(offer.recommended_side)} compact />
        <Stat label="Best line" value={String(offer.line_value ?? "-")} compact />
        <Stat label="Proj" value={fmtNum(offer.projection_mean)} compact />
        <Stat label="Prob" value={fmtPct(offer.probability)} compact />
        <Stat label="Conf" value={String(offer.confidence ?? "-")} compact />
      </div>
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
        {market.game_context?.spread !== null && market.game_context?.spread !== undefined && <span>Spread {fmtNum(market.game_context.spread)}</span>}
        {market.game_context?.total !== null && market.game_context?.total !== undefined && <span>Total {fmtNum(market.game_context.total)}</span>}
      </div>
      <div className="offer-grid">
        {visibleOffers.map((slot) => (
          <OfferSlot key={slot.prop_snapshot_id} offer={slot} best={slot.prop_snapshot_id === offer.prop_snapshot_id} />
        ))}
      </div>
    </article>
  );
}

function OfferSlot({ offer, best }: { offer: GroupedOffer; best: boolean }) {
  return (
    <Link to={`/props/${offer.prop_snapshot_id}`} className={`offer-slot ${best ? "offer-slot-best" : ""}`}>
      <div>
        <strong>{offer.bookmaker}</strong>
        {best && <span>Best</span>}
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
        <span>{offer.recommendation}</span>
        <span>{fmtPct(offer.probability)} · C{offer.confidence ?? "-"}</span>
      </div>
    </Link>
  );
}

function Metric({ title, value, detail, icon: Icon }: { title: string; value: string; detail: string; icon: typeof Activity }) {
  return (
    <div className="metric">
      <div className="metric-icon">
        <Icon size={18} />
      </div>
      <div>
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
              {prop.market_label} {prop.line_value} | {prop.bookmaker}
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
                  {prop.market_label} {prop.line_value} | {prop.bookmaker}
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
                <td>{prop.market_label}</td>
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
  const [error, setError] = useState<string | null>(null);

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

  if (loading) return <LoadingBlock label="Loading prop card" />;
  if (!detail) return <Alert tone="danger" text={error ?? "Prop not found."} />;

  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      <section className="detail-hero">
        <div>
          <div className="eyebrow">{detail.bookmaker}</div>
          <h1>{detail.player_name}</h1>
          <p>
            {detail.market_label} {detail.line_value} | {detail.away_team} @ {detail.home_team}
          </p>
        </div>
        <div className="verdict-box">
          <span className={labelClass[detail.label] ?? "label"}>{detail.label}</span>
          <strong>{detail.side}</strong>
          <span>Confidence {detail.confidence}</span>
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
        <Panel title="Drivers and risks" icon={Activity}>
          <FactList title="Drivers" items={detail.drivers} />
          <FactList title="Risks" items={detail.risks} />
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
      </section>

      <section className="detail-grid">
        <Panel title="Teammate context" icon={Activity}>
          <FactList title="Notes" items={((evidence?.teammate_context?.notes as string[] | undefined) ?? [])} />
          <pre className="status-json compact-json">{JSON.stringify(evidence?.teammate_context ?? {}, null, 2)}</pre>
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
          <div className="eyebrow">Calibration</div>
          <h1>Results</h1>
          <p>{data.grading.graded_count ?? 0} graded props tracked.</p>
        </div>
        <button className="primary-button" onClick={grade} disabled={grading}>
          {grading ? <Loader2 className="animate-spin" size={18} /> : <Trophy size={18} />}
          <span>{grading ? "Grading" : "Grade finals"}</span>
        </button>
      </section>
      <section className="metric-grid">
        <Metric title="Graded" value={String(data.grading.graded_count ?? 0)} detail="Props with outcomes" icon={Trophy} />
        <Metric title="Hit rate" value={fmtPct(data.grading.hit_rate)} detail="Hit/miss only" icon={ShieldCheck} />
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
  const [matching, setMatching] = useState<MatchingStatus | null>(null);
  const [matchingReview, setMatchingReview] = useState<MatchingReviewQueue | null>(null);
  const [audit, setAudit] = useState<ProjectionAudit | null>(null);
  const [injuries, setInjuries] = useState<InjuryStatusData | null>(null);
  const [availabilityReview, setAvailabilityReview] = useState<AvailabilityReviewQueue | null>(null);
  const [refreshingCurrent, setRefreshingCurrent] = useState(false);
  const [refreshingStats, setRefreshingStats] = useState(false);
  const [refreshingInjuries, setRefreshingInjuries] = useState(false);
  const [refreshResult, setRefreshResult] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    const [settings, matchingStatus, matchingQueue, projectionAudit, injuryStatus, availabilityQueue] = await Promise.all([
      api.settings(),
      api.matchingStatus(),
      api.matchingReviewQueue(),
      api.projectionAudit(),
      api.injuriesStatus(),
      api.injuriesReviewQueue()
    ]);
    setData(settings);
    setMatching(matchingStatus);
    setMatchingReview(matchingQueue);
    setAudit(projectionAudit);
    setInjuries(injuryStatus);
    setAvailabilityReview(availabilityQueue);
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
  async function refreshCurrentBoard() {
    setRefreshingCurrent(true);
    setError(null);
    try {
      setRefreshResult(await api.refreshCurrentBoard());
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
  if (!data) return <LoadingBlock label="Checking settings" />;
  const coverage = (data.coverage as Record<string, Record<string, unknown>> | undefined) ?? (audit?.coverage as Record<string, Record<string, unknown>> | undefined);
  const readiness = (data.currentBoardReadiness as Record<string, unknown> | undefined) ?? {};
  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      <CurrentBoardReadiness
        coverage={coverage}
        nextRepairAction={asText(readiness.nextRepairAction, "Refresh current board and review readiness warnings.")}
        onRefresh={refreshCurrentBoard}
        refreshing={refreshingCurrent}
      />
      <section className="metric-grid">
        <Metric title="Matched" value={String(matching?.matched_players ?? "-")} detail={`${matching?.unmatched_players ?? "-"} unmatched players`} icon={ShieldCheck} />
        <Metric title="Low conf" value={String(matching?.low_confidence_matches ?? "-")} detail={`${matching?.manual_overrides ?? 0} manual overrides`} icon={Activity} />
        <Metric title="Latest props" value={String(audit?.total_latest_props ?? "-")} detail={`${audit?.player_history_v1 ?? "-"} player-history`} icon={Gauge} />
        <Metric title="Injuries" value={String(injuries?.playersCovered ?? "-")} detail={`${injuries?.staleOrMissingCount ?? "-"} stale or missing`} icon={AlertTriangle} />
      </section>
      {coverage && <CoverageSection coverage={coverage} />}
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
          <button className="ghost-button ml-auto" onClick={refreshCurrentBoard} disabled={refreshingCurrent}>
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
        <pre className="status-json compact-json">{JSON.stringify({ settings: data, audit }, null, 2)}</pre>
      </section>
      {refreshResult && (
        <section className="panel">
          <div className="panel-heading">
            <Database size={18} />
            <h2>Last stat refresh</h2>
          </div>
          <pre className="status-json">{JSON.stringify(refreshResult, null, 2)}</pre>
        </section>
      )}
    </div>
  );
}

function CurrentBoardReadiness({
  coverage,
  nextRepairAction,
  onRefresh,
  refreshing
}: {
  coverage: Record<string, Record<string, unknown>> | undefined;
  nextRepairAction: string;
  onRefresh: () => Promise<void>;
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
      {Boolean(sync.legacy_fallback_active) && <Alert tone="warning" text="Latest board is using legacy timestamp fallback because current rows are not sync-run tagged." />}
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
        <Stat label="Stale status" value={String(asNumber(availability.stale_markets))} compact />
        <Stat label="Spread/total missing" value={String(asNumber(game.missing_spread_or_total_markets))} compact />
        <Stat label="Sync tagged" value={`${asNumber(sync.props_with_sync_run_id)}/${asNumber(sync.latest_props)}`} compact />
      </div>
      {Boolean(sync.legacy_fallback_active) && <div className="note">Latest board is using legacy timestamp fallback because current rows are not sync-run tagged.</div>}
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
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Players" value={String(matching.total_prop_players ?? 0)} compact />
        <Stat label="High" value={String(matching.high_confidence_matches ?? 0)} compact />
        <Stat label="Low" value={String(matching.low_confidence_matches ?? 0)} compact />
        <Stat label="Safe verify" value={String(reviewQueue?.summary?.safe_to_verify ?? 0)} compact />
        <Stat label="Manual" value={String(matching.manual_overrides ?? 0)} compact />
      </div>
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
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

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
        expires_at: form.expires_at || null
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
    setBusy(true);
    setMessage(null);
    try {
      await api.createManualInjury({
        player_name: asText(row.player_name),
        team_name: asText(row.team_name, "") || null,
        status,
        note: `Marked ${status} from current-board availability review`
      });
      setMessage("Manual status saved.");
      await onChanged();
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Status save failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel">
      <div className="panel-heading">
        <AlertTriangle size={18} />
        <h2>Availability / injury status</h2>
        <button className="ghost-button ml-auto" onClick={onRefresh} disabled={refreshing}>
          {refreshing ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
          <span>{refreshing ? "Refreshing" : "Refresh report"}</span>
        </button>
      </div>
      <div className="stat-grid readiness-grid">
        <Stat label="Covered" value={String(injuries.playersCovered ?? 0)} compact />
        <Stat label="Manual" value={String(injuries.manualStatuses ?? 0)} compact />
        <Stat label="Review queue" value={String(reviewQueue?.summary?.needs_review ?? 0)} compact />
        <Stat label="Fresh" value={String(injuries.freshnessSummary?.fresh ?? 0)} compact />
        <Stat label="Stale/missing" value={String(injuries.staleOrMissingCount ?? 0)} compact />
      </div>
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
          <h3>Current-board review</h3>
          <table className="mini-table settings-table">
            <thead>
              <tr>
                <th>Player</th>
                <th>Status</th>
                <th>Markets</th>
                <th>Quick actions</th>
              </tr>
            </thead>
            <tbody>
              {(reviewQueue?.rows ?? []).slice(0, 60).map((row, index) => {
                const availability = (row.availability as Record<string, unknown> | undefined) ?? {};
                return (
                  <tr key={`${row.prop_player_id}-${index}`}>
                    <td>
                      <strong>{asText(row.player_name)}</strong>
                      <span>{asText(row.team_name ?? row.matchup_hint, "")}</span>
                    </td>
                    <td>{asText(availability.player_status)} · {asText(availability.freshness_status)}</td>
                    <td>{asText(row.markets_affected)}</td>
                    <td>
                      {["available", "questionable", "doubtful", "out"].map((status) => (
                        <button key={status} className="tiny-button" onClick={() => quickStatus(row, status)} disabled={busy}>{status}</button>
                      ))}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {!(reviewQueue?.rows ?? []).length && <div className="empty-state">No current-board availability rows need review.</div>}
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
      {rows.map((row) => (
        <div className="summary-row" key={String(row[labelKey])}>
          <span>{String(row[labelKey])}</span>
          <strong>{row.hit_rate === undefined || row.hit_rate === null ? String(row.total ?? 0) : fmtPct(Number(row.hit_rate))}</strong>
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

function Stat({ label, value, compact = false }: { label: string; value: string; compact?: boolean }) {
  return (
    <div className="stat">
      <span>{label}</span>
      <strong className={compact ? "stat-compact" : ""}>{value}</strong>
    </div>
  );
}

function Alert({ tone, text }: { tone: string; text: string }) {
  return <div className={`alert ${tone === "danger" ? "alert-danger" : "alert-warning"}`}>{text}</div>;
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
