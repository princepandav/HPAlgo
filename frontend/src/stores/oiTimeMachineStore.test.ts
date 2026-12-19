import { beforeEach, describe, expect, it } from 'vitest'
import type {
  ChartLadderBucket,
  ChartPatch,
  OITimeMachineChartResponse,
  OITimeMachineResponse,
  SpotCandleBar,
} from '@/api/oi-time-machine'
import { useOITimeMachineStore } from './oiTimeMachineStore'

const makeCandle = (ts: number, close = 25000, tradingDate = '2026-12-18'): SpotCandleBar => ({
  ts,
  iso: new Date(ts * 1000).toISOString(),
  label: '18 Dec 09:15',
  trading_date: tradingDate,
  open: close,
  high: close + 10,
  low: close - 10,
  close,
  volume: 0,
  total_ce_oi: 100000,
  total_pe_oi: 120000,
  ce_chg_total: 10000,
  pe_chg_total: 20000,
  candle_ce_doi: 1000,
  candle_pe_doi: 2000,
  net_candle_doi: 1000,
  has_oi: true,
})

const makeBucket = (ts: number, spotPrice = 25000): ChartLadderBucket => ({
  ts,
  label: '18 Dec 09:15',
  spot_price: spotPrice,
  atm_strike: 25000,
  total_ce_oi: 100000,
  total_pe_oi: 120000,
  ce_chg_total: 10000,
  pe_chg_total: 20000,
  candle_ce_doi: 1000,
  candle_pe_doi: 2000,
  strikes: {
    '25000': {
      ce_oi: 100000,
      pe_oi: 120000,
      ce_chg: 10000,
      pe_chg: 20000,
      ce_bar_doi: 1000,
      pe_bar_doi: 2000,
      seller_ce_oi: 90000,
      seller_pe_oi: 110000,
    },
  },
})

const T0 = 1_797_565_500 // 2026-12-18 09:15:00 IST

beforeEach(() => {
  useOITimeMachineStore.setState({
    underlying: 'NIFTY',
    exchange: 'NFO',
    underlyingExchange: 'NSE_INDEX',
    currentExpiry: '31DEC26',
    selectedExpiry: '31DEC26',
    availableExpiries: [],
    coverage: null,
    chartInterval: '3m',
    oiMetric: 'total',
    useSellerOI: false,
    autoRescanSec: 60,
    isLoadingOlder: false,
    lastPrependedCount: 0,
    candles: [makeCandle(T0, 25000)],
    candleByTs: { [String(T0)]: makeCandle(T0, 25000) },
    strikes: [25000],
    ladderByTs: { [String(T0)]: makeBucket(T0, 25000) },
    spotLevels: null,
    snapshotData: null,
    backfillStatus: null,
    storageInfo: null,
    dataHealth: { status: 'OK', source: 'INIT', persisted: true, summary: 'OK', issues: [] },
    lastError: null,
    alertDismissed: false,
    hoveredTs: null,
    pinnedTs: null,
    hydrateSeq: 0,
    patchSeq: 0,
    lastPatchedBar: null,
    lastPatchWasNewBar: false,
  })
})

describe('oiTimeMachineStore stale-context guards', () => {
  it('ignores hydrateChart responses for stale underlying, exchange, interval, or expiry', () => {
    const base: OITimeMachineChartResponse = {
      status: 'success',
      underlying: 'NIFTY',
      exchange: 'NFO',
      interval: '3m',
      expiry_tier: 'SELECTED',
      current_expiry: '31DEC26',
      candles: [makeCandle(T0 + 180, 25100)],
      strikes: [25100],
      ladder_by_ts: { [String(T0 + 180)]: makeBucket(T0 + 180, 25100) },
    }

    // Mismatched expiry (slow 24DEC26 arriving after switching to 31DEC26)
    useOITimeMachineStore.getState().hydrateChart({ ...base, current_expiry: '24DEC26' })
    expect(useOITimeMachineStore.getState().hydrateSeq).toBe(0)
    expect(useOITimeMachineStore.getState().currentExpiry).toBe('31DEC26')

    // Mismatched underlying
    useOITimeMachineStore.getState().hydrateChart({ ...base, underlying: 'BANKNIFTY' })
    expect(useOITimeMachineStore.getState().hydrateSeq).toBe(0)

    // Mismatched exchange
    useOITimeMachineStore.getState().hydrateChart({ ...base, exchange: 'BFO' })
    expect(useOITimeMachineStore.getState().hydrateSeq).toBe(0)

    // Mismatched interval
    useOITimeMachineStore.getState().hydrateChart({ ...base, interval: '1m' })
    expect(useOITimeMachineStore.getState().hydrateSeq).toBe(0)

    // Matching context hydrates cleanly
    useOITimeMachineStore.getState().hydrateChart(base)
    expect(useOITimeMachineStore.getState().hydrateSeq).toBe(1)
    expect(useOITimeMachineStore.getState().candles.some((c) => c.ts === T0 + 180)).toBe(true)
  })

  it('allows hydrateChart to populate currentExpiry when selectedExpiry is auto (empty)', () => {
    useOITimeMachineStore.setState({ selectedExpiry: '', currentExpiry: '' })
    useOITimeMachineStore.getState().hydrateChart({
      status: 'success',
      underlying: 'NIFTY',
      exchange: 'NFO',
      interval: '3m',
      expiry_tier: 'CURRENT',
      current_expiry: '24DEC26',
      candles: [makeCandle(T0, 25020)],
      strikes: [25000],
      ladder_by_ts: { [String(T0)]: makeBucket(T0, 25020) },
    })
    expect(useOITimeMachineStore.getState().currentExpiry).toBe('24DEC26')
    expect(useOITimeMachineStore.getState().hydrateSeq).toBe(1)
  })

  it('ignores applyScanPatch responses for stale expiry or symbol', () => {
    const stalePatch: ChartPatch = {
      interval: '3m',
      current_expiry: '24DEC26',
      bucket_ts: T0 + 180,
      candle: makeCandle(T0 + 180, 25080),
      strikes: [25000],
      ladder_bucket: makeBucket(T0 + 180, 25080),
    }
    const staleSnap: OITimeMachineResponse = {
      status: 'success',
      underlying: 'NIFTY',
      exchange: 'NFO',
      chart_patch: stalePatch,
    }
    useOITimeMachineStore.getState().applyScanPatch(stalePatch, staleSnap)
    expect(useOITimeMachineStore.getState().patchSeq).toBe(0)

    // Matching context updates cleanly
    const goodPatch: ChartPatch = { ...stalePatch, current_expiry: '31DEC26' }
    useOITimeMachineStore
      .getState()
      .applyScanPatch(goodPatch, { status: 'success', underlying: 'NIFTY', exchange: 'NFO', chart_patch: goodPatch })
    expect(useOITimeMachineStore.getState().patchSeq).toBe(1)
    expect(useOITimeMachineStore.getState().lastPatchedBar?.close).toBe(25080)
  })
})

describe('oiTimeMachineStore.applyLiveWsTick', () => {
  it('rejects out-of-order delayed ticks older than the latest candle bucket', () => {
    const olderIso = new Date((T0 - 300) * 1000).toISOString()
    const res = useOITimeMachineStore.getState().applyLiveWsTick(25010, olderIso)
    expect(res).toBeNull()
    expect(useOITimeMachineStore.getState().candles).toHaveLength(1)
    expect(useOITimeMachineStore.getState().candles[0].close).toBe(25000)
  })

  it('blocks abnormal >12% tick spikes and records WS_TICK_ANOMALY', () => {
    const res = useOITimeMachineStore.getState().applyLiveWsTick(29500, new Date((T0 + 60) * 1000).toISOString())
    expect(res).toBeNull()
    expect(useOITimeMachineStore.getState().lastError?.code).toBe('WS_TICK_ANOMALY')
  })

  it('populates IST trading_date and preserves 5m bucket alignment on new bar', () => {
    // 2026-12-18 19:00 UTC == 2026-12-19 00:30 IST (tests UTC vs IST date boundary!)
    const nextUtcIso = '2026-12-18T19:02:10Z'
    useOITimeMachineStore.setState({ chartInterval: '5m' as '3m' })
    const bar = useOITimeMachineStore.getState().applyLiveWsTick(25050, nextUtcIso)
    expect(bar).not.toBeNull()
    expect(bar!.trading_date).toBe('2026-12-19')
    expect(bar!.ts % 300).toBe(0)
    expect(bar!.close).toBe(25050)
  })
})
