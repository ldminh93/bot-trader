"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";

import { api, getToken } from "@/lib/api";
import { getWsBaseUrl } from "@/lib/runtime-config";
import type {
  BotConfig,
  BotLog,
  MarketSnapshot,
  Trade,
  TradeStats,
} from "@/lib/types";

const EMPTY_STATS: TradeStats = {
  realized_pnl: 0,
  unrealized_pnl: 0,
  total_profit: 0,
  trades: 0,
  win_rate: 0,
  average_pnl_percent: 0,
  current_balance: 0,
  peak_balance: 0,
  drawdown_pct: 0,
  daily: [],
  analytics: {
    by_symbol: [],
    by_side: [],
    by_hour: [],
    by_close_reason: [],
    by_setup_tag: [],
    by_grade: [],
  },
  block_reasons: [],
};

export function useDashboard(symbol: string | null) {
  const router = useRouter();
  const selectedSymbol = useRef(symbol);
  selectedSymbol.current = symbol;
  const [config, setConfig] = useState<BotConfig | null>(null);
  const [snapshot, setSnapshot] = useState<MarketSnapshot | null>(null);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [stats, setStats] = useState<TradeStats>(EMPTY_STATS);
  const [logs, setLogs] = useState<BotLog[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const refreshingRef = useRef(false);

  const refresh = useCallback(async () => {
    if (!symbol) return;
    if (!getToken()) {
      router.push("/login");
      return;
    }
    if (refreshingRef.current) return;
    refreshingRef.current = true;
    try {
      const [nextConfig, nextTrades, nextStats, nextLogs] = await Promise.all([
        api.config(symbol),
        api.trades(symbol),
        api.stats(),
        api.logs(),
      ]);
      if (selectedSymbol.current !== symbol) return;
      setConfig(nextConfig);
      setTrades(nextTrades);
      setStats(nextStats);
      setLogs(nextLogs);
      try {
        const nextSnapshot = await api.snapshot(symbol);
        if (selectedSymbol.current !== symbol) return;
        setSnapshot(nextSnapshot);
      } catch {
        // Keep last good snapshot on transient failure.
      }
      setError("");
    } catch (reason) {
      if (selectedSymbol.current !== symbol) return;
      setError(reason instanceof Error ? reason.message : "Unable to load dashboard");
    } finally {
      refreshingRef.current = false;
      if (selectedSymbol.current === symbol) setLoading(false);
    }
  }, [router, symbol]);

  useEffect(() => {
    if (!symbol) {
      setConfig(null);
      setSnapshot(null);
      setTrades([]);
      setLogs([]);
      setLoading(false);
      setError("");
      return;
    }
    setConfig(null);
    setSnapshot(null);
    setTrades([]);
    setLogs([]);
    setLoading(true);
    setError("");
    void refresh();
    const timer = window.setInterval(refresh, 10_000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    let socket: WebSocket | null = null;

    function connect() {
      const token = getToken();
      if (!token) return;
      socket?.close();
      const base = getWsBaseUrl();
      socket = new WebSocket(`${base}/bot/?token=${token}`);
      socket.onmessage = (message) => {
        const event = JSON.parse(message.data) as { event: string; payload: Trade | BotLog };
        if (event.event === "position") {
          const trade = event.payload as Trade;
          if (trade.symbol !== selectedSymbol.current) return;
          setTrades((current) => {
            if (trade.symbol !== selectedSymbol.current) return current;
            return [trade, ...current.filter((item) => item.id !== trade.id)];
          });
        }
        if (event.event === "log") {
          const log = event.payload as BotLog;
          if (log.symbol !== selectedSymbol.current) return;
          setLogs((current) => {
            if (log.symbol !== selectedSymbol.current) return current;
            return [log, ...current].slice(0, 200);
          });
        }
      };
    }

    connect();
    window.addEventListener("auth-token-refreshed", connect);
    return () => {
      window.removeEventListener("auth-token-refreshed", connect);
      socket?.close();
    };
  }, [symbol]);

  const visibleConfig = symbol && config?.symbol === symbol ? config : null;
  const visibleSnapshot = symbol && snapshot?.symbol === symbol ? snapshot : null;
  const visibleTrades = symbol ? trades.filter((trade) => trade.symbol === symbol) : [];
  const visibleLogs = symbol ? logs.filter((log) => log.symbol === symbol) : [];

  return {
    config: visibleConfig,
    setConfig,
    setSnapshot,
    snapshot: visibleSnapshot,
    trades: visibleTrades,
    stats,
    logs: visibleLogs,
    loading,
    error,
    refresh,
  };
}
