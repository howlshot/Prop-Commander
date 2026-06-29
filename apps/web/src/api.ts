import type { DashboardData, EvidencePacket, GroupedDashboardData, MatchingStatus, ProjectionAudit, PropDetail, ResultsData } from "./types";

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
  refreshToday: () => request<{ events_inserted: number; props_inserted: number }>("/refresh/today", { method: "POST" }),
  refreshStats: (days = 45) =>
    request<Record<string, unknown>>(`/stats/refresh/recent?days=${days}`, { method: "POST" }),
  prop: (id: string | number) => request<PropDetail>(`/props/${id}`),
  evidence: (id: string | number) => request<EvidencePacket>(`/props/${id}/evidence`),
  analyzeProp: (id: string | number) => request(`/props/${id}/analyze-ai`, { method: "POST" }),
  game: (id: string | number) => request<{ game: Record<string, unknown>; props: PropDetail[] }>(`/games/${id}`),
  playerLogs: (id: string | number) => request<Record<string, unknown>>(`/players/${id}/logs`),
  playerSplits: (id: string | number) => request<Record<string, unknown>>(`/players/${id}/splits`),
  reconcileGames: () => request<Record<string, unknown>>("/games/reconcile", { method: "POST" }),
  gradeFinalGames: () => request<Record<string, unknown>>("/results/grade-final-games", { method: "POST" }),
  refreshInjuries: () => request<Record<string, unknown>>("/injuries/refresh", { method: "POST" }),
  injuriesStatus: () => request<Record<string, unknown>>("/injuries/status"),
  matchingStatus: () => request<MatchingStatus>("/matching/status"),
  projectionAudit: () => request<ProjectionAudit>("/projections/audit"),
  results: () => request<ResultsData>("/results"),
  settings: () => request<Record<string, unknown>>("/settings/status")
};
