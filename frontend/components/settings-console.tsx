"use client";

import { DownloadSimple, FloppyDisk, Key, LockKey, Plus, ShieldCheck, Trash, UploadSimple, Warning } from "@phosphor-icons/react";
import { ChangeEvent, FormEvent, useEffect, useRef, useState } from "react";

import { PageFrame } from "@/components/page-frame";
import { Button } from "@/components/ui/button";
import { Panel, PanelHeader } from "@/components/ui/panel";
import { api, getToken } from "@/lib/api";
import { useCurrentUser } from "@/lib/current-user-context";
import type { BotConfig, CoinCatalogEntry, DiscordAlertConfig } from "@/lib/types";

const inputClass =
  "h-10 w-full rounded-[var(--radius)] border border-[var(--line-strong)] bg-[var(--background)] px-3 text-sm outline-none focus:border-[var(--accent)] focus:ring-1 focus:ring-[var(--accent)]";

// Per-coin identity/status fields that must never travel with a shared
// strategy config — neither out via export (they're meaningless to another
// account/coin) nor in via import (an imported file must not silently flip
// live trading on or change which coin is running).
const NON_SHAREABLE_STATUS_KEYS = [
  "id",
  "is_running",
  "live_mode_requested",
  "live_trading_available",
  "live_trading_message",
] as const;
// Single-coin export/import also drops `symbol` — it's implied by whichever
// coin you're currently viewing. The all-coins export keeps it (each entry
// in the array needs to say which coin it's for).
const NON_SHAREABLE_CONFIG_KEYS = [...NON_SHAREABLE_STATUS_KEYS, "symbol"] as const;

function omitFields(config: BotConfig, keys: readonly string[]): Record<string, unknown> {
  const clone: Record<string, unknown> = { ...config };
  for (const key of keys) delete clone[key];
  return clone;
}

function shareableStrategyFields(config: BotConfig): Partial<BotConfig> {
  return omitFields(config, NON_SHAREABLE_CONFIG_KEYS) as Partial<BotConfig>;
}

function downloadJson(filename: string, payload: unknown) {
  const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

interface PendingImportEntry {
  symbol: string;
  fields: Record<string, unknown>;
}

export function SettingsConsole() {
  const { isStaff } = useCurrentUser();
  const importInputRef = useRef<HTMLInputElement | null>(null);
  const importAllInputRef = useRef<HTMLInputElement | null>(null);
  const [pendingImportAll, setPendingImportAll] = useState<PendingImportEntry[] | null>(null);
  const [configs, setConfigs] = useState<BotConfig[]>([]);
  const [config, setConfig] = useState<BotConfig | null>(null);
  const [catalog, setCatalog] = useState<CoinCatalogEntry[]>([]);
  const [newSymbol, setNewSymbol] = useState("");
  const [newCatalogSymbol, setNewCatalogSymbol] = useState("");
  const [busy, setBusy] = useState(false);
  const [apiKey, setApiKey] = useState("");
  const [apiSecret, setApiSecret] = useState("");
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [discordConfig, setDiscordConfig] = useState<DiscordAlertConfig | null>(null);
  const [discordWebhook, setDiscordWebhook] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [confirmApplyAll, setConfirmApplyAll] = useState(false);
  const [confirmRemoveAll, setConfirmRemoveAll] = useState(false);

  useEffect(() => {
    if (!getToken()) {
      window.location.href = "/login";
      return;
    }
    api.configs()
      .then((items) => {
        setConfigs(items);
        setConfig(items[0] ?? null);
      })
      .catch((reason) => setError(reason.message));
    api.coinCatalog()
      .then(setCatalog)
      .catch(() => undefined);
    api.discordAlerts()
      .then(setDiscordConfig)
      .catch(() => undefined);
  }, []);

  function updateStoredConfig(nextConfig: BotConfig) {
    setConfirmApplyAll(false);
    setConfig((current) => current?.id === nextConfig.id ? nextConfig : current);
    setConfigs((items) => items
      .map((item) => item.id === nextConfig.id ? nextConfig : item)
      .sort((a, b) => a.symbol.localeCompare(b.symbol)));
  }

  async function saveConfig(event: FormEvent) {
    event.preventDefault();
    if (!config) return;
    setError("");
    try {
      await api.saveConfig(config);
      const refreshedConfigs = await api.configs();
      setConfigs(refreshedConfigs);
      setConfig(refreshedConfigs.find((item) => item.id === config.id) ?? null);
      setMessage(`${config.symbol} configuration saved.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to save settings");
    }
  }

  async function applyToAll() {
    if (!config) return;
    const others = configs.filter((c) => c.id !== config.id);
    if (!others.length) return;
    setBusy(true);
    setError("");
    setConfirmApplyAll(false);
    try {
      const strategy = shareableStrategyFields(config);
      await Promise.all([
        api.saveConfig(config),
        ...others.map((other) => api.saveConfig({ ...strategy, symbol: other.symbol })),
      ]);
      const refreshed = await api.configs();
      setConfigs(refreshed);
      setConfig(refreshed.find((c) => c.id === config.id) ?? null);
      setMessage(`Strategy settings applied to ${others.length} other coin${others.length > 1 ? "s" : ""}.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to apply settings to all coins");
    } finally {
      setBusy(false);
    }
  }

  function exportConfig() {
    if (!config) return;
    downloadJson(`${config.symbol}-strategy-config.json`, shareableStrategyFields(config));
    setMessage(`${config.symbol} strategy exported. Share the file with another user to import.`);
  }

  function exportAllConfigs() {
    if (!configs.length) return;
    const payload = configs.map((item) => omitFields(item, NON_SHAREABLE_STATUS_KEYS));
    downloadJson("strategy-configs-all.json", payload);
    setMessage(`Exported ${configs.length} coin${configs.length > 1 ? "s" : ""}. Share the file with another user to import.`);
  }

  function triggerImportAll() {
    importAllInputRef.current?.click();
  }

  async function handleImportAllFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setError("");
    try {
      const parsed = JSON.parse(await file.text());
      if (!Array.isArray(parsed)) {
        throw new Error("That file doesn't look like an all-coins strategy export.");
      }
      const entries: PendingImportEntry[] = [];
      for (const entry of parsed) {
        if (typeof entry !== "object" || entry === null || typeof entry.symbol !== "string" || !entry.symbol.trim()) {
          continue;
        }
        const fields = omitFields(entry as BotConfig, NON_SHAREABLE_STATUS_KEYS);
        entries.push({ symbol: entry.symbol.trim().toUpperCase(), fields });
      }
      if (!entries.length) {
        throw new Error("No valid coin entries found in that file.");
      }
      setPendingImportAll(entries);
      setMessage(`Ready to import ${entries.length} coin${entries.length > 1 ? "s" : ""} — confirm below.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to import config file");
    }
  }

  async function confirmImportAll() {
    if (!pendingImportAll) return;
    setBusy(true);
    setError("");
    try {
      const existingSymbols = new Set(configs.map((item) => item.symbol));
      for (const { symbol, fields } of pendingImportAll) {
        if (!existingSymbols.has(symbol)) {
          await api.addConfig(symbol);
        }
        await api.saveConfig({ ...fields, symbol });
      }
      const refreshed = await api.configs();
      setConfigs(refreshed);
      setConfig(refreshed.find((item) => item.symbol === pendingImportAll[0].symbol) ?? refreshed[0] ?? null);
      setMessage(`Imported ${pendingImportAll.length} coin${pendingImportAll.length > 1 ? "s" : ""}.`);
      setPendingImportAll(null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to import configs");
    } finally {
      setBusy(false);
    }
  }

  function triggerImport() {
    importInputRef.current?.click();
  }

  async function handleImportFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || !config) return;
    setError("");
    try {
      const parsed = JSON.parse(await file.text());
      if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
        throw new Error("That file doesn't look like a strategy config export.");
      }
      const imported = omitFields(parsed as BotConfig, NON_SHAREABLE_CONFIG_KEYS);
      setConfig({ ...config, ...imported } as BotConfig);
      setMessage("Config imported — review the fields below, then Save to apply.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to import config file");
    }
  }

  async function addCatalogSymbol(event: FormEvent) {
    event.preventDefault();
    const symbol = newCatalogSymbol.trim().toUpperCase();
    if (!symbol) return;
    setBusy(true);
    setError("");
    try {
      const entry = await api.addCoinCatalogEntry(symbol);
      setCatalog((items) => {
        const withoutDuplicate = items.filter((item) => item.symbol !== entry.symbol);
        return [...withoutDuplicate, entry].sort((a, b) => a.symbol.localeCompare(b.symbol));
      });
      setNewSymbol(entry.symbol);
      setNewCatalogSymbol("");
      setMessage(`${entry.symbol} added to the coin catalog.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to add symbol to catalog");
    } finally {
      setBusy(false);
    }
  }

  async function addCoin(event: FormEvent) {
    event.preventDefault();
    const symbol = newSymbol.trim().toUpperCase();
    if (!symbol) return;
    const existing = configs.find((item) => item.symbol === symbol);
    if (existing) {
      setConfig(existing);
      setNewSymbol("");
      setMessage(`${symbol} is already in the scanner.`);
      return;
    }
    setBusy(true);
    setError("");
    try {
      const added = await api.addConfig(symbol, config?.symbol);
      setConfigs((items) => {
        const withoutDuplicate = items.filter((item) => item.id !== added.id);
        return [...withoutDuplicate, added].sort((a, b) => a.symbol.localeCompare(b.symbol));
      });
      setConfig(added);
      setNewSymbol("");
      setMessage(`${added.symbol} added. Start scanning when you're ready.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to add coin");
    } finally {
      setBusy(false);
    }
  }

  async function toggleScan(item: BotConfig) {
    setBusy(true);
    setError("");
    try {
      updateStoredConfig(item.is_running ? await api.stop(item.symbol) : await api.start(item.symbol));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to change scanner status");
    } finally {
      setBusy(false);
    }
  }

  async function removeCoin(item: BotConfig) {
    setBusy(true);
    setError("");
    try {
      await api.removeConfig(item.symbol);
      const remaining = configs.filter((candidate) => candidate.id !== item.id);
      setConfigs(remaining);
      if (config?.id === item.id) setConfig(remaining[0] ?? null);
      setMessage(`${item.symbol} removed from scanner.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to remove coin");
    } finally {
      setBusy(false);
    }
  }

  async function pauseAllCoins() {
    setBusy(true);
    setError("");
    try {
      const result = await api.pauseAllConfigs();
      const refreshed = await api.configs();
      setConfigs(refreshed);
      setConfig((current) => refreshed.find((item) => item.id === current?.id) ?? refreshed[0] ?? null);
      setMessage(`Paused ${result.paused.length} coin${result.paused.length === 1 ? "" : "s"}.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to pause all coins");
    } finally {
      setBusy(false);
    }
  }

  async function scanAllCoins() {
    setBusy(true);
    setError("");
    try {
      const result = await api.scanAllConfigs();
      const refreshed = await api.configs();
      setConfigs(refreshed);
      setConfig((current) => refreshed.find((item) => item.id === current?.id) ?? refreshed[0] ?? null);
      setMessage(`Started scanning ${result.started.length} coin${result.started.length === 1 ? "" : "s"}.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to start scanning all coins");
    } finally {
      setBusy(false);
    }
  }

  async function removeAllCoins() {
    setBusy(true);
    setError("");
    setConfirmRemoveAll(false);
    try {
      const result = await api.removeAllConfigs();
      const refreshed = await api.configs();
      setConfigs(refreshed);
      setConfig(refreshed[0] ?? null);
      setMessage(
        `Removed ${result.removed.length} coin${result.removed.length === 1 ? "" : "s"}.` +
          (result.skipped.length ? ` Kept ${result.skipped.length} with open positions.` : ""),
      );
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to remove all coins");
    } finally {
      setBusy(false);
    }
  }

  async function saveCredential(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      await api.saveCredential(apiKey, apiSecret);
      const refreshedConfigs = await api.configs();
      setConfigs(refreshedConfigs);
      setConfig((current) => (
        refreshedConfigs.find((item) => item.id === current?.id)
        ?? refreshedConfigs[0]
        ?? null
      ));
      setApiSecret("");
      setMessage("Credential encrypted and stored. Test the connection, then enable live trading for the account and save settings.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to save credential");
    }
  }

  async function changePassword(event: FormEvent) {
    event.preventDefault();
    setError("");
    if (newPassword !== confirmPassword) {
      setError("New password and confirmation do not match.");
      return;
    }
    try {
      await api.changePassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setMessage("Password changed successfully.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to change password");
    }
  }

  async function testConnection() {
    setError("");
    try {
      const result = await api.testConnection();
      setMessage(result.message);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Connection test failed");
    }
  }

  async function syncBalance() {
    if (!config) return;
    setError("");
    try {
      const result = await api.binanceBalance();
      setConfig({ ...config, paper_balance: String(result.balance) });
      setMessage(`Synced ${result.balance.toFixed(2)} USDT from Binance. Click Save to apply.`);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to fetch balance from Binance");
    }
  }

  async function saveDiscordAlerts(event: FormEvent) {
    event.preventDefault();
    if (!discordConfig) return;
    setError("");
    try {
      const saved = await api.saveDiscordAlerts({
        ...discordConfig,
        ...(discordWebhook.trim() ? { webhook_url: discordWebhook.trim() } : {}),
      });
      setDiscordConfig(saved);
      setDiscordWebhook("");
      setMessage("Discord alert settings saved.");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to save Discord alerts");
    }
  }

  async function testDiscordAlerts() {
    setError("");
    try {
      const result = await api.testDiscordAlerts();
      setMessage(result.message);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Discord alert test failed");
    }
  }

  const riskPreview = config ? buildRiskPreview(config) : null;

  return (
    <PageFrame title="Settings" description="Risk controls, strategy thresholds, and exchange access.">
      {(message || error) && (
        <div className={`mb-4 flex items-start gap-3 rounded-[var(--radius)] border p-3 text-sm ${error ? "border-[var(--negative)]/40 bg-[var(--negative)]/10 text-[#ff9b9b]" : "border-[var(--positive)]/40 bg-[var(--positive)]/10 text-[#8ce9b8]"}`}>
          {error ? <Warning size={18} /> : <ShieldCheck size={18} />}
          {error || message}
        </div>
      )}
      <div className="grid min-w-0 gap-4 xl:grid-cols-[1.2fr_0.8fr]">
        <Panel className="min-w-0">
          <PanelHeader
            title="Scanner coins"
            action={<span className="font-mono text-[10px] text-[var(--muted)]">{configs.filter((item) => item.is_running).length} active / {configs.length} total</span>}
          />
          <div className="flex flex-wrap items-center gap-2 border-b border-[var(--line)] p-4">
            <Button type="button" size="sm" variant="secondary" disabled={busy || !configs.length} onClick={() => void pauseAllCoins()}>
              Pause all
            </Button>
            <Button type="button" size="sm" variant="secondary" disabled={busy || !configs.length} onClick={() => void scanAllCoins()}>
              Scan all
            </Button>
            <Button type="button" size="sm" variant="secondary" disabled={busy || !configs.length} onClick={exportAllConfigs}>
              <DownloadSimple size={16} />Export all
            </Button>
            {isStaff && (
              <Button type="button" size="sm" variant="secondary" disabled={busy} onClick={triggerImportAll}>
                <UploadSimple size={16} />Import all
              </Button>
            )}
            <input
              ref={importAllInputRef}
              type="file"
              accept="application/json,.json"
              className="hidden"
              onChange={(event) => void handleImportAllFile(event)}
            />
            {isStaff && pendingImportAll && (
              <>
                <Button type="button" size="sm" variant="danger" disabled={busy} onClick={() => void confirmImportAll()}>
                  Confirm: import {pendingImportAll.length} coin{pendingImportAll.length === 1 ? "" : "s"}
                </Button>
                <Button type="button" size="sm" variant="ghost" onClick={() => setPendingImportAll(null)}>
                  Cancel
                </Button>
              </>
            )}
            {isStaff && (
              !confirmRemoveAll ? (
                <Button
                  type="button"
                  size="sm"
                  variant="danger"
                  disabled={busy || !configs.length}
                  onClick={() => setConfirmRemoveAll(true)}
                >
                  <Trash size={16} />Remove all
                </Button>
              ) : (
                <>
                  <Button type="button" size="sm" variant="danger" disabled={busy} onClick={() => void removeAllCoins()}>
                    Confirm: remove {configs.length} coin{configs.length === 1 ? "" : "s"}
                  </Button>
                  <Button type="button" size="sm" variant="ghost" onClick={() => setConfirmRemoveAll(false)}>
                    Cancel
                  </Button>
                </>
              )
            )}
          </div>
          {isStaff && (
            <div className="border-b border-[var(--line)] p-4">
              <form onSubmit={addCatalogSymbol} className="mb-3 flex flex-col gap-2 sm:flex-row">
                <input
                  aria-label="New catalog symbol"
                  className={inputClass}
                  value={newCatalogSymbol}
                  onChange={(event) => setNewCatalogSymbol(event.target.value.toUpperCase().replace(/\s/g, ""))}
                  placeholder="New symbol, e.g. ETHUSDT"
                  required
                />
                <Button variant="secondary" disabled={busy || !newCatalogSymbol.trim()}>
                  <Plus size={17} />Add to catalog
                </Button>
              </form>
              <form onSubmit={addCoin} className="flex flex-col gap-2 sm:flex-row">
                <select
                  aria-label="Coin to add"
                  className={inputClass}
                  value={newSymbol}
                  onChange={(event) => setNewSymbol(event.target.value)}
                  required
                >
                  <option value="" disabled>
                    Select a coin from the catalog
                  </option>
                  {catalog
                    .filter((entry) => !configs.some((item) => item.symbol === entry.symbol))
                    .map((entry) => (
                      <option key={entry.symbol} value={entry.symbol}>
                        {entry.symbol}
                      </option>
                    ))}
                </select>
                <Button disabled={busy || !newSymbol.trim()}>
                  <Plus size={17} />Add coin
                </Button>
              </form>
              <p className="mt-2 text-xs leading-5 text-[var(--muted)]">
                Add a new symbol to the catalog, then add it below. New coins copy the selected coin&apos;s strategy
                settings and stay paused until you click Scan. Regular users automatically get the same coins as
                admin and can only adjust strategy settings.
              </p>
            </div>
          )}
          <div className="border-b border-[var(--line)] p-4">
            {!isStaff && (
              <p className="text-xs leading-5 text-[var(--muted)]">
                Your coin list is managed by an admin and always matches theirs — you can adjust each coin&apos;s
                strategy settings below.
              </p>
            )}
            <div className="mt-4 grid gap-2 sm:grid-cols-2">
              {configs.map((item) => (
                <div
                  key={item.id}
                  className={`flex items-center gap-2 rounded-[var(--radius)] border p-2 ${config?.id === item.id ? "border-[var(--accent)] bg-[var(--accent)]/[0.05]" : "border-[var(--line)] bg-[var(--background)]"}`}
                >
                  <button
                    type="button"
                    onClick={() => { setConfig(item); setConfirmApplyAll(false); }}
                    className="min-w-0 flex-1 px-1 text-left"
                  >
                    <span className="flex items-center gap-1.5">
                      <span className="block truncate font-mono text-sm font-bold">{item.symbol}</span>
                    </span>
                    <span className={`text-[10px] font-bold uppercase tracking-[0.08em] ${item.is_running ? "text-[var(--positive)]" : "text-[var(--muted)]"}`}>
                      {item.is_running ? "Scanning" : "Paused"}
                    </span>
                  </button>
                  <Button type="button" size="sm" variant="secondary" disabled={busy} onClick={() => void toggleScan(item)}>
                    {item.is_running ? "Pause" : "Scan"}
                  </Button>
                  {isStaff && (
                    <Button
                      type="button"
                      size="icon"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void removeCoin(item)}
                      aria-label={`Remove ${item.symbol}`}
                      title={`Remove ${item.symbol}`}
                    >
                      <Trash size={16} />
                    </Button>
                  )}
                </div>
              ))}
            </div>
          </div>
          <PanelHeader title={config ? `${config.symbol} strategy` : "Strategy settings"} />
          {config ? (
            <form onSubmit={saveConfig} className="grid gap-5 p-4 sm:grid-cols-2">
              <Field label="Symbol">
                <input className={`${inputClass} font-mono text-[var(--muted)]`} value={config.symbol} readOnly />
              </Field>
              <Field label="Leverage">
                <input className={inputClass} type="number" min="1" max="125" value={config.leverage} onChange={(event) => setConfig({ ...config, leverage: Number(event.target.value) })} />
              </Field>
              <Field label="Strategy">
                <select className={inputClass} value={config.strategy_mode ?? "breakout_1h"} onChange={(event) => setConfig({ ...config, strategy_mode: event.target.value as BotConfig["strategy_mode"] })}>
                  <option value="breakout_1h">Breakout A | 24h | 2 x 5m | Lock 0.30%</option>
                  <option value="donchian_4h">Donchian 4h trend</option>
                </select>
              </Field>
              {config.strategy_mode === "breakout_1h" && (
                <p className="sm:col-span-2 text-xs leading-5 text-[var(--muted)]">
                  A uses 1h signals and two 5m closes beyond the 24h channel, and skips entries against BTC&apos;s 4h trend.
                  Positions size to constant stop risk (3.4% of base notional, capped at 1.5x) with a stop 60% wider than 2.5 ATR,
                  move the stop once to protect 0.30% plus accrued adverse funding, and hold until the stop or a 72h channel exit.
                </p>
              )}
              <Field label="Margin type">
                <select className={inputClass} value={config.margin_type} onChange={(event) => setConfig({ ...config, margin_type: event.target.value as "isolated" | "cross" })}>
                  <option value="isolated">Isolated</option>
                  <option value="cross">Cross</option>
                </select>
              </Field>
              <Field label="Paper balance (USDT)">
                <div className="flex gap-2">
                  <input className={inputClass} type="number" min="100" value={config.paper_balance} onChange={(event) => setConfig({ ...config, paper_balance: event.target.value })} />
                  <Button type="button" variant="secondary" onClick={syncBalance}>Sync from Binance</Button>
                </div>
                <span className="font-normal leading-5 text-[var(--muted)]">
                  Fetches your live Binance futures balance and fills this field. Save to apply it.
                </span>
              </Field>
              <Field label="Position margin (USDT)">
                <input
                  className={inputClass}
                  type="number"
                  min="1"
                  step="1"
                  value={config.position_margin_usdt ?? ""}
                  placeholder="Risk-based"
                  onChange={(event) => setConfig({
                    ...config,
                    position_margin_usdt: event.target.value || null,
                  })}
                />
                <span className="font-normal leading-5 text-[var(--muted)]">
                  Account-wide: applies to every scanner coin.{" "}
                  {config.position_margin_usdt
                    ? `${config.position_margin_usdt} USDT margin creates about ${(Number(config.position_margin_usdt) * config.leverage).toFixed(2)} USDT notional at x${config.leverage}.`
                    : "Leave empty to size positions from risk percentage and stop distance."}
                </span>
              </Field>
              <Field label="Maximum open positions">
                <input
                  className={inputClass}
                  type="number"
                  min="1"
                  max="20"
                  value={config.max_open_positions}
                  onChange={(event) => setConfig({
                    ...config,
                    max_open_positions: Number(event.target.value),
                  })}
                />
                <span className="font-normal leading-5 text-[var(--muted)]">
                  Account-wide limit shared by every scanned coin.
                </span>
              </Field>
              <Field label="Risk per trade (%)">
                <input className={inputClass} type="number" min="0.1" max="10" step="0.1" value={config.risk_per_trade_percent} onChange={(event) => setConfig({ ...config, risk_per_trade_percent: event.target.value })} />
              </Field>
              <div className="sm:col-span-2">
                <Toggle
                  label="Daily loss limit enabled"
                  checked={config.daily_loss_limit_enabled ?? true}
                  onChange={(value) => setConfig({ ...config, daily_loss_limit_enabled: value })}
                />
              </div>
              <Field label="Max daily loss (%)">
                <input
                  className={inputClass}
                  type="number"
                  min="0"
                  max="20"
                  step="0.1"
                  disabled={!config.daily_loss_limit_enabled}
                  value={config.max_daily_loss_percent}
                  onChange={(event) => setConfig({ ...config, max_daily_loss_percent: event.target.value })}
                />
                <span className="font-normal leading-5 text-[var(--muted)]">
                  Blocks new entries once today&apos;s realized loss reaches this % of paper balance.
                </span>
              </Field>
              <Toggle label="Enable LONG" checked={config.enable_long} onChange={(value) => setConfig({ ...config, enable_long: value })} />
              <Toggle label="Enable SHORT" checked={config.enable_short} onChange={(value) => setConfig({ ...config, enable_short: value })} />

              <div className="sm:col-span-2">
                <Toggle
                  label="Live trading for all scanner coins"
                  checked={config.live_mode_requested}
                  disabled={!config.live_trading_available && !config.live_mode_requested}
                  onChange={(value) => setConfig({ ...config, live_mode_requested: value })}
                />
                <p className="mt-2 text-xs leading-5 text-[var(--muted)]">
                  Applies to new entries across the account after saving. Existing positions keep their original mode. {config.live_trading_message}
                </p>
              </div>
              <div className="sm:col-span-2">
                {riskPreview && (
                  <div className="mb-4 grid gap-3 rounded-[var(--radius)] border border-[var(--line)] bg-[var(--background)] p-3 sm:grid-cols-4">
                    <PreviewStat label="Notional" value={`${riskPreview.notional} USDT`} />
                    <PreviewStat label="Margin" value={`${riskPreview.margin} USDT`} />
                    <PreviewStat label="Stop loss" value={`${riskPreview.stopLoss} USDT`} />
                    <PreviewStat label="Daily capacity" value={`${riskPreview.dailyLosses} losses`} />
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2">
                  <Button disabled={busy}><FloppyDisk size={17} />Save configuration</Button>
                  {configs.length > 1 && !confirmApplyAll && (
                    <Button type="button" variant="secondary" disabled={busy} onClick={() => setConfirmApplyAll(true)}>
                      Apply to all coins
                    </Button>
                  )}
                  <Button type="button" variant="secondary" disabled={busy} onClick={exportConfig}>
                    <DownloadSimple size={17} />Export config
                  </Button>
                  <Button type="button" variant="secondary" disabled={busy} onClick={triggerImport}>
                    <UploadSimple size={17} />Import config
                  </Button>
                  <input
                    ref={importInputRef}
                    type="file"
                    accept="application/json,.json"
                    className="hidden"
                    onChange={(event) => void handleImportFile(event)}
                  />
                  {confirmApplyAll && (
                    <>
                      <Button type="button" variant="danger" disabled={busy} onClick={() => void applyToAll()}>
                        Confirm: overwrite {configs.length - 1} coin{configs.length > 2 ? "s" : ""}
                      </Button>
                      <Button type="button" variant="ghost" onClick={() => setConfirmApplyAll(false)}>
                        Cancel
                      </Button>
                    </>
                  )}
                </div>
              </div>
            </form>
          ) : (
            <div className="p-8 text-center text-sm text-[var(--muted)]">
              Add a USDT futures coin to create its scanner configuration.
            </div>
          )}
        </Panel>

        <div className="grid min-w-0 content-start gap-4">
          <Panel className="min-w-0">
            <PanelHeader title="Change password" />
            <form onSubmit={changePassword} className="grid gap-4 p-4">
              <Field label="Current password">
                <input
                  className={inputClass}
                  type="password"
                  autoComplete="current-password"
                  value={currentPassword}
                  onChange={(event) => setCurrentPassword(event.target.value)}
                  required
                />
              </Field>
              <Field label="New password">
                <input
                  className={inputClass}
                  type="password"
                  autoComplete="new-password"
                  minLength={8}
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                  required
                />
              </Field>
              <Field label="Confirm new password">
                <input
                  className={inputClass}
                  type="password"
                  autoComplete="new-password"
                  minLength={8}
                  value={confirmPassword}
                  onChange={(event) => setConfirmPassword(event.target.value)}
                  required
                />
              </Field>
              <div className="flex flex-wrap gap-2">
                <Button><LockKey size={17} />Update password</Button>
              </div>
            </form>
          </Panel>
          <Panel className="min-w-0">
            <PanelHeader title="Binance API credential" />
            <form onSubmit={saveCredential} className="grid gap-4 p-4">
              <p className="text-sm leading-6 text-[var(--muted)]">
                Use a restricted Futures key with withdrawals disabled. The API secret is encrypted at rest and never returned.
              </p>
              <Field label="API key">
                <input className={inputClass} autoComplete="off" value={apiKey} onChange={(event) => setApiKey(event.target.value)} required />
              </Field>
              <Field label="API secret">
                <input className={inputClass} type="password" autoComplete="new-password" value={apiSecret} onChange={(event) => setApiSecret(event.target.value)} required />
              </Field>
              <div className="flex flex-wrap gap-2">
                <Button><Key size={17} />Store credential</Button>
                <Button type="button" variant="secondary" onClick={testConnection}>Test connection</Button>
              </div>
            </form>
          </Panel>
          <Panel className="min-w-0 border-[var(--accent)]/30 bg-[var(--accent)]/[0.04]">
            <div className="p-4">
              <p className="font-semibold text-[var(--accent)]">Live trading safety lock</p>
              <p className="mt-2 text-sm leading-6 text-[var(--muted)]">
                Live mode requires ENABLE_LIVE_TRADING=true on the server, an active credential, and explicit user opt-in. This deployment reports{" "}
                <strong className="text-[var(--text)]">{config?.live_trading_available ? "ready" : "locked"}</strong>.
                {config ? ` ${config.live_trading_message}` : ""}
              </p>
            </div>
          </Panel>
          <Panel className="min-w-0">
            <PanelHeader title="Discord alerts" />
            <form onSubmit={saveDiscordAlerts} className="grid gap-4 p-4">
              <Field label="Webhook URL">
                <input
                  className={inputClass}
                  type="password"
                  autoComplete="off"
                  placeholder={discordConfig?.webhook_configured ? "Configured. Leave blank to keep current webhook." : "Discord webhook URL"}
                  value={discordWebhook}
                  onChange={(event) => setDiscordWebhook(event.target.value)}
                />
              </Field>
              {discordConfig && (
                <>
                  <Toggle
                    label="Enable Discord alerts"
                    checked={discordConfig.is_enabled}
                    onChange={(value) => setDiscordConfig({ ...discordConfig, is_enabled: value })}
                  />
                  <div className="grid gap-3 sm:grid-cols-3">
                    <Toggle
                      label="Info"
                      checked={discordConfig.notify_info}
                      onChange={(value) => setDiscordConfig({ ...discordConfig, notify_info: value })}
                    />
                    <Toggle
                      label="Warning"
                      checked={discordConfig.notify_warning}
                      onChange={(value) => setDiscordConfig({ ...discordConfig, notify_warning: value })}
                    />
                  <Toggle
                    label="Error"
                    checked={discordConfig.notify_error}
                    onChange={(value) => setDiscordConfig({ ...discordConfig, notify_error: value })}
                  />
                </div>
                  <Toggle
                    label="Coin added/removed from scanner"
                    checked={discordConfig.notify_scanner_changes}
                    onChange={(value) => setDiscordConfig({ ...discordConfig, notify_scanner_changes: value })}
                  />
                  <Toggle
                    label="Escalate repeated errors"
                    checked={discordConfig.error_escalation_enabled}
                    onChange={(value) => setDiscordConfig({ ...discordConfig, error_escalation_enabled: value })}
                  />
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field label="Repeat threshold">
                      <input
                        className={inputClass}
                        type="number"
                        min="2"
                        max="20"
                        value={discordConfig.error_escalation_threshold}
                        onChange={(event) => setDiscordConfig({ ...discordConfig, error_escalation_threshold: Number(event.target.value) })}
                      />
                    </Field>
                    <Field label="Window minutes">
                      <input
                        className={inputClass}
                        type="number"
                        min="1"
                        max="240"
                        value={discordConfig.error_escalation_window_minutes}
                        onChange={(event) => setDiscordConfig({ ...discordConfig, error_escalation_window_minutes: Number(event.target.value) })}
                      />
                    </Field>
                  </div>
                </>
              )}
              <div className="flex flex-wrap gap-2">
                <Button disabled={!discordConfig}>Save alerts</Button>
                <Button type="button" variant="secondary" disabled={!discordConfig?.webhook_configured} onClick={testDiscordAlerts}>
                  Test Discord
                </Button>
              </div>
            </form>
          </Panel>
        </div>
      </div>
    </PageFrame>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return <label className="grid gap-2 text-xs font-semibold text-[var(--muted)]">{label}{children}</label>;
}

function Toggle({ label, checked, disabled = false, onChange }: { label: React.ReactNode; checked: boolean; disabled?: boolean; onChange: (value: boolean) => void }) {
  return (
    <label className={`flex h-11 items-center justify-between rounded-[var(--radius)] border border-[var(--line)] bg-[var(--background)] px-3 text-sm font-semibold ${disabled ? "opacity-50" : ""}`}>
      {label}
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(event) => onChange(event.target.checked)} className="size-4 accent-[var(--accent)]" />
    </label>
  );
}

function PreviewStat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-[10px] uppercase tracking-[0.1em] text-[var(--muted)]">{label}</p>
      <p className="mt-1 font-mono text-sm font-bold">{value}</p>
    </div>
  );
}

function buildRiskPreview(config: BotConfig) {
  const leverage = Math.max(Number(config.leverage) || 1, 1);
  const paperBalance = Math.max(Number(config.paper_balance) || 0, 0);
  const riskPercent = Math.max(Number(config.risk_per_trade_percent) || 0, 0);
  const dailyLossPercent = Math.max(Number(config.max_daily_loss_percent) || 0, 0);
  const fixedMargin = Number(config.position_margin_usdt || 0);
  const margin = fixedMargin > 0 ? fixedMargin : paperBalance * riskPercent / 100;
  const notional = margin * leverage;
  const stopLoss = fixedMargin > 0
    ? (config.strategy_mode === "breakout_1h" ? notional * 0.034 : margin * 0.20)
    : paperBalance * riskPercent / 100;
  const dailyLoss = paperBalance * dailyLossPercent / 100;
  const dailyLosses = stopLoss > 0 ? Math.floor(dailyLoss / stopLoss) : 0;
  return {
    margin: margin.toFixed(2),
    notional: notional.toFixed(2),
    stopLoss: stopLoss.toFixed(2),
    dailyLosses: String(dailyLosses),
  };
}
