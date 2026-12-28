import { webClient } from './client'

export interface LiveGreekHealth {
  status: string
  row_count: number
  rejected_count: number
  message: string | null
  issues: string[]
  bucket_ts?: number
  last_poll_ts?: number
  expiry_slot?: string
  broker?: string
  latency_ms?: number | null
}

export interface LiveGreekRow {
  trading_date: string
  bucket_ts: number
  fetched_at: number
  underlying: string
  exchange: string
  expiry: string
  strike: number
  option_type: 'CE' | 'PE'
  iv: number | null
  delta: number | null
  gamma: number | null
  theta: number | null
  vega: number | null
  trade_volume: number | null
  broker: string
  source: 'broker_live'
}

export interface LiveGreekTarget {
  underlying: string
  exchange: string
}

export interface LiveGreekSlotStatus {
  underlying: string
  exchange: string
  expiry: string
  expiry_slot: 'current' | 'next' | string
  cooldown_sec: number
  health: LiveGreekHealth | null
}

export interface LiveGreeksStatusData {
  enabled: boolean
  state:
    | 'stopped'
    | 'disabled'
    | 'standby'
    | 'waiting_for_auth'
    | 'unsupported_broker'
    | 'no_expiries'
    | 'market_closed'
    | 'running'
    | 'error'
    | string
  broker: string | null
  trading_date: string | null
  poll_seconds: number
  retention_days: number
  last_poll_ts: number | null
  poll_count: number
  targets: LiveGreekTarget[]
  slots: LiveGreekSlotStatus[]
}

export interface LiveGreekExpiryInfo {
  expiry: string
  expiry_slot: 'current' | 'next' | 'recorded' | string
  min_ts: number | null
  max_ts: number | null
  bucket_count: number
  row_count: number
}

export interface LiveGreekExpiriesData {
  underlying: string
  exchange: string
  expiries: LiveGreekExpiryInfo[]
}

export interface LiveGreekSnapshotData {
  underlying: string
  exchange: string
  expiry: string
  bucket_ts: number | null
  source: 'broker_live'
  data_location: 'memory' | 'sqlite' | 'empty'
  health: LiveGreekHealth | null
  rows: LiveGreekRow[]
}

export interface LiveGreekSeriesData {
  underlying: string
  exchange: string
  expiry: string
  strike: number
  days: number
  source: 'broker_live'
  series: {
    CE: LiveGreekRow[]
    PE: LiveGreekRow[]
  }
}

export interface ApiResult<T> {
  status: 'success' | 'error'
  message?: string
  data?: T
}

export const liveGreeksApi = {
  getStatus: async (): Promise<ApiResult<LiveGreeksStatusData>> => {
    const response =
      await webClient.get<ApiResult<LiveGreeksStatusData>>('/live-greeks/api/status')
    return response.data
  },

  getExpiries: async (params: {
    underlying: string
    exchange: string
  }): Promise<ApiResult<LiveGreekExpiriesData>> => {
    const response = await webClient.post<ApiResult<LiveGreekExpiriesData>>(
      '/live-greeks/api/expiries',
      params
    )
    return response.data
  },

  getSnapshot: async (params: {
    underlying: string
    exchange: string
    expiry: string
  }): Promise<ApiResult<LiveGreekSnapshotData>> => {
    const response = await webClient.post<ApiResult<LiveGreekSnapshotData>>(
      '/live-greeks/api/snapshot',
      params
    )
    return response.data
  },

  getSeries: async (params: {
    underlying: string
    exchange: string
    expiry: string
    strike: number
    days: number
  }): Promise<ApiResult<LiveGreekSeriesData>> => {
    const response = await webClient.post<ApiResult<LiveGreekSeriesData>>(
      '/live-greeks/api/series',
      params
    )
    return response.data
  },
}
