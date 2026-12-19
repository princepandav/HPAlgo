import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { OITimeMachineChartResponse } from '@/api/oi-time-machine'
import { useOITimeMachineStore } from '@/stores/oiTimeMachineStore'
import OITimeMachine from './OITimeMachine'

interface SeriesStub {
  type: string
  setData: ReturnType<typeof vi.fn>
  update: ReturnType<typeof vi.fn>
  priceScale: () => { setOptions: ReturnType<typeof vi.fn> }
}

interface ChartStub {
  setDataContext: ReturnType<typeof vi.fn>
  addPriceLine: ReturnType<typeof vi.fn>
  removePrimitive: ReturnType<typeof vi.fn>
  fitContent: ReturnType<typeof vi.fn>
  subscribeCrosshairMove: ReturnType<typeof vi.fn>
  on: ReturnType<typeof vi.fn>
  destroy: ReturnType<typeof vi.fn>
  series: SeriesStub[]
}

const harness = vi.hoisted(() => {
  const charts: ChartStub[] = []
  const createChart = vi.fn((host: HTMLElement) => {
    host.appendChild(document.createElement('canvas'))
    const chart: ChartStub & Record<string, unknown> = {
      series: [],
      setDataContext: vi.fn(),
      addPriceLine: vi.fn(() => ({ id: 'pl' })),
      removePrimitive: vi.fn(),
      fitContent: vi.fn(),
      subscribeCrosshairMove: vi.fn(() => () => {}),
      on: vi.fn(() => () => {}),
      destroy: vi.fn(),
      addSeries: (type: string) => {
        const s: SeriesStub = {
          type,
          setData: vi.fn(),
          update: vi.fn(),
          priceScale: () => ({ setOptions: vi.fn() }),
        }
        chart.series.push(s)
        return s
      },
      _primitives: { _addPrimitive: vi.fn() },
    }
    charts.push(chart)
    return chart
  })
  const api = {
    scanLive: vi.fn(),
    getSnapshot: vi.fn(),
    getChart: vi.fn(),
    getStrikeDetails: vi.fn(),
    backfillHistory: vi.fn(),
  }
  const strikeApi = {
    getUnderlyings: vi.fn(),
  }
  const streamState = {
    data: new Map<string, { data: { ltp: number; timestamp: string } }>(),
  }
  return { charts, createChart, api, strikeApi, streamState }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  lightTheme: {},
  darkTheme: {},
}))

vi.mock('@/components/layout/Navbar', () => ({
  Navbar: () => <div data-testid="navbar-stub" />,
}))

vi.mock('@/api/oi-time-machine', () => ({
  oiTimeMachineApi: harness.api,
}))

vi.mock('@/api/strike-profile', () => ({
  strikeProfileApi: harness.strikeApi,
}))

vi.mock('@/hooks/useMarketData', () => ({
  useMarketData: () => ({ data: harness.streamState.data }),
}))

vi.mock('@/hooks/useSupportedExchanges', () => ({
  useSupportedExchanges: () => ({
    toolsFnoExchanges: [{ value: 'NFO', label: 'NFO' }],
    defaultToolsFnoExchange: 'NFO',
    defaultUnderlyings: { NFO: ['NIFTY', 'BANKNIFTY'] },
  }),
}))

vi.mock('@/utils/toast', () => ({
  showToast: { error: vi.fn(), success: vi.fn(), warning: vi.fn(), info: vi.fn() },
}))

const T0 = 1_797_565_500 // 2026-12-18 09:15 IST

const makeChartRes = (
  underlying: string,
  expiry: string,
  spot = 25000
): OITimeMachineChartResponse => ({
  status: 'success',
  underlying,
  exchange: 'NFO',
  underlying_exchange: 'NSE_INDEX',
  interval: '3m',
  expiry_tier: 'SELECTED',
  current_expiry: expiry,
  available_expiries: [
    { expiry: '24DEC26', expiry_db: '24-DEC-26', expiry_date: '2026-12-24', tier: 'WEEKLY', roles: ['WEEKLY'], dte: 6, lot_size: 75, forward_price: spot },
    { expiry: '31DEC26', expiry_db: '31-DEC-26', expiry_date: '2026-12-31', tier: 'MONTHLY', roles: ['MONTHLY'], dte: 13, lot_size: 75, forward_price: spot },
  ],
  candles: [
    {
      ts: T0,
      iso: new Date(T0 * 1000).toISOString(),
      label: '18 Dec 09:15',
      trading_date: '2026-12-18',
      open: spot,
      high: spot + 10,
      low: spot - 10,
      close: spot,
      volume: 0,
      total_ce_oi: 500000,
      total_pe_oi: 600000,
      ce_chg_total: 10000,
      pe_chg_total: 20000,
      candle_ce_doi: 2000,
      candle_pe_doi: 5000,
      net_candle_doi: 3000,
      has_oi: true,
    },
  ],
  strikes: [24950, 25000, 25050],
  ladder_by_ts: {
    [String(T0)]: {
      ts: T0,
      label: '18 Dec 09:15',
      spot_price: spot,
      atm_strike: 25000,
      total_ce_oi: 500000,
      total_pe_oi: 600000,
      ce_chg_total: 10000,
      pe_chg_total: 20000,
      candle_ce_doi: 2000,
      candle_pe_doi: 5000,
      strikes: {
        '24950': { ce_oi: 100000, pe_oi: 200000, ce_chg: 1000, pe_chg: 5000, ce_bar_doi: 500, pe_bar_doi: 1500, seller_ce_oi: 90000, seller_pe_oi: 190000 },
        '25000': { ce_oi: 200000, pe_oi: 250000, ce_chg: 4000, pe_chg: 8000, ce_bar_doi: 1000, pe_bar_doi: 2500, seller_ce_oi: 180000, seller_pe_oi: 230000 },
        '25050': { ce_oi: 200000, pe_oi: 150000, ce_chg: 5000, pe_chg: 7000, ce_bar_doi: 500, pe_bar_doi: 1000, seller_ce_oi: 180000, seller_pe_oi: 140000 },
      },
    },
  },
  spot_levels: {
    spot_price: spot,
    atm_strike: 25000,
    primary_put_fortress: 24950,
    primary_call_fortress: 25050,
    seated_range_low: 24950,
    seated_range_high: 25050,
    max_pain_strike: 25000,
    max_pain_raw: 25050,
    max_pain_seller: 25000,
    regime_verdict: 'BALANCED_RANGE',
  },
  data_health: { status: 'OK', source: 'HYBRID', persisted: true, summary: 'OK', issues: [] },
})

beforeEach(() => {
  vi.clearAllMocks()
  harness.charts.length = 0
  harness.streamState.data = new Map()
  useOITimeMachineStore.setState({
    underlying: 'NIFTY',
    exchange: 'NFO',
    underlyingExchange: 'NSE_INDEX',
    currentExpiry: '',
    selectedExpiry: '',
    availableExpiries: [],
    coverage: null,
    chartInterval: '3m',
    oiMetric: 'total',
    useSellerOI: false,
    autoRescanSec: 0,
    isLoadingOlder: false,
    lastPrependedCount: 0,
    candles: [],
    candleByTs: {},
    strikes: [],
    ladderByTs: {},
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
  harness.strikeApi.getUnderlyings.mockResolvedValue({ status: 'success', underlyings: ['NIFTY', 'BANKNIFTY'] })
  harness.api.getSnapshot.mockResolvedValue({ status: 'error' })
  harness.api.getChart.mockResolvedValue(makeChartRes('NIFTY', '24DEC26'))
  harness.api.getStrikeDetails.mockResolvedValue({
    status: 'success',
    strike: 25000,
    underlying: 'NIFTY',
    states: [
      {
        expiry: '24DEC26',
        expiry_tier: 'WEEKLY',
        dte: 6,
        strike: 25000,
        option_type: 'PE',
        symbol: 'NIFTY24DEC2625000PE',
        oi: 250000,
        delta_oi: 2500,
        session_delta_oi: 8000,
        option_price: 95,
        spot_price: 25000,
        seated_avg_opt_price: 98,
        seated_avg_spot: 25000,
        seller_pnl_per_unit: 3,
        seller_mtm_cr: 0.08,
        churn_ratio: 0.4,
        seller_purity: 0.9,
        effective_seller_oi: 225000,
        buyer_eliminated_oi: 25000,
        seated_capital_score_cr: 10,
        dwell_bars: 5,
        spot_visit_count: 2,
        peak_oi: 250000,
        peak_opt_price: 102,
        state: 'SEATED_FORTRESS',
        state_reason: 'Strong writer base',
      },
    ],
  })
})

describe('OITimeMachine page', () => {
  it('aborts prior getChart request and ignores stale expiry response on rapid switch', async () => {
    let resolveSlow24!: (v: OITimeMachineChartResponse) => void
    const capturedSignals: Array<AbortSignal | undefined> = []

    harness.api.getChart.mockImplementation((params: { expiry?: string }, signal?: AbortSignal) => {
      capturedSignals.push(signal)
      if (params.expiry === '24DEC26') {
        return new Promise<OITimeMachineChartResponse>((resolve) => {
          resolveSlow24 = resolve
        })
      }
      return Promise.resolve(makeChartRes('NIFTY', params.expiry || '31DEC26', 25200))
    })

    render(<OITimeMachine />)
    await waitFor(() => expect(harness.api.getChart).toHaveBeenCalledTimes(1))

    // Trigger slow 24DEC26 fetch then quickly switch to 31DEC26
    act(() => {
      useOITimeMachineStore.getState().setSelectedExpiry('24DEC26')
    })
    await waitFor(() => expect(harness.api.getChart).toHaveBeenCalledTimes(2))
    const signal24 = capturedSignals[1]

    act(() => {
      useOITimeMachineStore.getState().setSelectedExpiry('31DEC26')
    })
    await waitFor(() => expect(useOITimeMachineStore.getState().currentExpiry).toBe('31DEC26'))
    expect(signal24?.aborted).toBe(true)

    // Resolving stale 24DEC26 later must NOT overwrite active 31DEC26 state
    await act(async () => {
      resolveSlow24(makeChartRes('NIFTY', '24DEC26', 24800))
      await Promise.resolve()
    })
    expect(useOITimeMachineStore.getState().currentExpiry).toBe('31DEC26')
    expect(useOITimeMachineStore.getState().candles[0].close).toBe(25200)
  })

  it('reuses the chart instance across symbol changes instead of recreating it', async () => {
    render(<OITimeMachine />)
    await waitFor(() => expect(harness.charts).toHaveLength(1))
    expect(harness.charts[0].destroy).not.toHaveBeenCalled()

    harness.api.getChart.mockResolvedValue(makeChartRes('BANKNIFTY', '24DEC26', 53000))
    act(() => {
      useOITimeMachineStore.getState().setContext('BANKNIFTY', 'NFO')
    })
    await waitFor(() =>
      expect(harness.charts[0].setDataContext).toHaveBeenCalledWith({
        symbol: 'BANKNIFTY',
        exchange: 'NSE_INDEX',
        interval: '3m',
      })
    )
    expect(harness.charts).toHaveLength(1)
    expect(harness.charts[0].destroy).not.toHaveBeenCalled()
  })

  it('opens an accessible Radix dialog with active expiry when clicking a strike button and updates netOI on WS tick', async () => {
    const { rerender } = render(<OITimeMachine />)
    const strikeBtn = await screen.findByRole('button', { name: /25,?000 ATM/i })
    fireEvent.click(strikeBtn)

    await waitFor(() =>
      expect(harness.api.getStrikeDetails).toHaveBeenCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        strike: 25000,
        expiry: '24DEC26',
      })
    )
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toBeInTheDocument()
    expect(screen.getByText('SEATED_FORTRESS')).toBeInTheDocument()

    // Escape closes Radix Dialog
    fireEvent.keyDown(dialog, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    // Simulate live WS tick and ensure both candle & histogram series receive updates
    harness.streamState.data = new Map([
      ['NSE_INDEX:NIFTY', { data: { ltp: 25045, timestamp: new Date((T0 + 30) * 1000).toISOString() } }],
    ])
    rerender(<OITimeMachine />)
    await waitFor(() => {
      const lastChart = harness.charts[harness.charts.length - 1]
      expect(lastChart.series[0].update).toHaveBeenCalled()
      expect(lastChart.series[1].update).toHaveBeenCalled()
    })
  })
})
