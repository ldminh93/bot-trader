import type {
  AutoScannerSettings,
  AutoScannerSyncResult,
  BacktestResult,
  BacktestStrategy,
  BotConfig,
  BotLog,
  CoinCatalogEntry,
  CurrentUser,
  Diagnostics,
  DiagnosticsMode,
  DiagnosticsWindow,
  DiscordAlertConfig,
  KillSwitchResult,
  LevelSweep,
  LevelSweepPopulation,
  LiveSyncHealth,
  MarketSnapshot,
  OpportunityItem,
  PaginatedTrades,
  PauseAllResult,
  RemoveAllResult,
  ScanAllResult,
  TopMoversResult,
  Trade,
  TradeSnapshot,
  TradeStats,
  UserPerformanceResult,
} from "./types";
import { getApiBaseUrl } from "./runtime-config";

export function getToken() {
  if (typeof window === "undefined") return null;
  return localStorage.getItem("access_token");
}

export function clearSession() {
  if (typeof window === "undefined") return;
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
  // Lets CurrentUserProvider drop its cached identity so a different account
  // logging in afterwards (in the same tab, no full reload) doesn't inherit
  // the previous account's is_staff value.
  window.dispatchEvent(new Event("auth-changed"));
}

let refreshPromise: Promise<string | null> | null = null;

async function refreshAccessToken(): Promise<string | null> {
  if (typeof window === "undefined") return null;
  const refresh = localStorage.getItem("refresh_token");
  if (!refresh) return null;

  if (!refreshPromise) {
    const apiUrl = getApiBaseUrl();
    refreshPromise = fetch(`${apiUrl}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh }),
      cache: "no-store",
    })
      .then(async (response) => {
        if (!response.ok) return null;
        const body = (await response.json()) as { access?: string };
        if (!body.access) return null;
        localStorage.setItem("access_token", body.access);
        window.dispatchEvent(new Event("auth-token-refreshed"));
        return body.access;
      })
      .catch(() => null)
      .finally(() => {
        refreshPromise = null;
      });
  }

  return refreshPromise;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  allowRefresh = true,
): Promise<T> {
  const apiUrl = getApiBaseUrl();
  const token = getToken();
  const response = await fetch(`${apiUrl}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...options.headers,
    },
    cache: "no-store",
  });

  if (response.status === 401 && allowRefresh && !path.startsWith("/auth/")) {
    const refreshedToken = await refreshAccessToken();
    if (refreshedToken) {
      return request<T>(path, options, false);
    }
    clearSession();
    if (typeof window !== "undefined") {
      window.location.replace("/login");
    }
    throw new Error("Your session has expired. Please sign in again.");
  }

  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const fieldError = Object.values(body).find(
      (value): value is string[] => Array.isArray(value) && typeof value[0] === "string",
    )?.[0];
    throw new Error(body.detail ?? body.message ?? fieldError ?? "Request failed");
  }
  return body as T;
}

export const api = {
  async login(username: string, password: string) {
    const result = await request<{ access: string; refresh: string }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ username, password }),
    });
    localStorage.setItem("access_token", result.access);
    localStorage.setItem("refresh_token", result.refresh);
    if (typeof window !== "undefined") window.dispatchEvent(new Event("auth-changed"));
    return result;
  },
  register: (email: string, password: string) =>
    request("/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  me: () => request<CurrentUser>("/auth/me"),
  changePassword: (currentPassword: string, newPassword: string) =>
    request<{ detail: string }>("/auth/change-password", {
      method: "POST",
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),
  userPerformance: (params?: { ordering?: string; search?: string }) => {
    const query = new URLSearchParams();
    if (params?.ordering) query.set("ordering", params.ordering);
    if (params?.search) query.set("search", params.search);
    const queryString = query.toString();
    return request<UserPerformanceResult>(`/users/performance${queryString ? `?${queryString}` : ""}`);
  },
  coinCatalog: () => request<CoinCatalogEntry[]>("/coin-catalog"),
  addCoinCatalogEntry: (symbol: string) =>
    request<CoinCatalogEntry>("/coin-catalog", { method: "POST", body: JSON.stringify({ symbol }) }),
  removeCoinCatalogEntry: (symbol: string) =>
    request<void>(`/coin-catalog?symbol=${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  config: (symbol: string) => request<BotConfig>(`/bot/config?symbol=${symbol}`),
  configs: () => request<BotConfig[]>("/bot/config"),
  addConfig: (symbol: string, copyFromSymbol?: string) =>
    request<BotConfig>("/bot/config", {
      method: "POST",
      body: JSON.stringify({
        symbol,
        copy_from_symbol: copyFromSymbol,
        start_scanning: false,
      }),
    }),
  removeConfig: (symbol: string) =>
    request<void>(`/bot/config?symbol=${encodeURIComponent(symbol)}`, { method: "DELETE" }),
  saveConfig: (body: Partial<BotConfig>) =>
    request<BotConfig>("/bot/config", { method: "PUT", body: JSON.stringify(body) }),
  start: (symbol: string) =>
    request<BotConfig>("/bot/start", { method: "POST", body: JSON.stringify({ symbol }) }),
  stop: (symbol: string) =>
    request<BotConfig>("/bot/stop", { method: "POST", body: JSON.stringify({ symbol }) }),
  closePosition: (symbol: string) =>
    request<Trade>("/bot/close-position", { method: "POST", body: JSON.stringify({ symbol }) }),
  openPosition: (symbol: string, side: "LONG" | "SHORT") =>
    request<Trade>("/bot/open-position", { method: "POST", body: JSON.stringify({ symbol, side }) }),
  liveSync: () => request<LiveSyncHealth>("/bot/live-sync"),
  killSwitch: () => request<KillSwitchResult>("/bot/kill-switch", { method: "POST" }),
  pauseAllConfigs: () => request<PauseAllResult>("/bot/config/pause-all", { method: "POST" }),
  scanAllConfigs: () => request<ScanAllResult>("/bot/config/scan-all", { method: "POST" }),
  removeAllConfigs: () => request<RemoveAllResult>("/bot/config/remove-all", { method: "POST" }),
  backtest: (symbol: string, limit = 320, strategy: BacktestStrategy = "configured", tpMultiple?: number, days?: number) =>
    request<BacktestResult>("/bot/backtest", {
      method: "POST",
      body: JSON.stringify({ symbol, limit, strategy, tp_r_multiple: tpMultiple, days }),
    }),
  snapshot: (symbol: string) => request<MarketSnapshot>(`/market/snapshot?symbol=${symbol}`),
  opportunities: () => request<OpportunityItem[]>("/market/opportunities"),
  topMovers: (limit = 20, quote = "USDT") =>
    request<TopMoversResult>(`/market/top-movers?limit=${limit}&quote=${quote}`),
  autoScannerSettings: () => request<AutoScannerSettings>("/scanner/auto-settings"),
  saveAutoScannerSettings: (body: Partial<AutoScannerSettings>) =>
    request<AutoScannerSettings>("/scanner/auto-settings", { method: "PUT", body: JSON.stringify(body) }),
  syncAutoScanner: () => request<AutoScannerSyncResult>("/scanner/sync", { method: "POST" }),
  trades: (symbol?: string, date?: string, range?: { from: string; to: string }, userId?: number) => {
    const params = new URLSearchParams();
    if (symbol) params.set("symbol", symbol);
    if (date) params.set("date", date);
    if (range) {
      params.set("from", range.from);
      params.set("to", range.to);
    }
    if (userId) params.set("user_id", String(userId));
    const query = params.toString();
    return request<Trade[]>(`/trades${query ? `?${query}` : ""}`);
  },
  tradesPage: (params: {
    page: number;
    pageSize: number;
    symbol?: string;
    date?: string;
    range?: { from: string; to: string };
    userId?: number;
  }) => {
    const { page, pageSize, symbol, date, range, userId } = params;
    const query = new URLSearchParams();
    query.set("page", String(page));
    query.set("page_size", String(pageSize));
    if (symbol) query.set("symbol", symbol);
    if (date) query.set("date", date);
    if (range) {
      query.set("from", range.from);
      query.set("to", range.to);
    }
    if (userId) query.set("user_id", String(userId));
    return request<PaginatedTrades>(`/trades?${query.toString()}`);
  },
  exportReplay: (tradeId: number) =>
    request<{ message: string }>("/trades/export-replay", { method: "POST", body: JSON.stringify({ trade_id: tradeId }) }),
  tradeSnapshots: (tradeId: number) =>
    request<TradeSnapshot[]>(`/trades/snapshots?trade_id=${tradeId}`),
  stats: (userId?: number) =>
    request<TradeStats>(`/trades/stats${userId ? `?user_id=${userId}` : ""}`),
  diagnostics: (start: string, end: string, mode: DiagnosticsMode, window: DiagnosticsWindow) =>
    request<Diagnostics>(`/diagnostics?${new URLSearchParams({ start, end, mode, window }).toString()}`),
  levelSweep: (start: string, end: string, mode: DiagnosticsMode, window: DiagnosticsWindow, population: LevelSweepPopulation) =>
    request<LevelSweep>(`/diagnostics/levels?${new URLSearchParams({ start, end, mode, window, population }).toString()}`),
  logs: (params?: { category?: string; level?: string; before_id?: number; limit?: number; from?: string; to?: string }) => {
    const query = new URLSearchParams();
    Object.entries(params ?? {}).forEach(([key, value]) => {
      if (value !== undefined && value !== "" && value !== "ALL") query.set(key, String(value));
    });
    const qs = query.toString();
    return request<BotLog[]>(qs ? `/logs?${qs}` : "/logs");
  },
  saveCredential: (apiKey: string, apiSecret: string) =>
    request("/binance/credentials", {
      method: "POST",
      body: JSON.stringify({ api_key: apiKey, api_secret: apiSecret, is_active: true }),
    }),
  testConnection: () => request<{ connected: boolean; message: string }>("/binance/connection-test"),
  binanceBalance: () => request<{ balance: number }>("/binance/balance"),
  discordAlerts: () => request<DiscordAlertConfig>("/alerts/discord"),
  saveDiscordAlerts: (body: Partial<DiscordAlertConfig> & { webhook_url?: string }) =>
    request<DiscordAlertConfig>("/alerts/discord", { method: "PUT", body: JSON.stringify(body) }),
  testDiscordAlerts: () => request<{ message: string }>("/alerts/discord", { method: "POST" }),
};
