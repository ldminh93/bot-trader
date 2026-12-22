"use client";

import {
  ArrowDownRight,
  ArrowUpRight,
  Broadcast,
  CaretDown,
  Play,
  Stop,
  Warning,
} from "@phosphor-icons/react";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { AppShell } from "@/components/app-shell";
import { PnlAttributionChart, PriceChart, ProfitChart, WinRateSparkline } from "@/components/dashboard/market-charts";
import { EmptyChart, Metric } from "@/components/dashboard/metric";
import { TradeTable } from "@/components/dashboard/trade-table";
import { Button } from "@/components/ui/button";
import { Panel, PanelHeader } from "@/components/ui/panel";
import { useDashboard } from "@/hooks/use-dashboard";
import { useLiveKlines } from "@/hooks/use-live-klines";
import { useLiveMarkPrice } from "@/hooks/use-live-mark-price";
import { api } from "@/lib/api";
import type { BacktestResult, BacktestStrategy, BotConfig, Candle, LiveSyncHealth } from "@/lib/types";
import { formatNumber, formatPrice, pnlColor } from "@/lib/utils";

const EMPTY_CANDLES: Candle[] = [];
const LEVERAGE_OPTIONS = [1, 3, 5, 10, 20];
const BOT_CYCLE_SECONDS = 20;

function TrendBadge({ value }: { value: string }) {
  const styles = value === "LONG"
    ? "text-[var(--positive)] bg-[var(--positive)]/10"
    : value === "SHORT"
      ? "text-[var(--negative)] bg-[var(--negative)]/10"
      : "text-[var(--warning)] bg-[var(--warning)]/10";
  return <span className={`rounded-md px-2 py-1 text-[10px] font-bold ${styles}`}>{value}</span>;
}

export function DashboardConsole() {
  const searchParams = useSearchParams();
  const [symbol, setSymbol] = useState<string | null>(() =>
    typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("symbol")
  );

  useEffect(() => {
    const urlSymbol = searchParams.get("symbol");
    if (urlSymbol) setSymbol(urlSymbol);
  }, [searchParams]);

  const [scannerConfigs, setScannerConfigs] = useState<BotConfig[]>([]);
  const [busy, setBusy] = useState(false);
  const [backtestResult, setBacktest] = useState<BacktestResult | null>(null);
  const [backtestStrategy, setBacktestStrategy] = useState<BacktestStrategy>("breakout_1h");
  const [backtestDays, setBacktestDays] = useState(1095);
  const [backtestError, setBacktestError] = useState("");
  const backtest = backtestResult?.assumptions.symbol === symbol ? backtestResult : null;
  const [liveSync, setLiveSync] = useState<LiveSyncHealth | null>(null);
  const [binanceBalance, setBinanceBalance] = useState<number | null>(null);
  const { config, setConfig, snapshot, trades, stats, logs, loading, error, refresh } = useDashboard(symbol);
  const activeTimeframe = config?.strategy_mode === "donchian_4h" ? "4h" : "1h";
  const liveCandles = useLiveKlines(symbol, activeTimeframe, snapshot?.candles ?? EMPTY_CANDLES);
  const [nextCycle, setNextCycle] = useState(BOT_CYCLE_SECONDS);
  const cycleTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    if (config?.strategy_mode) {
      setBacktestStrategy(config.strategy_mode);
    }
  }, [config?.strategy_mode]);

  useEffect(() => {
    setNextCycle(BOT_CYCLE_SECONDS);
    if (cycleTimerRef.current) clearInterval(cycleTimerRef.current);
    cycleTimerRef.current = setInterval(() => setNextCycle((n) => Math.max(0, n - 1)), 1000);
    return () => { if (cycleTimerRef.current) clearInterval(cycleTimerRef.current); };
  }, [snapshot?.created_at]);

  const liveMark = useLiveMarkPrice(symbol);
  const backendOpenPosition = trades.find((trade) => trade.status === "OPEN");
  // Re-price the open position on every mark tick, using the backend's own
  // formulas (paper_trading_service.refresh_unrealized_pnl / _margin_basis).
  // Live trades get Binance's position PnL on the next bot cycle anyway.
  const openPosition = backendOpenPosition && liveMark
    ? (() => {
        const direction = backendOpenPosition.side === "LONG" ? 1 : -1;
        const unrealized = (liveMark.price - Number(backendOpenPosition.entry_price))
          * Number(backendOpenPosition.remaining_quantity) * direction;
        const marginBasis = backendOpenPosition.leverage > 0
          ? Number(backendOpenPosition.entry_price) * Number(backendOpenPosition.quantity) / backendOpenPosition.leverage
          : 0;
        const roi = marginBasis ? (Number(backendOpenPosition.realized_pnl) + unrealized) / marginBasis * 100 : 0;
        return { ...backendOpenPosition, unrealized_pnl: String(unrealized), pnl_percent: String(roi) };
      })()
    : backendOpenPosition;
  const displayPrice = liveMark?.price ?? (snapshot ? Number(snapshot.price) : null);
  const displayFunding = liveMark?.fundingRate ?? (snapshot ? Number(snapshot.funding_rate) : null);
  const liveModeEnabled = Boolean(config?.live_mode_requested && config.live_trading_available);
  const modeLabel = liveModeEnabled
    ? "LIVE"
    : config?.live_trading_available
      ? "PAPER · LIVE READY"
      : "PAPER · LIVE LOCKED";

  const refreshScannerConfigs = useCallback(async () => {
    const items = await api.configs();
    setScannerConfigs(items);
    setSymbol((current) => {
      if (current && items.some((item) => item.symbol === current)) return current;
      return items.find((item) => item.is_running)?.symbol ?? items[0]?.symbol ?? null;
    });
  }, []);

  useEffect(() => {
    void refreshScannerConfigs();
    window.addEventListener("focus", refreshScannerConfigs);
    return () => window.removeEventListener("focus", refreshScannerConfigs);
  }, [refreshScannerConfigs]);

  const liveSyncInFlight = useRef(false);
  const refreshLiveSync = useCallback(async () => {
    if (liveSyncInFlight.current) return;
    liveSyncInFlight.current = true;
    try {
      setLiveSync(await api.liveSync());
    } catch {
      setLiveSync(null);
    } finally {
      liveSyncInFlight.current = false;
    }
  }, []);

  useEffect(() => {
    void refreshLiveSync();
    const timer = window.setInterval(refreshLiveSync, 20_000);
    return () => window.clearInterval(timer);
  }, [refreshLiveSync]);

  const binanceBalanceInFlight = useRef(false);
  const refreshBinanceBalance = useCallback(async () => {
    if (binanceBalanceInFlight.current) return;
    binanceBalanceInFlight.current = true;
    try {
      const result = await api.binanceBalance();
      setBinanceBalance(result.balance);
    } catch {
      setBinanceBalance(null);
    } finally {
      binanceBalanceInFlight.current = false;
    }
  }, []);

  useEffect(() => {
    void refreshBinanceBalance();
    const timer = window.setInterval(refreshBinanceBalance, 30_000);
    return () => window.clearInterval(timer);
  }, [refreshBinanceBalance]);

  async function toggleBot() {
    if (!config || !symbol) return;
    setBusy(true);
    try {
      setConfig(config.is_running ? await api.stop(symbol) : await api.start(symbol));
    } finally {
      setBusy(false);
    }
  }

  async function changeLeverage(leverage: number) {
    if (!config || !symbol || leverage === config.leverage) return;
    setBusy(true);
    try {
      setConfig(await api.saveConfig({ symbol, leverage }));
    } finally {
      setBusy(false);
    }
  }

  async function closePosition() {
    if (!symbol || !openPosition) return;
    setBusy(true);
    try {
      await api.closePosition(symbol);
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  async function openManualPosition(side: "LONG" | "SHORT") {
    if (!symbol || !config || openPosition) return;
    setBusy(true);
    try {
      await api.openPosition(symbol, side);
      await refresh();
    } finally {
      setBusy(false);
    }
  }

  async function runBacktest() {
    if (!symbol) return;
    setBusy(true);
    setBacktestError("");
    try {
      setBacktest(await api.backtest(symbol, backtestStrategy, backtestDays));
    } catch (err) {
      setBacktest(null);
      setBacktestError(err instanceof Error ? err.message : "Backtest failed");
    } finally {
      setBusy(false);
    }
  }

  async function runKillSwitch() {
    const confirmed = window.confirm("Stop all bots and close every open position?");
    if (!confirmed) return;
    setBusy(true);
    try {
      await api.killSwitch();
      await Promise.all([refresh(), refreshScannerConfigs(), refreshLiveSync()]);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell>
      <header className="sticky top-0 z-10 border-b border-[var(--line)] bg-[var(--background)]/95 px-4 backdrop-blur md:px-6">
        <div className="flex flex-col gap-3 py-3 md:flex-row md:items-center md:justify-between">
          <div className="grid min-w-0 gap-3">
            <div className="grid min-w-0 grid-cols-[minmax(0,1fr)_92px] gap-2 sm:grid-cols-[minmax(0,1fr)_104px]">
              <div className="relative min-w-0">
                <select
                  aria-label="Trading symbol"
                  value={symbol ?? ""}
                  disabled={!scannerConfigs.length}
                  onChange={(event) => setSymbol(event.target.value)}
                  className="h-10 w-full appearance-none rounded-[var(--radius)] border border-[var(--line-strong)] bg-[var(--surface)] pl-3 pr-9 font-mono text-sm font-bold outline-none focus:border-[var(--accent)] disabled:opacity-50"
                >
                  {!scannerConfigs.length && <option value="">No scanner coins</option>}
                  {scannerConfigs.map((item) => (
                    <option key={item.id} value={item.symbol}>
                      {item.symbol}{item.is_running ? " · scanning" : ""}
                    </option>
                  ))}
                </select>
                <CaretDown className="pointer-events-none absolute right-3 top-3 text-[var(--muted)]" size={15} />
              </div>
              <div className="relative">
                <select
                  aria-label="Trade leverage"
                  value={config?.leverage ?? 10}
                  disabled={!config || busy || Boolean(openPosition)}
                  onChange={(event) => void changeLeverage(Number(event.target.value))}
                  className="h-10 w-full appearance-none rounded-[var(--radius)] border border-[var(--line-strong)] bg-[var(--surface)] pl-3 pr-8 font-mono text-xs font-bold outline-none focus:border-[var(--accent)] disabled:opacity-50"
                  title={openPosition ? "Close the current position before changing leverage" : "Trade leverage"}
                >
                  {Array.from(new Set([...LEVERAGE_OPTIONS, config?.leverage ?? 10]))
                    .sort((a, b) => a - b)
                    .map((item) => (
                      <option key={item} value={item}>
                        x{item}
                      </option>
                    ))}
                </select>
                <CaretDown className="pointer-events-none absolute right-2.5 top-3 text-[var(--muted)]" size={14} />
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
              <span className="font-mono text-base font-bold sm:text-lg">
                {displayPrice != null ? formatPrice(displayPrice) : "-"}
              </span>
              <span className="rounded-md bg-[var(--surface-raised)] px-2 py-0.5 font-mono text-[10px] font-bold text-[var(--muted)]">
                {snapshot?.strategy_label ?? (config?.strategy_mode === "donchian_4h" ? "Donchian 4h" : "Breakout A")}
              </span>
              <span className="text-[var(--muted)]">
                Funding{" "}
                <strong className="font-mono text-[var(--text)]">
                  {displayFunding != null ? `${(displayFunding * 100).toFixed(4)}%` : "-"}
                </strong>
              </span>
              <span className={`font-mono text-[11px] font-bold ${liveModeEnabled ? "text-[var(--negative)]" : "text-[var(--warning)]"}`}>
                {modeLabel}
              </span>
              {config?.is_running && (
                <span className="font-mono text-[11px] text-[var(--muted)]">
                  next {nextCycle}s
                </span>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant={config?.is_running ? "danger" : "primary"}
              disabled={!config || busy}
              onClick={toggleBot}
            >
              {config?.is_running ? <Stop size={16} weight="fill" /> : <Play size={16} weight="fill" />}
              {config?.is_running ? "Stop bot" : "Start bot"}
            </Button>
          </div>
        </div>
      </header>

      <div className="grid gap-4 p-4 md:p-6">
        {error && (
          <div className="flex items-center gap-2 rounded-[var(--radius)] border border-[var(--negative)]/40 bg-[var(--negative)]/10 p-3 text-sm text-[#ff9b9b]">
            <Warning size={18} />
            {error}
          </div>
        )}

        {loading ? (
          <div className="grid gap-4 lg:grid-cols-2">
            {[0, 1, 2, 3].map((item) => (
              <div key={item} className="h-64 animate-pulse rounded-[var(--radius)] bg-[var(--surface)]" />
            ))}
          </div>
        ) : !symbol ? (
          <Panel className="p-8 text-center">
            <p className="font-semibold">No scanner coins configured</p>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Add coins on the Settings page to start scanning with Breakout A or Donchian 4h.
            </p>
          </Panel>
        ) : (
          <>
            <Panel className="min-w-0">
              <PanelHeader
                title={`${symbol} · ${activeTimeframe} chart`}
                action={
                  <div className="flex items-center gap-2 text-xs">
                    {snapshot?.bias_4h && (
                      <span className="text-[var(--muted)]">
                        4h bias <TrendBadge value={snapshot.bias_4h} />
                      </span>
                    )}
                    {snapshot?.btc_bias_4h && symbol !== "BTCUSDT" && (
                      <span className="text-[var(--muted)]">
                        BTC 4h <TrendBadge value={snapshot.btc_bias_4h} />
                      </span>
                    )}
                  </div>
                }
              />
              <div className="h-72 overflow-hidden p-2 sm:h-96">
                {liveCandles.length ? (
                  <PriceChart candles={liveCandles} position={openPosition} />
                ) : (
                  <EmptyChart label="Market candles will appear here." />
                )}
              </div>
              <div className="grid grid-cols-2 border-t border-[var(--line)] sm:grid-cols-6">
                <Metric
                  label={`Entry high (${snapshot?.entry_channel ?? 48})`}
                  value={snapshot?.entry_high != null ? formatPrice(snapshot.entry_high) : "-"}
                />
                <Metric
                  label={`Entry low (${snapshot?.entry_channel ?? 48})`}
                  value={snapshot?.entry_low != null ? formatPrice(snapshot.entry_low) : "-"}
                />
                <Metric
                  label={`Exit high (${snapshot?.exit_channel ?? 72})`}
                  value={snapshot?.exit_high != null ? formatPrice(snapshot.exit_high) : "-"}
                />
                <Metric
                  label={`Exit low (${snapshot?.exit_channel ?? 72})`}
                  value={snapshot?.exit_low != null ? formatPrice(snapshot.exit_low) : "-"}
                />
                <Metric
                  label="ATR20"
                  value={snapshot?.atr ? formatPrice(snapshot.atr) : "-"}
                  detail={snapshot?.atr_ratio != null ? `${formatNumber(snapshot.atr_ratio, 2)}x mean` : undefined}
                />
                <Metric
                  label="4h bias / BTC"
                  value={`${snapshot?.bias_4h ?? "NEUTRAL"} / ${snapshot?.btc_bias_4h ?? "NEUTRAL"}`}
                />
              </div>
            </Panel>

            <div className="grid min-w-0 gap-4 xl:grid-cols-[0.95fr_1.05fr]">
              <Panel className="min-w-0">
                <PanelHeader
                  title="Open position"
                  action={openPosition ? (
                    <div className="flex items-center gap-2">
                      <span className="rounded-md bg-[var(--accent)]/10 px-2 py-1 font-mono text-[10px] font-bold text-[var(--accent)]">
                        x{openPosition.leverage}
                      </span>
                      <TrendBadge value={openPosition.side} />
                    </div>
                  ) : undefined}
                />
                {openPosition ? (
                  <div>
                    <div className="grid grid-cols-2">
                      <Metric label="Entry" value={formatPrice(openPosition.entry_price)} />
                      <Metric label="Quantity" value={formatNumber(openPosition.remaining_quantity, 5)} />
                      <Metric label="Leverage" value={`x${openPosition.leverage}`} detail={config?.margin_type.toUpperCase()} />
                      <Metric
                        label="Estimated margin"
                        value={`${formatNumber(
                          Number(openPosition.entry_price)
                            * Number(openPosition.remaining_quantity)
                            / openPosition.leverage,
                        )} USDT`}
                        detail={`Notional ${formatNumber(
                          Number(openPosition.entry_price) * Number(openPosition.remaining_quantity),
                        )} USDT`}
                      />
                      <Metric label="Stop loss" value={formatPrice(openPosition.stop_loss)} />
                      {openPosition.setup_tags?.includes("strategy:breakout_1h_A") ? (
                        <Metric
                          label="Lock trigger"
                          value={formatPrice(openPosition.take_profit_1)}
                          detail={openPosition.profit_lock_moved ? "Locked" : "Pending"}
                        />
                      ) : (
                        <Metric label="Exit rule" value="Opposite channel" />
                      )}
                      <Metric label="Unrealized PnL" value={`${formatNumber(openPosition.unrealized_pnl)} USDT`} tone={pnlColor(openPosition.unrealized_pnl)} />
                      <Metric
                        label="Margin ROI"
                        value={`${formatNumber(openPosition.pnl_percent)}%`}
                        detail="Net PnL after fees"
                        tone={pnlColor(openPosition.pnl_percent)}
                      />
                    </div>
                    <div className="flex gap-2 border-t border-[var(--line)] p-4">
                      <Button variant="danger" disabled={busy} onClick={closePosition}>
                        <Stop size={16} weight="fill" />
                        Close position
                      </Button>
                    </div>
                  </div>
                ) : (
                  <div className="grid min-h-48 place-items-center px-6 py-4 text-center">
                    <div className="grid gap-3">
                      <div>
                        <p className="font-semibold">No open position</p>
                        <p className="mt-1 text-xs leading-5 text-[var(--muted)]">
                          {config?.is_running
                            ? "The bot waits for a confirmed channel breakout — or open a trend-managed position manually below."
                            : "Start the bot for this symbol before opening a position manually, so it gets managed afterward."}
                        </p>
                      </div>
                      <div className="flex justify-center gap-2">
                        <Button
                          variant="primary"
                          disabled={!config?.is_running || busy}
                          onClick={() => void openManualPosition("LONG")}
                        >
                          <ArrowUpRight size={16} weight="bold" />
                          Open long
                        </Button>
                        <Button
                          variant="danger"
                          disabled={!config?.is_running || busy}
                          onClick={() => void openManualPosition("SHORT")}
                        >
                          <ArrowDownRight size={16} weight="bold" />
                          Open short
                        </Button>
                      </div>
                    </div>
                  </div>
                )}
              </Panel>

              <Panel className="min-w-0">
                <PanelHeader title="Performance" />
                <div className="grid grid-cols-2 border-b border-[var(--line)] sm:grid-cols-4">
                  <Metric label="Total profit" value={`${formatNumber(stats.total_profit)} USDT`} tone={pnlColor(stats.total_profit)} />
                  <Metric label="Realized" value={formatNumber(stats.realized_pnl)} tone={pnlColor(stats.realized_pnl)} />
                  <Metric label="Win rate" value={`${formatNumber(stats.win_rate)}%`} />
                  <Metric label="Trades" value={String(stats.trades)} />
                </div>
                <div className="grid grid-cols-3 border-b border-[var(--line)]">
                  <Metric
                    label={binanceBalance !== null ? "Balance (Binance)" : "Balance"}
                    value={`${formatNumber(binanceBalance ?? stats.current_balance ?? 0)} USDT`}
                    detail={binanceBalance !== null
                      ? `simulated ${formatNumber(stats.current_balance ?? 0)} USDT · peak ${formatNumber(stats.peak_balance ?? 0)} USDT`
                      : `peak ${formatNumber(stats.peak_balance ?? 0)} USDT`}
                  />
                  <Metric
                    label="Drawdown"
                    value={`${formatNumber(stats.drawdown_pct ?? 0)}%`}
                    tone={(stats.drawdown_pct ?? 0) > 10 ? "text-[var(--negative)]" : (stats.drawdown_pct ?? 0) > 5 ? "text-[var(--warning)]" : "text-[var(--muted)]"}
                  />
                  <Metric label="Avg trade" value={`${formatNumber(stats.average_pnl_percent ?? 0)}%`} detail="Margin ROI" />
                </div>
                <div className="grid sm:grid-cols-2">
                  <div className="h-44 overflow-hidden border-r border-[var(--line)] p-2 sm:h-48">
                    {stats.daily.length ? <ProfitChart stats={stats} /> : <EmptyChart />}
                  </div>
                  <div className="h-44 overflow-hidden p-2 sm:h-48">
                    <WinRateSparkline trades={trades} />
                  </div>
                </div>
              </Panel>
            </div>

            <div className="grid min-w-0 gap-4 xl:grid-cols-[1fr_1fr]">
              <Panel className="min-w-0">
                <PanelHeader title="Bot event stream" action={<Broadcast size={16} className={config?.is_running ? "text-[var(--positive)]" : "text-[var(--muted)]"} />} />
                <div className="h-[240px] overflow-y-auto p-2 scrollbar-thin sm:h-[284px]">
                  {logs.length ? logs.slice(0, 30).map((log) => (
                    <div key={log.id} className="grid gap-1 rounded-md px-2 py-2 text-xs hover:bg-[var(--surface-raised)] sm:grid-cols-[132px_1fr] sm:gap-3">
                      <span className={`font-mono text-[10px] ${log.level === "ERROR" ? "text-[var(--negative)]" : log.level === "WARNING" ? "text-[var(--warning)]" : "text-[var(--muted)]"}`}>
                        {new Date(log.created_at).toLocaleString()}
                      </span>
                      <p className="leading-5">{log.message}</p>
                    </div>
                  )) : <EmptyChart label="Bot events will appear here." />}
                </div>
              </Panel>

              <Panel className="min-w-0">
                <PanelHeader
                  title="Live sync health"
                  action={(
                    <Button type="button" size="sm" variant="danger" disabled={busy} onClick={runKillSwitch}>
                      <Stop size={15} weight="fill" />
                      Kill switch
                    </Button>
                  )}
                />
                <div className="grid grid-cols-2 border-b border-[var(--line)] sm:grid-cols-5">
                  <Metric label="Live checks" value={liveSync?.enabled ? "Enabled" : "Disabled"} />
                  <Metric label="Credential" value={liveSync?.credential_ready ? "Ready" : "Not ready"} />
                  <Metric label="Mismatches" value={String(liveSync?.mismatches ?? 0)} tone={(liveSync?.mismatches ?? 0) > 0 ? "text-[var(--negative)]" : "text-[var(--positive)]"} />
                  <Metric label="Auto-healed" value={String(liveSync?.healed ?? 0)} />
                  <Metric label="Symbols" value={String(liveSync?.rows.length ?? 0)} />
                </div>
                <div className="max-h-56 overflow-y-auto p-2 scrollbar-thin">
                  {(liveSync?.rows.length ? liveSync.rows : []).slice(0, 12).map((row) => (
                    <div key={row.symbol} className="grid gap-2 rounded-md px-2 py-2 text-xs hover:bg-[var(--surface-raised)] md:grid-cols-[90px_90px_90px_1fr]">
                      <span className="font-mono font-bold">{row.symbol}</span>
                      <span className={row.status === "mismatch" ? "font-bold text-[var(--negative)]" : row.status === "synced" || row.status === "auto_closed" ? "font-bold text-[var(--positive)]" : "text-[var(--muted)]"}>
                        {row.status.replaceAll("_", " ")}
                      </span>
                      <span className="font-mono text-[var(--muted)]">ex {formatNumber(row.exchange_quantity, 5)}</span>
                      <span className="text-[var(--muted)]">{row.detail}</span>
                    </div>
                  ))}
                  {!liveSync?.rows.length && <EmptyChart label="Live sync health will appear here." />}
                </div>
              </Panel>
            </div>

            <div className="grid min-w-0 gap-4 xl:grid-cols-[1fr_1fr]">
              <Panel className="min-w-0">
                <PanelHeader
                  title="PnL attribution"
                  action={<span className="text-[10px] text-[var(--muted)]">Daily stacked by close reason</span>}
                />
                <div className="h-52 overflow-hidden p-2 sm:h-60">
                  <PnlAttributionChart trades={trades} />
                </div>
              </Panel>

              <Panel className="min-w-0">
                <PanelHeader
                  title="Backtest"
                  action={(
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        aria-label="Backtest strategy"
                        className="rounded-md border border-[var(--line)] bg-[var(--background)] px-2 py-1 text-xs"
                        value={backtestStrategy}
                        disabled={busy}
                        onChange={(event) => {
                          setBacktestStrategy(event.target.value as BacktestStrategy);
                          setBacktest(null);
                          setBacktestError("");
                        }}
                      >
                        <option value="breakout_1h">Breakout A | 48h | 2 x 5m | Lock 0.30%</option>
                        <option value="donchian_4h">Donchian 4h trend · 55/27 · 2 ATR stop</option>
                      </select>
                      <select
                        aria-label="Backtest history"
                        className="rounded-md border border-[var(--line)] bg-[var(--background)] px-2 py-1 text-xs"
                        value={backtestDays}
                        disabled={busy}
                        onChange={(event) => {
                          setBacktestDays(Number(event.target.value));
                          setBacktest(null);
                          setBacktestError("");
                        }}
                      >
                        <option value={365}>1 year</option>
                        <option value={730}>2 years</option>
                        <option value={1095}>3 years</option>
                      </select>
                      <Button type="button" size="sm" variant="secondary" disabled={!symbol || busy} onClick={runBacktest}>
                        Run backtest
                      </Button>
                    </div>
                  )}
                />
                <div className="grid gap-4 p-4">
                  {backtestError && <p role="alert" className="text-xs text-[var(--negative)]">{backtestError}</p>}
                  {backtest ? (
                    <>
                      <div className="grid grid-cols-2 gap-px overflow-hidden rounded-[var(--radius)] bg-[var(--line)] sm:grid-cols-4">
                        <div className="bg-[var(--background)] p-4">
                          <p className="text-[10px] uppercase tracking-[0.1em] text-[var(--muted)]">Trades</p>
                          <p className="mt-1 font-mono text-xl font-bold">{backtest.summary.trades}</p>
                        </div>
                        <div className="bg-[var(--background)] p-4">
                          <p className="text-[10px] uppercase tracking-[0.1em] text-[var(--muted)]">Win rate</p>
                          <p className="mt-1 font-mono text-xl font-bold">{formatNumber(backtest.summary.win_rate)}%</p>
                        </div>
                        <div className="bg-[var(--background)] p-4">
                          <p className="text-[10px] uppercase tracking-[0.1em] text-[var(--muted)]">Net PnL</p>
                          <p className={`mt-1 font-mono text-xl font-bold ${pnlColor(backtest.summary.realized_pnl)}`}>{formatNumber(backtest.summary.realized_pnl)}</p>
                        </div>
                        <div className="bg-[var(--background)] p-4">
                          <p className="text-[10px] uppercase tracking-[0.1em] text-[var(--muted)]">Closed-trade drawdown</p>
                          <p className="mt-1 font-mono text-xl font-bold">{formatNumber(backtest.summary.max_closed_trade_drawdown_percent)}%</p>
                        </div>
                      </div>
                      {backtest.by_year?.length ? (
                        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                          {backtest.by_year.map((row) => (
                            <div key={row.year} className="rounded-md border border-[var(--line)] p-2 text-xs">
                              <p className="font-mono font-bold">{row.year}</p>
                              <p className="text-[var(--muted)]">{row.trades} trades · {row.trades ? formatNumber(row.wins / row.trades * 100) : "0"}%</p>
                              <p className={`font-mono font-bold ${pnlColor(row.pnl)}`}>{formatNumber(row.pnl)} USDT</p>
                            </div>
                          ))}
                        </div>
                      ) : null}
                    </>
                  ) : (
                    <EmptyChart label="Run a 1–3 year historical replay on Binance futures data." />
                  )}
                </div>
              </Panel>
            </div>

            <Panel className="min-w-0">
              <PanelHeader title="Recent trades" />
              <TradeTable trades={trades.slice(0, 12).map((trade) => (trade.id === openPosition?.id ? openPosition : trade))} />
            </Panel>
          </>
        )}
      </div>
    </AppShell>
  );
}
