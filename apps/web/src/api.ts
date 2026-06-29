import type { DashboardData, PropDetail } from "./types";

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
  refreshToday: () => request<{ events_inserted: number; props_inserted: number }>("/refresh/today", { method: "POST" }),
  prop: (id: string | number) => request<PropDetail>(`/props/${id}`),
  analyzeProp: (id: string | number) => request(`/props/${id}/analyze-ai`, { method: "POST" }),
  game: (id: string | number) => request<{ game: Record<string, unknown>; props: PropDetail[] }>(`/games/${id}`),
  results: () => request<{ byLabel: Array<Record<string, unknown>>; byMarket: Array<Record<string, unknown>> }>("/results"),
  settings: () => request<Record<string, unknown>>("/settings/status")
};

