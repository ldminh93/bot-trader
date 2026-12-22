export interface BotConfig {
  id: number;
  symbol: string;
  strategy_mode: "breakout_1h" | "donchian_4h";
  leverage: number;
  margin_type: "isolated" | "cross";
  risk_per_trade_percent: string;
  daily_loss_limit_enabled: boolean;
  max_daily_loss_percent: string;
  max_open_positions: number;
  enable_long: boolean;
  enable_short: boolean;
  is_running: boolean;
  admin_mirrored?: boolean;
  live_mode_requested: boolean;
  live_trading_available: boolean;
  live_trading_message: string;
  paper_balance: string;
  position_margin_usdt: string | null;
}

export interface Candle {
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  delta?: number;
  cvd?: number;
  ma7?: number;
  ma25?: number;
  ma99?: number;
}

export interface MarketSnapshot {
  symbol: string;
  timeframe: string;
  strategy_mode: "breakout_1h" | "donchian_4h";
  strategy_label: string;
  price: string;
  atr: string | null;
  atr_ratio: number | null;
  entry_high: number | null;
  entry_low: number | null;
  exit_high: number | null;
  exit_low: number | null;
  entry_channel: number;
  exit_channel: number;
  bias_4h: "LONG" | "SHORT" | null;
  btc_bias_4h: "LONG" | "SHORT" | null;
  funding_rate: string;
  created_at: string;
  candles: Candle[];
}

export interface Trade {
  id: number;
  symbol: string;
  side: "LONG" | "SHORT";
  status: "OPEN" | "CLOSED" | "CANCELLED";
  entry_price: string;
  exit_price: string | null;
  quantity: string;
  remaining_quantity: string;
  leverage: number;
  stop_loss: string;
  take_profit_1: string;
  take_profit_2: string;
  take_profit_3: string;
  realized_pnl: string;
  unrealized_pnl: string;
  pnl_percent: string;
  open_reason: string;
  close_reason: string;
  setup_tags: string[];
  replay_payload: {
    entry_timeframe?: string;
    candles?: Candle[];
    reasons?: string[];
    signal?: string;
    regime_label?: string;
    regime_notes?: string[];
    confidence_score?: number;
    trade_grade?: string;
    effective_leverage?: number;
    tp_r_multiple?: number;
    higher_timeframe_bias?: {
      signal_state?: string;
      higher_state?: string;
      alignment?: string;
      reasons?: string[];
    };
  };
  is_paper: boolean;
  profit_lock_moved?: boolean;
  opened_at: string;
  closed_at: string | null;
}

export interface PaginatedTrades {
  results: Trade[];
  count: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface AnalyticsBucket {
  label: string;
  trades: number;
  win_rate: number;
  realized_pnl: number;
  average_realized_pnl: number;
}

export interface SymbolAnalyticsBucket extends AnalyticsBucket {
  recent_win_rate: number;
  recent_trades: number;
  profit_factor: number | null;
  average_win: number;
  average_loss: number;
  best_trade: number;
  worst_trade: number;
  avg_hold_minutes: number;
  long_trades: number;
  long_win_rate: number;
  long_pnl: number;
  short_trades: number;
  short_win_rate: number;
  short_pnl: number;
}

export interface BlockReasonStat {
  reason: string;
  count: number;
  symbols: string[];
  last_seen: string;
}

export interface LiveSyncRow {
  symbol: string;
  is_running: boolean;
  live_mode_requested: boolean;
  bot_open: boolean;
  bot_trade_id: number | null;
  bot_is_paper: boolean | null;
  exchange_open: boolean;
  exchange_quantity: string;
  status: "synced" | "mismatch" | "auto_closed" | "paper_open" | "unknown" | "not_checked";
  detail: string;
}

export interface LiveSyncHealth {
  enabled: boolean;
  credential_ready: boolean;
  mismatches: number;
  healed: number;
  rows: LiveSyncRow[];
}

export interface KillSwitchResult {
  stopped: number;
  closed: string[];
  errors: { symbol: string; detail: string }[];
}

export interface PauseAllResult {
  paused: string[];
}

export interface ScanAllResult {
  started: string[];
}

export interface RemoveAllResult {
  removed: string[];
  skipped: string[];
}

export interface DiscordAlertConfig {
  is_enabled: boolean;
  notify_info: boolean;
  notify_warning: boolean;
  notify_error: boolean;
  notify_scanner_changes: boolean;
  error_escalation_enabled: boolean;
  error_escalation_threshold: number;
  error_escalation_window_minutes: number;
  webhook_configured: boolean;
}

export interface BacktestTrade {
  side: "LONG" | "SHORT";
  entry_price: number;
  exit_price: number;
  realized_pnl: number;
  pnl_percent: number;
  opened_at_ms: number;
  closed_at_ms: number;
  close_reason: string;
  setup_tags: string[];
}

export type BacktestStrategy = "breakout_1h" | "donchian_4h";

export interface BacktestResult {
  summary: {
    trades: number;
    win_rate: number;
    realized_pnl: number;
    total_profit: number;
    profit_factor: number | null;
    max_closed_trade_drawdown_percent: number;
  };
  assumptions: { symbol: string; start_ms: number; end_ms: number; execution_interval: string };
  by_year?: { year: string; trades: number; wins: number; pnl: number }[];
  top_entry_blocks: { reason: string; candles: number }[];
  trades: BacktestTrade[];
}

export interface BotLog {
  id: number;
  symbol: string;
  level: "INFO" | "WARNING" | "ERROR";
  category: "TRADE" | "SCANNER" | "SYSTEM";
  message: string;
  created_at: string;
}

export interface TradeStats {
  realized_pnl: number;
  unrealized_pnl: number;
  total_profit: number;
  trades: number;
  win_rate: number;
  average_pnl_percent: number;
  current_balance: number;
  peak_balance: number;
  drawdown_pct: number;
  daily: { day: string; pnl: number }[];
  analytics: {
    by_symbol: SymbolAnalyticsBucket[];
    by_side: AnalyticsBucket[];
    by_hour: AnalyticsBucket[];
    by_close_reason: AnalyticsBucket[];
    by_setup_tag: AnalyticsBucket[];
    by_grade: AnalyticsBucket[];
  };
  block_reasons: BlockReasonStat[];
}

export interface CurrentUser {
  is_staff: boolean;
}

export interface CoinCatalogEntry {
  symbol: string;
  created_at: string;
}

export interface UserPerformanceEntry {
  id: number;
  username: string;
  email: string;
  is_active: boolean;
  total_trades: number;
  win_rate: number | null;
  total_profit: number;
}

export interface UserPerformanceResult {
  results: UserPerformanceEntry[];
}
