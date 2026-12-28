import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { useLiveGreeksStore } from '@/stores/liveGreeksStore'
import { useThemeStore } from '@/stores/themeStore'
import LiveGreeks from './LiveGreeks'

const harness = vi.hoisted(() => {
  const charts: Array<{ host: HTMLElement; destroyed: number }> = []
  const createChart = vi.fn((host: HTMLElement) => {
    host.appendChild(document.createElement('canvas'))
    const chart = {
      host,
      destroyed: 0,
      setTheme: vi.fn(),
      fitContent: vi.fn(),
      addSeries: () => ({
        setData: vi.fn(),
        applyOptions: vi.fn(),
        priceScale: () => ({ setOptions: vi.fn() }),
      }),
      destroy: () => {
        chart.destroyed += 1
      },
    }
    charts.push(chart)
    return chart
  })
  const api = {
    getStatus: vi.fn(),
    getExpiries: vi.fn(),
    getSnapshot: vi.fn(),
    getSeries: vi.fn(),
  }
  const ivApi = {
    getIVData: vi.fn(),
  }
  return { charts, createChart, api, ivApi }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  lightTheme: {},
  darkTheme: {},
}))

vi.mock('@/api/live-greeks', () => ({ liveGreeksApi: harness.api }))
vi.mock('@/api/iv-chart', () => ({ ivChartApi: harness.ivApi }))

const T0 = 1_766_900_100
const NIFTY_ROW_CE = {
  trading_date: '2026-12-28',
  bucket_ts: T0,
  fetched_at: T0 + 2,
  underlying: 'NIFTY',
  exchange: 'NFO',
  expiry: '29DEC26',
  strike: 25000,
  option_type: 'CE' as const,
  iv: 15.25,
  delta: 0.51,
  gamma: 0.0008,
  theta: -14.2,
  vega: 12.5,
  trade_volume: 1000,
  broker: 'angel',
  source: 'broker_live' as const,
}
const NIFTY_ROW_PE = {
  ...NIFTY_ROW_CE,
  option_type: 'PE' as const,
  iv: 15.3,
  delta: -0.49,
}

beforeEach(() => {
  harness.charts.length = 0
  harness.createChart.mockClear()
  harness.api.getStatus.mockReset()
  harness.api.getExpiries.mockReset()
  harness.api.getSnapshot.mockReset()
  harness.api.getSeries.mockReset()
  harness.ivApi.getIVData.mockReset()
  useThemeStore.setState({ mode: 'light', appMode: 'live' })
  useLiveGreeksStore.setState({
    targets: [
      { underlying: 'NIFTY', exchange: 'NFO' },
      { underlying: 'SENSEX', exchange: 'BFO' },
    ],
    selectedUnderlying: 'NIFTY',
    selectedExchange: 'NFO',
    expiries: [],
    selectedExpiry: '',
    selectedStrike: null,
    selectedDays: 1,
    status: null,
    snapshot: null,
    series: null,
    error: null,
    isLoading: false,
    statusSeq: 0,
    expiriesSeq: 0,
    snapshotSeq: 0,
    seriesSeq: 0,
  })

  harness.api.getStatus.mockResolvedValue({
    status: 'success',
    data: {
      enabled: true,
      state: 'running',
      broker: 'angel',
      trading_date: '2026-12-28',
      poll_seconds: 60,
      retention_days: 30,
      last_poll_ts: T0,
      poll_count: 5,
      targets: [
        { underlying: 'NIFTY', exchange: 'NFO' },
        { underlying: 'SENSEX', exchange: 'BFO' },
      ],
      slots: [
        {
          underlying: 'NIFTY',
          exchange: 'NFO',
          expiry: '29DEC26',
          expiry_slot: 'current',
          cooldown_sec: 0,
          health: { status: 'ok', row_count: 2, rejected_count: 0, message: null, issues: [] },
        },
        {
          underlying: 'SENSEX',
          exchange: 'BFO',
          expiry: '31DEC26',
          expiry_slot: 'current',
          cooldown_sec: 800,
          health: {
            status: 'unsupported_on_broker',
            row_count: 0,
            rejected_count: 0,
            message: 'AB9019: No Data Available',
            issues: [],
          },
        },
      ],
    },
  })
  harness.api.getExpiries.mockResolvedValue({
    status: 'success',
    data: {
      underlying: 'NIFTY',
      exchange: 'NFO',
      expiries: [
        {
          expiry: '29DEC26',
          expiry_slot: 'current',
          min_ts: T0,
          max_ts: T0,
          bucket_count: 1,
          row_count: 2,
        },
      ],
    },
  })
  harness.api.getSnapshot.mockResolvedValue({
    status: 'success',
    data: {
      underlying: 'NIFTY',
      exchange: 'NFO',
      expiry: '29DEC26',
      bucket_ts: T0,
      source: 'broker_live',
      data_location: 'memory',
      health: { status: 'ok', row_count: 2, rejected_count: 0, message: null, issues: [] },
      rows: [NIFTY_ROW_CE, NIFTY_ROW_PE],
    },
  })
  harness.api.getSeries.mockResolvedValue({
    status: 'success',
    data: {
      underlying: 'NIFTY',
      exchange: 'NFO',
      expiry: '29DEC26',
      strike: 25000,
      days: 1,
      source: 'broker_live',
      series: { CE: [NIFTY_ROW_CE], PE: [NIFTY_ROW_PE] },
    },
  })
})

describe('LiveGreeks', () => {
  it('renders live broker chain with source badge and ATM strike', async () => {
    render(<LiveGreeks />)
    expect(await screen.findByText('Angel Live')).toBeInTheDocument()
    expect(await screen.findByText('15.25%')).toBeInTheDocument()
    expect(screen.getByText('15.30%')).toBeInTheDocument()
    expect(screen.getByText('broker_live')).toBeInTheDocument()
  })

  it('shows unsupported AB9019 banner when switching to SENSEX on Angel One', async () => {
    render(<LiveGreeks />)
    await screen.findByText('15.25%')

    harness.api.getExpiries.mockResolvedValueOnce({
      status: 'success',
      data: {
        underlying: 'SENSEX',
        exchange: 'BFO',
        expiries: [
          {
            expiry: '31DEC26',
            expiry_slot: 'current',
            min_ts: null,
            max_ts: null,
            bucket_count: 0,
            row_count: 0,
          },
        ],
      },
    })
    harness.api.getSnapshot.mockResolvedValueOnce({
      status: 'success',
      data: {
        underlying: 'SENSEX',
        exchange: 'BFO',
        expiry: '31DEC26',
        bucket_ts: null,
        source: 'broker_live',
        data_location: 'empty',
        health: {
          status: 'unsupported_on_broker',
          row_count: 0,
          rejected_count: 0,
          message: 'AB9019: No Data Available',
          issues: [],
        },
        rows: [],
      },
    })

    fireEvent.click(screen.getByRole('combobox', { name: 'Underlying' }))
    fireEvent.click(await screen.findByRole('option', { name: 'SENSEX (BFO)' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('AB9019: No Data Available')
  })

  it('builds and destroys recorded charts cleanly when switching tabs', async () => {
    const { unmount } = render(<LiveGreeks />)
    await screen.findByText('15.25%')

    const chartsTab = screen.getByRole('tab', { name: 'Recorded Charts' })
    fireEvent.mouseDown(chartsTab, { button: 0 })
    fireEvent.click(chartsTab)
    await waitFor(() => expect(harness.charts).toHaveLength(10))

    unmount()
    for (const chart of harness.charts) {
      expect(chart.destroyed).toBe(1)
      expect(chart.host.innerHTML).toBe('')
    }
  })

  it('ignores stale snapshot responses via Zustand sequence guard', async () => {
    const store = useLiveGreeksStore.getState()
    store.setTarget('NIFTY', 'NFO')
    const seq1 = useLiveGreeksStore.getState().nextExpiriesSeq()
    act(() => {
      useLiveGreeksStore.getState().applyExpiries(seq1, 'NIFTY', 'NFO', [
        { expiry: '29DEC26', expiry_slot: 'current', min_ts: T0, max_ts: T0, bucket_count: 1, row_count: 2 },
      ])
    })
    const staleSnapSeq = useLiveGreeksStore.getState().nextSnapshotSeq()
    const freshSnapSeq = useLiveGreeksStore.getState().nextSnapshotSeq()
    act(() => {
      useLiveGreeksStore.getState().applySnapshot(freshSnapSeq, 'NIFTY', 'NFO', '29DEC26', {
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry: '29DEC26',
        bucket_ts: T0 + 60,
        source: 'broker_live',
        data_location: 'memory',
        health: null,
        rows: [{ ...NIFTY_ROW_CE, iv: 19.0 }],
      })
      useLiveGreeksStore.getState().applySnapshot(staleSnapSeq, 'NIFTY', 'NFO', '29DEC26', {
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry: '29DEC26',
        bucket_ts: T0,
        source: 'broker_live',
        data_location: 'memory',
        health: null,
        rows: [{ ...NIFTY_ROW_CE, iv: 11.0 }],
      })
    })
    expect(useLiveGreeksStore.getState().snapshot?.rows[0].iv).toBe(19.0)
  })

  it('fetches read-only Black-76 comparison only when Compare Black-76 is enabled', async () => {
    harness.ivApi.getIVData.mockResolvedValueOnce({
      status: 'success',
      data: {
        underlying: 'NIFTY',
        underlying_ltp: 25000,
        atm_strike: 25000,
        ce_symbol: 'NIFTY29DEC2625000CE',
        pe_symbol: 'NIFTY29DEC2625000PE',
        interval: '5m',
        series: [
          {
            symbol: 'NIFTY29DEC2625000CE',
            option_type: 'CE',
            strike: 25000,
            iv_data: [
              {
                time: T0,
                iv: 15.0,
                delta: 0.5,
                gamma: 0.0008,
                theta: -14.0,
                vega: 12.0,
                option_price: 100,
                underlying_price: 25000,
              },
            ],
          },
          {
            symbol: 'NIFTY29DEC2625000PE',
            option_type: 'PE',
            strike: 25000,
            iv_data: [
              {
                time: T0,
                iv: 15.0,
                delta: -0.5,
                gamma: 0.0008,
                theta: -14.0,
                vega: 12.0,
                option_price: 100,
                underlying_price: 25000,
              },
            ],
          },
        ],
      },
    })

    render(<LiveGreeks />)
    await screen.findByText('15.25%')
    const chartsTab = screen.getByRole('tab', { name: 'Recorded Charts' })
    fireEvent.mouseDown(chartsTab, { button: 0 })
    fireEvent.click(chartsTab)

    expect(harness.ivApi.getIVData).not.toHaveBeenCalled()

    fireEvent.click(await screen.findByRole('button', { name: 'Compare Black-76' }))
    await waitFor(() =>
      expect(harness.ivApi.getIVData).toHaveBeenCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry_date: '29DEC26',
        interval: '5m',
        days: 1,
        strike: 25000,
      })
    )
    expect(await screen.findByText(/CE Broker 15.25% vs Black-76 15.00%/)).toBeInTheDocument()
    expect(screen.getByText(/PE Broker 15.30% vs Black-76 15.00%/)).toBeInTheDocument()
  })
})
