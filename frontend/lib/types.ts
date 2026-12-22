export interface BotConfig {
  id: number;
  symbol: string;
  timeframe_signal: string;
  timeframe_trend: string;
  strategy_mode: "classic" | "breakout_1h" | "donchian_4h";
  leverage: number;
  margin_type: "isolated" | "cross";
  risk_per_trade_percent: string;
  daily_loss_limit_enabled: boolean;
  max_daily_loss_percent: string;
  max_margin_loss_percent: string;
  entry_score_threshold: number;
  max_open_positions: number;
  adx_min: string;
  adx_period: number;
  atr_multiplier_sl: string;
  atr_multiplier_tp: string;
  use_trailing_stop: boolean;
  trailing_atr_multiplier: string;
  tp3_trailing_percent: string;
  enable_long: boolean;
  enable_short: boolean;
  require_trend_alignment: boolean;
  require_open_interest_confirmation: boolean;
  require_volume_confirmation: boolean;
  auto_regime_enabled: boolean;
  confidence_leverage_enabled: boolean;
  min_effective_leverage: number;
  block_choppy_entries: boolean;
  block_sideway_entries: boolean;
  use_closed_candle_confirmation: boolean;
  pullback_entry_enabled: boolean;
  max_entry_distance_atr: string;
  extended_move_lookback_candles: number;
  extended_move_min_pct: string;
  macro_extension_max_pct: string;
  long_window_move_lookback_candles: number;
  long_window_move_min_pct: string;
  short_rsi_oversold_max: string;
  is_running: boolean;
  auto_registered: boolean;
  top_mover_side: "gainer" | "loser" | null;
  live_mode_requested: boolean;
  live_trading_available: boolean;
  live_trading_message: string;
  paper_balance: string;
  position_margin_usdt: string | null;
  early_exit_min_conditions: number;
  early_exit_grace_candles: number;
  early_exit_min_loss_percent: number;
  require_confirmed_higher_tf: boolean;
  require_ma7_slope_confirmation: boolean;
  require_funding_confirmation: boolean;
  sl_cooldown_candles: number;
  max_consecutive_losses: number;
  circuit_breaker_hours: string;
  auto_suppress_losing_tags: boolean;
  auto_suppress_losing_symbols: boolean;
  min_confidence_to_trade: number;
  allow_grade_d_entries: boolean;
}

export interface Candle {
  timestamp: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  delta: number;
  cvd: number;
  ma7: number;
  ma25: number;
  ma99: number;
}

export type TrendState =
  | "SIDEWAY"
  | "EARLY_UPTREND"
  | "CONFIRMED_UPTREND"
  | "WEAK_UPTREND"
  | "EARLY_DOWNTREND"
  | "CONFIRMED_DOWNTREND"
  | "WEAK_DOWNTREND";

export interface MarketSnapshot {
  id: number;
  symbol: string;
  timeframe: string;
  price: string;
  ma7: string;
  ma25: string;
  ma99: string;
  delta: string;
  cvd: string;
  open_interest: string;
  open_interest_change_percent: string;
  funding_rate: string;
  top_trader_account_ratio: string;
  top_trader_position_ratio: string;
  adx: string;
  atr: string;
  volume: string;
  volume_ma20: string;
  trend: TrendState;
  created_at: string;
  payload: {
    trend_state: TrendState;
    trend_1h: TrendState;
    signal: "LONG" | "SHORT" | "NO_TRADE";
    long_score: number;
    short_score: number;
    risk_multiplier: number;
    reasons: string[];
    trend_reasons?: string[];
    higher_timeframe_bias?: {
      signal_state: TrendState;
      higher_state: TrendState;
      alignment: "aligned" | "counter";
      reasons: string[];
    };
    regime?: string;
    regime_label?: string;
    regime_notes?: string[];
    confidence_score?: number;
    effective_leverage?: number;
    leverage_factor?: number;
    tp_r_multiple?: number;
    sideways_reasons?: string[];
    open_interest_change_available?: boolean;
    statistics_period?: string;
    candles: Candle[];
    market_history?: {
      created_at: string;
      price: number;
      open_interest: number;
      funding_rate: number;
    }[];
  };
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
    trend_timeframe?: string;
    candles?: Candle[];
    signal?: "LONG" | "SHORT" | "NO_TRADE";
    trend_state?: TrendState;
    higher_timeframe_bias?: {
      signal_state: TrendState;
      higher_state: TrendState;
      alignment: "aligned" | "counter";
      reasons: string[];
    };
    reasons?: string[];
    trend_reasons?: string[];
    regime?: string;
    regime_label?: string;
    regime_notes?: string[];
    confidence_score?: number;
    trade_grade?: string;
    effective_leverage?: number;
    tp_r_multiple?: number;
    metrics?: {
      price?: number;
      adx?: number;
      atr?: number;
      volume?: number;
      volume_ma20?: number;
      open_interest?: number;
      open_interest_change_percent?: number;
      funding_rate?: number;
    };
  };
  is_paper: boolean;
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

export interface TradeSnapshot {
  id: number;
  trade: number;
  price: string;
  delta: string;
  cvd: string;
  open_interest: string;
  open_interest_change_percent: string;
  funding_rate: string;
  top_trader_account_ratio: string;
  top_trader_position_ratio: string;
  volume: string;
  volume_ma20: string | null;
  created_at: string;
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

export interface TopMover {
  symbol: string;
  price: number;
  price_change_percent: number;
  price_change: number;
  high: number;
  low: number;
  volume: number;
  quote_volume: number;
}

export interface TopMoversResult {
  gainers: TopMover[];
  losers: TopMover[];
}

export interface AutoScannerSettings {
  enabled: boolean;
  top_n: number;
  quote_asset: string;
  last_synced_at: string | null;
}

export interface AutoScannerSyncResult {
  added: string[];
  removed: string[];
  skipped: string[];
  ignored_new_listings: string[];
}

export interface OpportunityItem {
  symbol: string;
  timeframe: string;
  signal: "LONG" | "SHORT" | "NO_TRADE";
  score: number;
  grade: "A" | "B" | "C" | "D";
  confidence_score: number;
  regime: string;
  regime_label: string;
  trend: string;
  higher_trend: string;
  alignment: "aligned" | "counter" | "unknown";
  long_score: number;
  short_score: number;
  delta: number;
  cvd: number;
  open_interest: number;
  open_interest_change_percent: number;
  is_running: boolean;
  is_stale: boolean;
  age_seconds: number | null;
  reasons: string[];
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

export type BacktestStrategy =
  | "configured" | "trend" | "with_reversals" | "ma25_reclaim"
  | "balanced" | "flexible_pullback" | "long_15m" | "two_candle_long" | "two_candle_trend_long"
  | "two_candle_short" | "two_candle_trend_short" | "flex_1h_limit" | "breakout_1h" | "donchian_4h";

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

export type DiagnosticsMode = "all" | "paper" | "live";
export type DiagnosticsWindow = "1h" | "4h" | "24h";

export interface DiagnosticsGateRow {
  gate: string;
  blocked: number;
  resolved: number;
  would_win_pct: number | null;
  would_lose_pct: number | null;
  undecided_pct: number | null;
  net_r: number | null;
  low_sample: boolean;
}

export interface DiagnosticsTradeRow {
  label: string;
  trades: number;
  win_rate: number | null;
  avg_r: number | null;
  expectancy_r: number | null;
  low_sample: boolean;
}

export interface ExcursionPoint {
  id: number;
  symbol: string;
  side: string;
  mfe_r: number;
  mae_r: number;
  r: number | null;
  outcome: "win" | "loss" | "flat";
  close_reason: string;
}

export type LevelSweepPopulation = "all" | "taken";

export interface LevelSweepCell {
  stop_atr: number;
  target_r: number;
  samples: number;
  decided: number;
  win_rate: number | null;
  ambiguous_pct: number | null;
  open_pct: number | null;
  expectancy_r: number | null;
  worst_case_r: number | null;
  low_sample: boolean;
}

export interface LevelSweep {
  window: DiagnosticsWindow;
  population: LevelSweepPopulation;
  min_sample: number;
  stops_atr: number[];
  targets_r: number[];
  fee_round_trip_pct: number;
  samples: number;
  skipped_no_atr: number;
  cells: LevelSweepCell[];
  best: { stop_atr: number; target_r: number } | null;
}

export interface Diagnostics {
  range: { start: string; end: string };
  mode: DiagnosticsMode;
  window: DiagnosticsWindow;
  min_sample: number;
  gates: DiagnosticsGateRow[];
  baseline: DiagnosticsGateRow | null;
  calibration: { by_score_bucket: DiagnosticsTradeRow[]; by_grade: DiagnosticsTradeRow[] };
  expectancy: { by_tag: DiagnosticsTradeRow[]; by_regime_side: DiagnosticsTradeRow[] };
  exit_quality: {
    trades_with_excursion: number;
    avg_giveback_r: number | null;
    stopped_trades: number;
    stopped_after_favorable_pct: number | null;
    winners_avg_mae_r: number | null;
    losers_avg_mfe_r: number | null;
    low_sample: boolean;
    points: ExcursionPoint[];
  };
  data_notes: {
    decisions_total: number;
    trades_total: number;
    excursion_granularity: string;
    score_metric: string;
  };
}
