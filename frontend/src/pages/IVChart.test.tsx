/**
 * What this pins.
 *
 * The engine is stubbed, not the wiring around it: the real theme bridge runs,
 * so the call and put colours below are the theme's own up and down pair. Only
 * `createChart`, the IV API and the exchange hook are stubs, because the
 * assertions are about what the page asks the engine to do.
 *
 * The one that guards a trader most directly is the time base. The backend
 * sends real UTC seconds and the engine labels them in IST itself, so a time
 * shifted by +5:30 on the way in (as the previous chart needed, for its own
 * formatter) would label every reading five and a half hours late.
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CANDLE_PAIRS } from '@/lib/trading/chartTheme'
import { useThemeStore } from '@/stores/themeStore'
import IVChart from './IVChart'

interface SeriesStub {
  type: string
  options: Record<string, unknown>
  setData: ReturnType<typeof vi.fn>
  applyOptions: ReturnType<typeof vi.fn>
  priceScale: () => { setOptions: ReturnType<typeof vi.fn> }
}

interface ChartStub {
  host: HTMLElement
  options: Record<string, unknown>
  series: SeriesStub[]
  setTheme: ReturnType<typeof vi.fn>
  fitContent: ReturnType<typeof vi.fn>
  destroyed: number
}

const harness = vi.hoisted(() => {
  const charts: ChartStub[] = []
  const createChart = vi.fn((host: HTMLElement, options: Record<string, unknown>) => {
    // The engine paints into its host; something has to be there for the
    // cleanup's clearing of the host to be observable.
    host.appendChild(document.createElement('canvas'))
    const chart: ChartStub & Record<string, unknown> = {
      host,
      options,
      series: [],
      setTheme: vi.fn(),
      fitContent: vi.fn(),
      destroyed: 0,
      addSeries: (type: string, opts?: Record<string, unknown>) => {
        const series: SeriesStub = {
          type,
          options: opts ?? {},
          setData: vi.fn(),
          applyOptions: vi.fn(),
          priceScale: () => ({ setOptions: vi.fn() }),
        }
        chart.series.push(series)
        return series
      },
      destroy: () => {
        chart.destroyed += 1
      },
    }
    charts.push(chart)
    return chart
  })
  const api = {
    getIntervals: vi.fn(),
    getUnderlyings: vi.fn(),
    getExpiries: vi.fn(),
    getIVData: vi.fn(),
  }
  const exchanges = {
    toolsFnoExchanges: [{ value: 'NFO', label: 'NFO' }],
    defaultToolsFnoExchange: 'NFO',
    defaultUnderlyings: { NFO: ['NIFTY'] },
  }
  return { charts, createChart, api, exchanges }
})

vi.mock('openalgo-charts', () => ({
  createChart: harness.createChart,
  lightTheme: {},
  darkTheme: {},
}))

vi.mock('@/api/iv-chart', () => ({ ivChartApi: harness.api }))

vi.mock('@/hooks/useSupportedExchanges', () => ({
  useSupportedExchanges: () => harness.exchanges,
}))

vi.mock('@/utils/toast', () => ({ showToast: { error: vi.fn(), success: vi.fn() } }))

// 09:15 and 09:20 IST on 27 Oct 2025, in real UTC seconds as the backend sends them.
const T0 = 1_761_536_700
const point = (time: number, iv: number | null) => ({
  time,
  iv,
  delta: 0.5,
  gamma: 0.001,
  theta: -10,
  vega: 5,
  option_price: 100,
  underlying_price: 25000,
})

const DATA = {
  underlying: 'NIFTY',
  underlying_ltp: 25000,
  atm_strike: 25000,
  selected_strike: 25000,
  strikes: [24800, 25000, 25200],
  ce_symbol: 'NIFTY28OCT2525000CE',
  pe_symbol: 'NIFTY28OCT2525000PE',
  interval: '5m',
  series: [
    {
      symbol: 'NIFTY28OCT2525000CE',
      option_type: 'CE',
      strike: 25000,
      // Out of order, with a gap: the chart wants them sorted and the gap dropped.
      iv_data: [point(T0 + 300, 13.5), point(T0 + 150, null), point(T0, 12.25)],
    },
    {
      symbol: 'NIFTY28OCT2525000PE',
      option_type: 'PE',
      strike: 25000,
      iv_data: [point(T0, 14), point(T0 + 300, 14.75)],
    },
  ],
}

const NON_ATM_DATA = {
  ...DATA,
  selected_strike: 25200,
  ce_symbol: 'NIFTY28OCT2525200CE',
  pe_symbol: 'NIFTY28OCT2525200PE',
  series: [
    {
      symbol: 'NIFTY28OCT2525200CE',
      option_type: 'CE',
      strike: 25200,
      iv_data: [point(T0, 15.25), point(T0 + 300, 16.0)],
    },
    {
      symbol: 'NIFTY28OCT2525200PE',
      option_type: 'PE',
      strike: 25200,
      iv_data: [point(T0, 16.5), point(T0 + 300, 17.25)],
    },
  ],
}

/** The chart drawn for one panel, found by the label the page gave it. */
const chartFor = (label: string) => {
  const found = harness.charts.filter((c) => c.options.ariaLabel === label && c.destroyed === 0)
  return found[found.length - 1]
}

beforeEach(() => {
  harness.charts.length = 0
  harness.createChart.mockClear()
  harness.api.getIVData.mockReset()
  useThemeStore.setState({ mode: 'light', appMode: 'live' })
  harness.api.getIntervals.mockResolvedValue({
    status: 'success',
    data: { seconds: [], minutes: ['5m'], hours: [] },
  })
  harness.api.getUnderlyings.mockResolvedValue({ status: 'success', underlyings: ['NIFTY'] })
  harness.api.getExpiries.mockResolvedValue({ status: 'success', expiries: ['28-OCT-25'] })
  harness.api.getIVData.mockResolvedValue({ status: 'success', data: DATA })
})

describe('IVChart', () => {
  it('draws ten read-only line charts, the call in the up colour and the put in the down', () => {
    render(<IVChart />)
    const live = harness.charts.filter((c) => c.destroyed === 0)
    expect(live).toHaveLength(10)
    for (const chart of live) {
      expect(chart.options.shortcuts).toBe(false)
      expect(chart.series).toHaveLength(1)
      expect(chart.series[0].type).toBe('line')
    }
    const ce = chartFor('CE IV chart')
    const pe = chartFor('PE IV chart')
    expect(ce.series[0].options.style).toMatchObject({ color: CANDLE_PAIRS.light.up })
    expect(pe.series[0].options.style).toMatchObject({ color: CANDLE_PAIRS.light.down })
    // The value tag carries the side's colour, not the last move's.
    expect(ce.options.theme).toMatchObject({
      lastPriceUp: CANDLE_PAIRS.light.up,
      lastPriceDown: CANDLE_PAIRS.light.up,
    })
  })

  it('formats each metric on its own axis', () => {
    render(<IVChart />)
    const format = (label: string) =>
      (chartFor(label).series[0].options.priceFormat as { formatter: (v: number) => string })
        .formatter
    expect(format('CE IV chart')(12.3456)).toBe('12.35%')
    expect(format('PE Gamma chart')(0.0012347)).toBe('0.001235')
  })

  it('writes the ATM strike, the LTP and a large Greek with Indian grouping', async () => {
    render(<IVChart />)
    expect(await screen.findByText('25,000.00')).toBeInTheDocument()
    expect(screen.getByText('25,000')).toBeInTheDocument()
    const theta = (
      chartFor('CE Theta chart').series[0].options.priceFormat as {
        formatter: (v: number) => string
      }
    ).formatter
    expect(theta(-1234.56789)).toBe('-1,234.5679')
  })

  it('hands the engine real UTC seconds, sorted, with the gaps left out', async () => {
    render(<IVChart />)
    const ce = chartFor('CE IV chart')
    await waitFor(() => expect(ce.series[0].setData).toHaveBeenCalled())
    expect(ce.series[0].setData).toHaveBeenLastCalledWith([
      { time: T0, value: 12.25 },
      { time: T0 + 300, value: 13.5 },
    ])
    expect(ce.fitContent).toHaveBeenCalled()
    expect(chartFor('PE IV chart').series[0].setData).toHaveBeenLastCalledWith([
      { time: T0, value: 14 },
      { time: T0 + 300, value: 14.75 },
    ])
  })

  it('re-themes the charts in place when the theme changes', async () => {
    render(<IVChart />)
    const created = harness.createChart.mock.calls.length
    const ce = chartFor('CE IV chart')
    const pe = chartFor('PE IV chart')

    act(() => useThemeStore.setState({ mode: 'dark' }))

    expect(harness.createChart.mock.calls.length).toBe(created)
    expect(ce.setTheme).toHaveBeenLastCalledWith(
      expect.objectContaining({ upColor: CANDLE_PAIRS.dark.up, lastPriceUp: CANDLE_PAIRS.dark.up })
    )
    expect(ce.series[0].applyOptions).toHaveBeenLastCalledWith({ color: CANDLE_PAIRS.dark.up })
    expect(pe.series[0].applyOptions).toHaveBeenLastCalledWith({ color: CANDLE_PAIRS.dark.down })

    const before = ce.setTheme.mock.calls.length
    act(() => useThemeStore.setState({ appMode: 'analyzer' }))
    expect(ce.setTheme).toHaveBeenCalledTimes(before + 1)
    expect(harness.createChart.mock.calls.length).toBe(created)
  })

  it('destroys every chart and empties its host on unmount', () => {
    const { unmount } = render(<IVChart />)
    const live = harness.charts.filter((c) => c.destroyed === 0)
    expect(live).toHaveLength(10)
    unmount()
    for (const chart of live) {
      expect(chart.destroyed).toBe(1)
      expect(chart.host.innerHTML).toBe('')
    }
  })

  it('defaults to ATM and lets the user pick a specific strike and return to ATM', async () => {
    render(<IVChart />)

    const strikeBtn = await screen.findByRole('combobox', { name: 'Strike' })
    await waitFor(() => expect(strikeBtn).toHaveTextContent('ATM (25,000)'))
    expect(harness.api.getIVData).toHaveBeenCalledWith({
      underlying: 'NIFTY',
      exchange: 'NFO',
      expiry_date: '28OCT25',
      interval: '5m',
      days: 1,
    })

    harness.api.getIVData.mockResolvedValueOnce({ status: 'success', data: NON_ATM_DATA })
    fireEvent.click(strikeBtn)
    fireEvent.click(await screen.findByRole('option', { name: /25,200/ }))

    await waitFor(() =>
      expect(harness.api.getIVData).toHaveBeenLastCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry_date: '28OCT25',
        interval: '5m',
        days: 1,
        strike: 25200,
      })
    )
    const strikeLabel = await screen.findByText('Strike:')
    expect(strikeLabel.parentElement).toHaveTextContent('Strike: 25,200')
    expect(screen.getByText('NIFTY28OCT2525200CE')).toBeInTheDocument()
    expect(strikeBtn).toHaveTextContent('25,200')

    harness.api.getIVData.mockResolvedValueOnce({ status: 'success', data: DATA })
    fireEvent.click(strikeBtn)
    fireEvent.click(await screen.findByRole('option', { name: /ATM \(Auto\)/ }))

    await waitFor(() =>
      expect(harness.api.getIVData).toHaveBeenLastCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry_date: '28OCT25',
        interval: '5m',
        days: 1,
      })
    )
    await waitFor(() => expect(strikeBtn).toHaveTextContent('ATM (25,000)'))
  })

  it('resets selected strike to ATM when expiry changes', async () => {
    harness.api.getExpiries.mockResolvedValue({
      status: 'success',
      expiries: ['28-OCT-25', '04-NOV-25'],
    })
    render(<IVChart />)

    const strikeBtn = await screen.findByRole('combobox', { name: 'Strike' })
    await waitFor(() => expect(strikeBtn).toHaveTextContent('ATM (25,000)'))

    harness.api.getIVData.mockResolvedValueOnce({ status: 'success', data: NON_ATM_DATA })
    fireEvent.click(strikeBtn)
    fireEvent.click(await screen.findByRole('option', { name: /25,200/ }))
    await waitFor(() => expect(strikeBtn).toHaveTextContent('25,200'))

    harness.api.getIVData.mockResolvedValueOnce({ status: 'success', data: DATA })
    const expiryTrigger = screen.getByText('28-OCT-25').closest('button') as HTMLButtonElement
    fireEvent.click(expiryTrigger)
    fireEvent.click(await screen.findByRole('option', { name: '04-NOV-25' }))

    await waitFor(() =>
      expect(harness.api.getIVData).toHaveBeenLastCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry_date: '04NOV25',
        interval: '5m',
        days: 1,
      })
    )
    expect(strikeBtn).toHaveTextContent('ATM (25,000)')
  })

  it('ignores stale strike responses when switching strikes rapidly', async () => {
    render(<IVChart />)
    const strikeBtn = await screen.findByRole('combobox', { name: 'Strike' })
    await waitFor(() => expect(strikeBtn).toHaveTextContent('ATM (25,000)'))

    let resolveFirst!: (v: unknown) => void
    let resolveSecond!: (v: unknown) => void
    harness.api.getIVData
      .mockReturnValueOnce(new Promise((r) => { resolveFirst = r }))
      .mockReturnValueOnce(new Promise((r) => { resolveSecond = r }))

    fireEvent.click(strikeBtn)
    fireEvent.click(await screen.findByRole('option', { name: /24,800/ }))

    fireEvent.click(strikeBtn)
    fireEvent.click(await screen.findByRole('option', { name: /25,200/ }))

    await act(async () => {
      resolveSecond({ status: 'success', data: NON_ATM_DATA })
    })
    expect(await screen.findByText('NIFTY28OCT2525200CE')).toBeInTheDocument()

    await act(async () => {
      resolveFirst({
        status: 'success',
        data: {
          ...DATA,
          selected_strike: 24800,
          ce_symbol: 'NIFTY28OCT2524800CE',
          pe_symbol: 'NIFTY28OCT2524800PE',
        },
      })
    })
    expect(screen.getByText('NIFTY28OCT2525200CE')).toBeInTheDocument()
    expect(screen.queryByText('NIFTY28OCT2524800CE')).not.toBeInTheDocument()
  })

  it('switches forward mode between Parity and Underlying and displays forward source', async () => {
    render(<IVChart />)
    const forwardSelect = await screen.findByRole('combobox', { name: 'Forward source' })
    await waitFor(() => expect(forwardSelect).toHaveTextContent('Parity'))
    expect(harness.api.getIVData).toHaveBeenCalledWith({
      underlying: 'NIFTY',
      exchange: 'NFO',
      expiry_date: '28OCT25',
      interval: '5m',
      days: 1,
    })

    harness.api.getIVData.mockResolvedValueOnce({
      status: 'success',
      data: {
        ...DATA,
        forward_mode: 'underlying',
        series: DATA.series.map((s) => ({
          ...s,
          iv_data: s.iv_data.map((pt) => ({
            ...pt,
            forward_price: 25000,
            forward_source: 'underlying',
          })),
        })),
      },
    })
    fireEvent.click(forwardSelect)
    fireEvent.click(await screen.findByRole('option', { name: 'Underlying' }))

    await waitFor(() =>
      expect(harness.api.getIVData).toHaveBeenLastCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry_date: '28OCT25',
        interval: '5m',
        days: 1,
        forward_mode: 'underlying',
      })
    )
    const fwdLabel = await screen.findByText('Fwd:')
    expect(fwdLabel.parentElement).toHaveTextContent('Fwd: 25,000.00 (Underlying)')

    harness.api.getIVData.mockResolvedValueOnce({
      status: 'success',
      data: {
        ...DATA,
        forward_mode: 'parity',
        series: DATA.series.map((s) => ({
          ...s,
          iv_data: s.iv_data.map((pt) => ({
            ...pt,
            forward_price: 25060,
            forward_source: 'atm_pair',
          })),
        })),
      },
    })
    fireEvent.click(forwardSelect)
    fireEvent.click(await screen.findByRole('option', { name: 'Parity' }))

    await waitFor(() =>
      expect(harness.api.getIVData).toHaveBeenLastCalledWith({
        underlying: 'NIFTY',
        exchange: 'NFO',
        expiry_date: '28OCT25',
        interval: '5m',
        days: 1,
      })
    )
    await waitFor(() =>
      expect(screen.getByText('Fwd:').parentElement).toHaveTextContent('Fwd: 25,060.00 (ATM Pair)')
    )
  })
})
