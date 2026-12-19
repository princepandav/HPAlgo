import { webClient } from './client'

export interface TimeMachineExpirySlot {
  expiry: string
  expiry_db: string
  expiry_date: string
  tier: 'WEEKLY' | 'MONTHLY' | 'QUARTERLY'
  roles: string[]
  dte: number
  lot_size: number
  futures_symbol?: string | null
  forward_price: number
}

export interface TimeMachineHorizonStats {
  expiry: string
  tier: string
  roles: string[]
  dte: number
  raw_ce_oi: number
  raw_pe_oi: number
  ce_delta_oi?: number
  pe_delta_oi?: number
  ce_session_chg_oi?: number
  pe_session_chg_oi?: number
  seller_ce_oi: number
  seller_pe_oi: number
  ce_seated_cr: number
  pe_seated_cr: number
  net_seated_cr: number
  raw_pcr: number
  seated_pcr: number
}

export interface MatrixTierCell {
  expiry: string
  tier: string
  dte: number
  ce_oi: number
  pe_oi: number
  ce_delta_oi: number
  pe_delta_oi: number
  ce_ltp: number
  pe_ltp: number
  ce_avg_entry: number
  pe_avg_entry: number
  ce_seated_cr: number
  pe_seated_cr: number
  ce_purity: number
  pe_purity: number
  ce_state: string
  pe_state: string
}

export interface MatrixStrikeRow {
  strike: number
  distance_from_spot: number
  moneyness: string
  raw_ce_oi: number
  raw_pe_oi: number
  ce_delta_oi?: number
  pe_delta_oi?: number
  ce_session_chg_oi?: number
  pe_session_chg_oi?: number
  seller_ce_oi: number
  seller_pe_oi: number
  eliminated_buyer_ce_oi: number
  eliminated_buyer_pe_oi: number
  ce_seated_cr: number
  pe_seated_cr: number
  net_seated_cr: number
  total_seated_cr: number
  ce_margin_cr: number
  pe_margin_cr: number
  ce_premium_cr: number
  pe_premium_cr: number
  net_gex_cr: number
  net_dex_cr: number
  by_tier: Record<string, MatrixTierCell>
  fund_role: string
  ce_state: string
  pe_state: string
  ce_seller_purity: number
  pe_seller_purity: number
}

export interface TimeMachineTimestamp {
  ts: number
  iso: string
  label: string
  spot_price: number
  expiries: number
  strike_rows: number
}

export interface RolloverSignal {
  timestamp: string
  strike: number
  option_type: string
  from_expiry: string
  from_tier: string
  to_expiry: string
  to_tier: string
  oi_shed: number
  oi_added: number
  capital_shifted_cr: number
  confidence: number
}

export interface StateTransitionEvent {
  timestamp: string
  underlying: string
  expiry: string
  expiry_tier: string
  strike: number
  option_type: string
  prev_state: string
  new_state: string
  spot_price: number
  option_price: number
  oi: number
  delta_oi: number
  delta_price: number
  seller_purity: number
  seated_capital_cr: number
  reason: string
}

export interface BackfillStatus {
  running: boolean
  phase: string
  wings_pending: boolean
  contracts_fetched?: number
  total_contracts?: number
}

export interface ChartSpotLevels {
  spot_price: number
  atm_strike: number
  primary_put_fortress: number
  primary_call_fortress: number
  seated_range_low: number
  seated_range_high: number
  max_pain_strike?: number
  max_pain_raw?: number
  max_pain_seller?: number
  atm_straddle?: number
  expected_high?: number
  expected_low?: number
  regime_verdict: string
}

export interface ValidationIssue {
  severity: 'WARN' | 'CRITICAL'
  scope: string
  code: string
  title: string
  detail: string
}

export interface DataHealthReport {
  status: 'OK' | 'WARN' | 'CRITICAL'
  source: string
  checked_at?: string
  persisted: boolean
  summary: string
  stats?: Record<string, number>
  issues: ValidationIssue[]
}

export interface StorageInfo {
  mode: 'HYBRID' | 'DB' | 'MEMORY'
  source: string
  db_enabled: boolean
  db_persisted: boolean
  db_bars_loaded?: number
  db_rows_written?: number
  db_oi_bars?: number
  ram_oi_bars?: number
  cached_days?: string[]
}

export interface ChartPatch {
  interval: '1m' | '3m' | '5m'
  current_expiry: string
  bucket_ts: number
  rejected?: boolean
  candle?: SpotCandleBar
  strikes?: number[]
  spot_levels?: ChartSpotLevels
  ladder_bucket?: ChartLadderBucket
  data_health?: DataHealthReport
}

export interface OITimeMachineResponse {
  status: 'success' | 'error'
  message?: string
  timestamp?: string
  underlying?: string
  exchange?: string
  spot_price?: number
  fut_price?: number
  atm_strike?: number
  is_time_travel?: boolean
  expiries?: TimeMachineExpirySlot[]
  summary?: {
    total_raw_ce_oi: number
    total_raw_pe_oi: number
    total_seller_ce_oi: number
    total_seller_pe_oi: number
    total_buyer_eliminated_oi: number
    buyer_noise_pct: number
    total_ce_seated_cr: number
    total_pe_seated_cr: number
    net_seated_bias_cr: number
    seated_pcr: number
    raw_pcr: number
    max_pain_strike: number
    max_pain_raw?: number
    max_pain_seller?: number
    primary_put_fortress: number
    primary_call_fortress: number
    seated_range_low: number
    seated_range_high: number
    magnet_pin_strike: number
    trapped_put_strikes: number[]
    trapped_call_strikes: number[]
    regime_verdict: string
  }
  horizon_summary?: Record<string, TimeMachineHorizonStats>
  strike_rows?: MatrixStrikeRow[]
  rollovers?: RolloverSignal[]
  transitions?: StateTransitionEvent[]
  timestamps?: TimeMachineTimestamp[]
  chart_patch?: ChartPatch
  backfill_status?: BackfillStatus
  universe_size?: number
  data_health?: DataHealthReport
  storage?: StorageInfo
}

export interface StrikeLegState {
  expiry: string
  expiry_tier: string
  dte: number
  strike: number
  option_type: 'CE' | 'PE'
  symbol: string
  oi: number
  delta_oi: number
  session_delta_oi: number
  option_price: number
  spot_price: number
  seated_avg_opt_price: number
  seated_avg_spot: number
  seller_pnl_per_unit: number
  seller_mtm_cr: number
  churn_ratio: number
  seller_purity: number
  effective_seller_oi: number
  buyer_eliminated_oi: number
  seated_capital_score_cr: number
  dwell_bars: number
  spot_visit_count: number
  peak_oi: number
  peak_opt_price: number
  state: string
  state_reason: string
}

export interface StrikeTimelinePoint {
  ts: number
  iso: string
  label: string
  expiry: string
  expiry_tier: string
  spot_price: number
  fut_price: number
  ce_oi: number
  pe_oi: number
  ce_ltp: number
  pe_ltp: number
  ce_vol: number
  pe_vol: number
}

export interface StrikeDetailsResponse {
  status: 'success' | 'error'
  message?: string
  strike?: number
  underlying?: string
  states?: StrikeLegState[]
  timeline?: StrikeTimelinePoint[]
  transitions?: StateTransitionEvent[]
}

export interface SpotCandleBar {
  ts: number
  iso: string
  label: string
  time_only?: string
  trading_date: string
  open: number
  high: number
  low: number
  close: number
  volume: number
  total_ce_oi: number
  total_pe_oi: number
  ce_chg_total: number
  pe_chg_total: number
  candle_ce_doi: number
  candle_pe_doi: number
  net_candle_doi: number
  has_oi: boolean
}

export interface CandleStrikeRow {
  ce_oi: number
  pe_oi: number
  ce_chg: number
  pe_chg: number
  ce_bar_doi: number
  pe_bar_doi: number
  seller_ce_oi: number
  seller_pe_oi: number
  ce_ltp?: number
  pe_ltp?: number
}

export interface ChartLadderBucket {
  ts: number
  label: string
  spot_price: number
  atm_strike: number
  total_ce_oi: number
  total_pe_oi: number
  ce_chg_total: number
  pe_chg_total: number
  candle_ce_doi: number
  candle_pe_doi: number
  strikes: Record<string, CandleStrikeRow>
}

export interface ExpiryCoverage {
  has_data: boolean
  has_spot: boolean
  covered_from_ts: number | null
  covered_to_ts: number | null
  earliest_ts: number | null
  latest_ts: number | null
  earliest_label?: string | null
  latest_label?: string | null
  candle_count: number
  oi_bar_count: number
  exhausted_left: boolean
}

export interface OITimeMachineChartResponse {
  status: 'success' | 'error'
  message?: string
  underlying?: string
  exchange?: string
  underlying_exchange?: string
  current_expiry?: string
  available_expiries?: TimeMachineExpirySlot[]
  coverage?: ExpiryCoverage
  prepended_count?: number
  rate_limited?: boolean
  interval: '1m' | '3m' | '5m'
  expiry_tier: 'CURRENT' | 'ALL' | 'WEEKLY' | 'MONTHLY' | 'QUARTERLY' | 'SELECTED'
  candles: SpotCandleBar[]
  strikes: number[]
  ladder_by_ts: Record<string, ChartLadderBucket>
  spot_levels?: ChartSpotLevels
  backfill_status?: BackfillStatus
  data_health?: DataHealthReport
  storage?: StorageInfo
  strike_meta?: Record<
    string,
    {
      ce_state: string
      pe_state: string
      ce_purity: number
      pe_purity: number
      ce_seated_cr: number
      pe_seated_cr: number
      fund_role: string
    }
  >
}

export const oiTimeMachineApi = {
  scanLive: async (
    params: {
      underlying: string
      exchange: string
      force_refresh?: boolean
      interval?: '1m' | '3m' | '5m'
      expiry?: string
    },
    signal?: AbortSignal
  ): Promise<OITimeMachineResponse> => {
    const res = await webClient.post<OITimeMachineResponse>(
      '/oitimemachine/api/scan',
      params,
      signal ? { signal } : undefined
    )
    return res.data
  },

  getSnapshot: async (
    params: {
      underlying: string
      exchange: string
      as_of?: number | null
      expiry?: string
    },
    signal?: AbortSignal
  ): Promise<OITimeMachineResponse> => {
    const res = await webClient.post<OITimeMachineResponse>(
      '/oitimemachine/api/snapshot',
      params,
      signal ? { signal } : undefined
    )
    return res.data
  },

  getChart: async (
    params: {
      underlying: string
      exchange: string
      interval: '1m' | '3m' | '5m'
      expiry?: string
      expiry_tier?: 'CURRENT' | 'ALL' | 'WEEKLY' | 'MONTHLY' | 'QUARTERLY' | 'SELECTED'
      action?: 'ensure_live' | 'scroll_left' | 'load'
      before_ts?: number | null
      bars_limit?: number
      refresh_spot?: boolean
    },
    signal?: AbortSignal
  ): Promise<OITimeMachineChartResponse> => {
    const res = await webClient.post<OITimeMachineChartResponse>(
      '/oitimemachine/api/chart',
      params,
      signal ? { signal } : undefined
    )
    return res.data
  },

  getStrikeDetails: async (params: {
    underlying: string
    exchange: string
    strike: number
    expiry?: string
  }): Promise<StrikeDetailsResponse> => {
    const res = await webClient.post<StrikeDetailsResponse>('/oitimemachine/api/strike', params)
    return res.data
  },

  backfillHistory: async (params: {
    underlying: string
    exchange: string
    days_back?: number
    interval?: string
    top_strikes?: number
    expiry?: string
    before_ts?: number | null
    current_expiry_only?: boolean
    force_refresh?: boolean
    oi_only?: boolean
    progressive?: boolean
  }): Promise<{
    status: 'success' | 'error'
    message?: string
    expiry?: string
    contracts_fetched?: number
    timestamps_backfilled?: number
    rows_written?: number
    frames_hydrated?: number
    prepended_count?: number
    rate_limited?: boolean
    phase?: string
    wings_pending?: boolean
    oi_only?: boolean
    coverage?: ExpiryCoverage
    data_health?: DataHealthReport
  }> => {
    const res = await webClient.post('/oitimemachine/api/backfill', params)
    return res.data
  },
}
