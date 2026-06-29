import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, NavLink, Route, Routes, useNavigate, useParams } from "react-router-dom";
import {
  Activity,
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
import type { DashboardData, EvidenceLog, EvidencePacket, MatchingStatus, ProjectionAudit, PropDetail, PropRow, ResultsData } from "./types";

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
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [includeSecondary, setIncludeSecondary] = useState(false);
  const [query, setQuery] = useState("");

  const load = useCallback(async () => {
    setError(null);
    const next = await api.dashboard(includeSecondary);
    setData(next);
  }, [includeSecondary]);

  useEffect(() => {
    setLoading(true);
    load()
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false));
  }, [load]);

  const props = useMemo(() => {
    const base = data?.props ?? [];
    if (!query.trim()) return base;
    const needle = query.toLowerCase();
    return base.filter((prop) =>
      [prop.player_name, prop.market_label, prop.bookmaker, prop.home_team, prop.away_team].join(" ").toLowerCase().includes(needle)
    );
  }, [data?.props, query]);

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
      {data?.alerts.map((alert) => <Alert key={alert.message} tone={alert.level} text={alert.message} />)}

      <section className="metric-grid">
        <Metric title="Games" value={String(data?.games.length ?? 0)} detail="Current WNBA slate" icon={Trophy} />
        <Metric title="Props" value={String(data?.props.length ?? 0)} detail={includeSecondary ? "All stored markets" : "Major markets"} icon={Database} />
        <Metric title="Edges" value={String(data?.topEdges.length ?? 0)} detail="Play and lean candidates" icon={Sparkles} />
        <Metric title="Passes" value={String(data?.topPasses.length ?? 0)} detail="Tracked no-action spots" icon={ShieldCheck} />
      </section>

      <section className="layout-grid">
        <Panel title="Top model edges" icon={Star}>
          <PropStack props={data?.topEdges ?? []} empty="No play or lean candidates yet." />
        </Panel>
        <Panel title="Top passes" icon={ShieldCheck}>
          <PropStack props={data?.topPasses ?? []} empty="Pass candidates appear after projections run." compact />
        </Panel>
      </section>

      <section className="board-shell">
        <div className="board-toolbar">
          <div>
            <h2>All props</h2>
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
        <PropTable props={props} />
      </section>
    </div>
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
          <FactList title="Warnings" items={evidence?.missing_data?.length ? evidence.missing_data : detail.missing_data} />
        </Panel>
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
  const [audit, setAudit] = useState<ProjectionAudit | null>(null);
  const [refreshingStats, setRefreshingStats] = useState(false);
  const [refreshResult, setRefreshResult] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    const [settings, matchingStatus, projectionAudit] = await Promise.all([api.settings(), api.matchingStatus(), api.projectionAudit()]);
    setData(settings);
    setMatching(matchingStatus);
    setAudit(projectionAudit);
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
  if (!data) return <LoadingBlock label="Checking settings" />;
  return (
    <div className="space-y-5">
      {error && <Alert tone="danger" text={error} />}
      <section className="metric-grid">
        <Metric title="Matched" value={String(matching?.matched_players ?? "-")} detail={`${matching?.unmatched_players ?? "-"} unmatched players`} icon={ShieldCheck} />
        <Metric title="Low conf" value={String(matching?.low_confidence_matches ?? "-")} detail="Name-only or weak matches" icon={Activity} />
        <Metric title="Latest props" value={String(audit?.total_latest_props ?? "-")} detail={`${audit?.player_history_v1 ?? "-"} player-history`} icon={Gauge} />
        <Metric title="Missing logs" value={String(audit?.missing_logs ?? "-")} detail="Latest props audit" icon={Database} />
      </section>
      <section className="panel">
        <div className="panel-heading">
          <Settings size={18} />
          <h2>Operations</h2>
          <button className="ghost-button ml-auto" onClick={refreshStats} disabled={refreshingStats}>
            {refreshingStats ? <Loader2 className="animate-spin" size={16} /> : <RefreshCcw size={16} />}
            <span>{refreshingStats ? "Refreshing" : "Refresh ESPN stats"}</span>
          </button>
        </div>
        <pre className="status-json">{JSON.stringify(data, null, 2)}</pre>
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
      {(matching || audit) && (
        <section className="panel">
          <div className="panel-heading">
            <ShieldCheck size={18} />
            <h2>Matching and projection audit</h2>
          </div>
          <pre className="status-json">{JSON.stringify({ matching, audit }, null, 2)}</pre>
        </section>
      )}
    </div>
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
