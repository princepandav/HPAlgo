/**
 * Live Broker Option Greeks: recorded broker-native full option chains
 * (Current + Next expiry) stored in SQLite every 60s. Reads strictly from L1 RAM
 * and `db/live_greeks.db` (zero broker calls per browser tab).
 */

import { Check, ChevronDown } from 'lucide-react'
import { type Chart, createChart, type SeriesApi } from 'openalgo-charts'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { type IVChartData, ivChartApi } from '@/api/iv-chart'
import { type LiveGreekRow, liveGreeksApi } from '@/api/live-greeks'
import {
  TOOL_COMBOBOX,
  TOOL_COMBOBOX_VALUE,
  TOOL_PRIMARY,
  TOOL_SELECT,
  ToolControlBand,
} from '@/components/options-a/ToolControls'
import { Button } from '@/components/ui/button'
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from '@/components/ui/command'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { serverSentence } from '@/lib/serverSentence'
import { buildChartTheme } from '@/lib/trading/chartTheme'
import { formatIndian, formatPercent, formatStrike } from '@/lib/trading/format'
import { cn } from '@/lib/utils'
import { pickDefaultAtmStrike, useLiveGreeksStore } from '@/stores/liveGreeksStore'
import { type AppMode, type ThemeMode, useThemeStore } from '@/stores/themeStore'

const METRICS = ['iv', 'delta', 'theta', 'vega', 'gamma'] as const
type MetricKey = (typeof METRICS)[number]
type Side = 'ce' | 'pe'
const SIDES: readonly Side[] = ['ce', 'pe']

const METRIC_CONFIG: Record<
  MetricKey,
  { label: string; ceTitle: string; peTitle: string; formatter: (v: number) => string }
> = {
  iv: { label: 'IV', ceTitle: 'CE IV', peTitle: 'PE IV', formatter: (v) => formatPercent(v, 2) },
  delta: { label: 'Delta', ceTitle: 'CE Delta', peTitle: 'PE Delta', formatter: (v) => formatIndian(v, 4) },
  theta: { label: 'Theta', ceTitle: 'CE Theta', peTitle: 'PE Theta', formatter: (v) => formatIndian(v, 4) },
  vega: { label: 'Vega', ceTitle: 'CE Vega', peTitle: 'PE Vega', formatter: (v) => formatIndian(v, 4) },
  gamma: { label: 'Gamma', ceTitle: 'CE Gamma', peTitle: 'PE Gamma', formatter: (v) => formatIndian(v, 6) },
}

const CHART_HOST =
  'relative h-[320px] w-full md:h-[max(320px,calc(100dvh-var(--frame-h)-14rem))]'

const AUTO_REFRESH_MS = 15_000

interface ChartInstance {
  chart: Chart
  series: SeriesApi
  side: Side
}

function sideTheme(mode: ThemeMode, appMode: AppMode, side: Side) {
  const theme = buildChartTheme(mode, appMode)
  const color = side === 'ce' ? theme.upColor : theme.downColor
  return { theme: { ...theme, lastPriceUp: color, lastPriceDown: color }, color }
}

function formatIstClock(epochSec: number | null | undefined): string {
  if (!epochSec) return '--'
  return new Date(epochSec * 1000).toLocaleTimeString('en-IN', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  })
}

function formatMetricCell(metric: MetricKey, value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '--'
  return METRIC_CONFIG[metric].formatter(value)
}

function formatVol(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '--'
  return formatIndian(value, 0)
}

function collectorBadgeLabel(state: string | undefined, broker: string | null | undefined): string {
  const name = broker ? broker.charAt(0).toUpperCase() + broker.slice(1) : 'Broker'
  switch (state) {
    case 'running':
      return `${name} Live`
    case 'waiting_for_auth':
      return 'Waiting for login'
    case 'market_closed':
      return 'Market closed'
    case 'unsupported_broker':
      return `${name} unsupported`
    case 'disabled':
      return 'Collector disabled'
    case 'standby':
      return 'Standby'
    case 'no_expiries':
      return 'No active expiries'
    case 'error':
      return 'Collector error'
    default:
      return 'Initializing'
  }
}

export default function LiveGreeks() {
  const mode = useThemeStore((s) => s.mode)
  const appMode = useThemeStore((s) => s.appMode)

  const targets = useLiveGreeksStore((s) => s.targets)
  const selectedUnderlying = useLiveGreeksStore((s) => s.selectedUnderlying)
  const selectedExchange = useLiveGreeksStore((s) => s.selectedExchange)
  const expiries = useLiveGreeksStore((s) => s.expiries)
  const selectedExpiry = useLiveGreeksStore((s) => s.selectedExpiry)
  const selectedStrike = useLiveGreeksStore((s) => s.selectedStrike)
  const selectedDays = useLiveGreeksStore((s) => s.selectedDays)
  const status = useLiveGreeksStore((s) => s.status)
  const snapshot = useLiveGreeksStore((s) => s.snapshot)
  const series = useLiveGreeksStore((s) => s.series)
  const error = useLiveGreeksStore((s) => s.error)
  const isLoading = useLiveGreeksStore((s) => s.isLoading)

  const setTarget = useLiveGreeksStore((s) => s.setTarget)
  const setExpiry = useLiveGreeksStore((s) => s.setExpiry)
  const setStrike = useLiveGreeksStore((s) => s.setStrike)
  const setDays = useLiveGreeksStore((s) => s.setDays)
  const setLoading = useLiveGreeksStore((s) => s.setLoading)
  const setError = useLiveGreeksStore((s) => s.setError)
  const nextStatusSeq = useLiveGreeksStore((s) => s.nextStatusSeq)
  const nextExpiriesSeq = useLiveGreeksStore((s) => s.nextExpiriesSeq)
  const nextSnapshotSeq = useLiveGreeksStore((s) => s.nextSnapshotSeq)
  const nextSeriesSeq = useLiveGreeksStore((s) => s.nextSeriesSeq)
  const applyStatus = useLiveGreeksStore((s) => s.applyStatus)
  const applyExpiries = useLiveGreeksStore((s) => s.applyExpiries)
  const applySnapshot = useLiveGreeksStore((s) => s.applySnapshot)
  const applySeries = useLiveGreeksStore((s) => s.applySeries)

  const [viewTab, setViewTab] = useState<'chain' | 'charts'>('chain')
  const [activeMetric, setActiveMetric] = useState<MetricKey>('iv')
  const [chainScope, setChainScope] = useState<'atm10' | 'all'>('atm10')
  const [strikeOpen, setStrikeOpen] = useState(false)
  const [compareBlack76, setCompareBlack76] = useState(false)
  const [compareData, setCompareData] = useState<IVChartData | null>(null)
  const [compareError, setCompareError] = useState<string | null>(null)
  const compareSeqRef = useRef(0)

  const containerRefs = useRef<Map<string, HTMLDivElement>>(new Map())
  const chartsRef = useRef<Map<string, ChartInstance>>(new Map())
  const seriesRef = useRef(series)
  seriesRef.current = series

  const refCallbacks = useMemo(() => {
    const cbs: Record<string, (el: HTMLDivElement | null) => void> = {}
    for (const metric of METRICS) {
      for (const side of SIDES) {
        const key = `${metric}-${side}`
        cbs[key] = (el: HTMLDivElement | null) => {
          if (el) containerRefs.current.set(key, el)
          else containerRefs.current.delete(key)
        }
      }
    }
    return cbs
  }, [])

  const updateAllCharts = useCallback(
    (data: typeof series) => {
      for (const metric of METRICS) {
        for (const side of SIDES) {
          const inst = chartsRef.current.get(`${metric}-${side}`)
          if (!inst) continue
          const rows = data ? data.series[side === 'ce' ? 'CE' : 'PE'] : []
          const points = rows
            .filter((r) => r[metric] !== null)
            .map((r) => ({ time: r.bucket_ts, value: r[metric] as number }))
            .sort((a, b) => a.time - b.time)
          inst.series.setData(points)
          if (points.length > 0) inst.chart.fitContent()
        }
      }
    },
    []
  )

  // Build all 10 charts once (or when entering the Charts tab) and tear down cleanly on exit.
  // biome-ignore lint/correctness/useExhaustiveDependencies: theme handled by the dedicated re-theme effect
  useEffect(() => {
    if (viewTab !== 'charts') return
    const built = chartsRef.current
    const hosts: HTMLDivElement[] = []

    for (const metric of METRICS) {
      for (const side of SIDES) {
        const key = `${metric}-${side}`
        const container = containerRefs.current.get(key)
        if (!container) continue
        const cfg = METRIC_CONFIG[metric]
        const title = side === 'ce' ? cfg.ceTitle : cfg.peTitle
        const { theme, color } = sideTheme(mode, appMode, side)
        const chart = createChart(container, {
          theme,
          ariaLabel: `Live ${title} chart`,
          shortcuts: false,
          timeNavigator: false,
        })
        const s = chart.addSeries('line', {
          priceScaleId: 'right',
          style: { color, lineWidth: 2, title },
          priceFormat: { type: 'custom', formatter: cfg.formatter },
        })
        s.priceScale().setOptions({ marginTop: 0.1, marginBottom: 0.1 })
        built.set(key, { chart, series: s, side })
        hosts.push(container)
      }
    }

    if (seriesRef.current) updateAllCharts(seriesRef.current)

    return () => {
      for (const [, inst] of built) inst.chart.destroy()
      built.clear()
      for (const host of hosts) host.innerHTML = ''
    }
  }, [viewTab, updateAllCharts])

  useEffect(() => {
    for (const [, inst] of chartsRef.current) {
      const { theme, color } = sideTheme(mode, appMode, inst.side)
      inst.chart.setTheme(theme)
      inst.series.applyOptions({ color })
    }
  }, [mode, appMode])

  useEffect(() => {
    if (viewTab === 'charts') updateAllCharts(series)
  }, [series, viewTab, updateAllCharts])

  // Optional read-only Black-76 comparison (NEVER persisted to db/live_greeks.db).
  useEffect(() => {
    if (!compareBlack76 || viewTab !== 'charts' || !selectedExpiry || selectedStrike === null) {
      compareSeqRef.current += 1
      setCompareData(null)
      setCompareError(null)
      return
    }
    const seq = ++compareSeqRef.current
    const loadCompare = async () => {
      try {
        const res = await ivChartApi.getIVData({
          underlying: selectedUnderlying,
          exchange: selectedExchange,
          expiry_date: selectedExpiry,
          interval: '5m',
          days: selectedDays,
          strike: selectedStrike,
        })
        if (seq !== compareSeqRef.current) return
        if (res.status === 'success' && res.data) {
          setCompareData(res.data)
          setCompareError(null)
        } else {
          setCompareData(null)
          setCompareError(res.message || 'Black-76 comparison unavailable')
        }
      } catch (err) {
        if (seq !== compareSeqRef.current) return
        setCompareData(null)
        setCompareError(serverSentence(err, 'Black-76 comparison unavailable'))
      }
    }
    loadCompare()
  }, [
    compareBlack76,
    viewTab,
    selectedUnderlying,
    selectedExchange,
    selectedExpiry,
    selectedStrike,
    selectedDays,
  ])

  const loadStatus = useCallback(async () => {
    const seq = nextStatusSeq()
    try {
      const res = await liveGreeksApi.getStatus()
      if (res.status === 'success' && res.data) applyStatus(seq, res.data)
    } catch {
      // Status refresh is non-fatal; snapshot/series surface hard errors.
    }
  }, [nextStatusSeq, applyStatus])

  const loadExpiries = useCallback(async () => {
    const seq = nextExpiriesSeq()
    try {
      const res = await liveGreeksApi.getExpiries({
        underlying: selectedUnderlying,
        exchange: selectedExchange,
      })
      if (res.status === 'success' && res.data) {
        applyExpiries(seq, selectedUnderlying, selectedExchange, res.data.expiries)
      } else {
        setError(res.message || 'Failed to load recorded expiries')
      }
    } catch (err) {
      setError(serverSentence(err, 'Failed to load recorded expiries'))
    }
  }, [nextExpiriesSeq, selectedUnderlying, selectedExchange, applyExpiries, setError])

  const loadSnapshot = useCallback(async () => {
    if (!selectedExpiry) return
    const seq = nextSnapshotSeq()
    setLoading(true)
    try {
      const res = await liveGreeksApi.getSnapshot({
        underlying: selectedUnderlying,
        exchange: selectedExchange,
        expiry: selectedExpiry,
      })
      if (res.status === 'success' && res.data) {
        applySnapshot(seq, selectedUnderlying, selectedExchange, selectedExpiry, res.data)
      } else {
        setError(res.message || 'Failed to load snapshot')
      }
    } catch (err) {
      setError(serverSentence(err, 'Failed to load snapshot'))
    } finally {
      setLoading(false)
    }
  }, [
    nextSnapshotSeq,
    selectedUnderlying,
    selectedExchange,
    selectedExpiry,
    applySnapshot,
    setLoading,
    setError,
  ])

  const loadSeries = useCallback(async () => {
    if (!selectedExpiry || selectedStrike === null) return
    const seq = nextSeriesSeq()
    try {
      const res = await liveGreeksApi.getSeries({
        underlying: selectedUnderlying,
        exchange: selectedExchange,
        expiry: selectedExpiry,
        strike: selectedStrike,
        days: selectedDays,
      })
      if (res.status === 'success' && res.data) {
        applySeries(
          seq,
          selectedUnderlying,
          selectedExchange,
          selectedExpiry,
          selectedStrike,
          res.data
        )
      }
    } catch (err) {
      setError(serverSentence(err, 'Failed to load Greek series'))
    }
  }, [
    nextSeriesSeq,
    selectedUnderlying,
    selectedExchange,
    selectedExpiry,
    selectedStrike,
    selectedDays,
    applySeries,
    setError,
  ])

  useEffect(() => {
    loadStatus()
  }, [loadStatus])

  useEffect(() => {
    loadExpiries()
  }, [loadExpiries])

  useEffect(() => {
    loadSnapshot()
  }, [loadSnapshot])

  useEffect(() => {
    loadSeries()
  }, [loadSeries])

  // Periodic read from RAM/SQLite (0 broker calls per browser tab).
  useEffect(() => {
    const timer = window.setInterval(() => {
      loadStatus()
      loadExpiries()
      loadSnapshot()
      loadSeries()
    }, AUTO_REFRESH_MS)
    return () => window.clearInterval(timer)
  }, [loadStatus, loadExpiries, loadSnapshot, loadSeries])

  const chainByStrike = useMemo(() => {
    const rows = snapshot?.rows ?? []
    const map = new Map<number, { strike: number; ce: LiveGreekRow | null; pe: LiveGreekRow | null }>()
    for (const row of rows) {
      let pair = map.get(row.strike)
      if (!pair) {
        pair = { strike: row.strike, ce: null, pe: null }
        map.set(row.strike, pair)
      }
      if (row.option_type === 'CE') pair.ce = row
      else pair.pe = row
    }
    return Array.from(map.values()).sort((a, b) => a.strike - b.strike)
  }, [snapshot])

  const strikes = useMemo(() => chainByStrike.map((p) => p.strike), [chainByStrike])
  const atmStrike = useMemo(() => pickDefaultAtmStrike(snapshot?.rows ?? []), [snapshot])

  const visibleRows = useMemo(() => {
    if (chainScope === 'all' || chainByStrike.length <= 21) return chainByStrike
    const anchor = selectedStrike ?? atmStrike
    if (anchor === null) return chainByStrike
    let centerIdx = 0
    let bestDist = Number.POSITIVE_INFINITY
    chainByStrike.forEach((row, idx) => {
      const dist = Math.abs(row.strike - anchor)
      if (dist < bestDist) {
        bestDist = dist
        centerIdx = idx
      }
    })
    return chainByStrike.slice(Math.max(0, centerIdx - 10), centerIdx + 11)
  }, [chainByStrike, chainScope, selectedStrike, atmStrike])

  const activeSlotHealth = useMemo(() => {
    if (snapshot?.health) return snapshot.health
    const slot = status?.slots.find(
      (s) =>
        s.underlying === selectedUnderlying &&
        s.exchange === selectedExchange &&
        s.expiry === selectedExpiry
    )
    return slot?.health ?? null
  }, [snapshot, status, selectedUnderlying, selectedExchange, selectedExpiry])

  const targetValue = `${selectedUnderlying}:${selectedExchange}`
  const isUnsupported =
    activeSlotHealth?.status === 'unsupported_on_broker' ||
    status?.state === 'unsupported_broker'
  const isRateLimited = activeSlotHealth?.status === 'rate_limited'
  const activeExpiryInfo = expiries.find((e) => e.expiry === selectedExpiry)

  const latestSeriesNumeric = (side: 'CE' | 'PE', metric: MetricKey): number | null => {
    const list = series?.series[side] ?? []
    for (let i = list.length - 1; i >= 0; i -= 1) {
      const v = list[i][metric]
      if (v !== null && v !== undefined && Number.isFinite(v)) return v
    }
    return null
  }

  const latestSeriesValue = (side: 'CE' | 'PE', metric: MetricKey): string => {
    const v = latestSeriesNumeric(side, metric)
    return v === null ? '--' : METRIC_CONFIG[metric].formatter(v)
  }

  const latestCompareNumeric = (side: 'CE' | 'PE', metric: MetricKey): number | null => {
    const s = compareData?.series.find((item) => item.option_type === side)
    if (!s) return null
    for (let i = s.iv_data.length - 1; i >= 0; i -= 1) {
      const v = s.iv_data[i][metric]
      if (v !== null && v !== undefined && Number.isFinite(v)) return v
    }
    return null
  }

  const formatDiff = (brokerVal: number | null, blackVal: number | null, metric: MetricKey) => {
    if (brokerVal === null || blackVal === null) return '--'
    const diff = brokerVal - blackVal
    const sign = diff > 0 ? '+' : ''
    return `${sign}${METRIC_CONFIG[metric].formatter(diff)}`
  }

  const handleRefresh = () => {
    loadStatus()
    loadExpiries()
    loadSnapshot()
    loadSeries()
  }

  return (
    <div data-page-flush className="flex flex-col">
      <h1 className="sr-only">Live Broker Greeks</h1>

      <ToolControlBand
        selectors={
          <>
            <Select
              value={targetValue}
              onValueChange={(val) => {
                const [u, ex] = val.split(':')
                if (u && ex) setTarget(u, ex)
              }}
            >
              <SelectTrigger aria-label="Underlying" className={cn('w-36', TOOL_SELECT)}>
                <SelectValue placeholder="Underlying" />
              </SelectTrigger>
              <SelectContent>
                {targets.map((t) => (
                  <SelectItem key={`${t.underlying}:${t.exchange}`} value={`${t.underlying}:${t.exchange}`}>
                    {t.underlying} ({t.exchange})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Select value={selectedExpiry} onValueChange={setExpiry}>
              <SelectTrigger aria-label="Expiry" className={cn('w-40', TOOL_SELECT)}>
                <SelectValue placeholder="Expiry" />
              </SelectTrigger>
              <SelectContent>
                {expiries.map((exp) => (
                  <SelectItem key={exp.expiry} value={exp.expiry}>
                    {exp.expiry}
                    {exp.expiry_slot === 'current'
                      ? ' (Cur)'
                      : exp.expiry_slot === 'next'
                        ? ' (Next)'
                        : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Popover open={strikeOpen} onOpenChange={setStrikeOpen}>
              <PopoverTrigger asChild>
                <Button
                  variant="outline"
                  role="combobox"
                  aria-label="Strike"
                  aria-expanded={strikeOpen}
                  disabled={strikes.length === 0}
                  className={cn('w-36', TOOL_COMBOBOX)}
                >
                  <span className={TOOL_COMBOBOX_VALUE}>
                    {selectedStrike !== null ? formatStrike(selectedStrike) : 'Strike'}
                  </span>
                  <ChevronDown className="text-text-3 size-4 shrink-0" />
                </Button>
              </PopoverTrigger>
              <PopoverContent className="w-44 p-0" align="start">
                <Command>
                  <CommandInput placeholder="Search strike..." />
                  <CommandList>
                    <CommandEmpty>No strike found</CommandEmpty>
                    <CommandGroup>
                      {strikes.map((s) => {
                        const isAtm = atmStrike !== null && Math.abs(s - atmStrike) < 1e-6
                        const isSelected = selectedStrike !== null && Math.abs(s - selectedStrike) < 1e-6
                        return (
                          <CommandItem
                            key={s}
                            value={`${s} ${formatStrike(s)}`}
                            onSelect={() => {
                              setStrike(s)
                              setStrikeOpen(false)
                            }}
                          >
                            <Check
                              className={`mr-2 h-4 w-4 ${isSelected ? 'opacity-100' : 'opacity-0'}`}
                            />
                            <span className="font-mono">{formatStrike(s)}</span>
                            {isAtm && <span className="text-text-3 ml-auto text-xs">ATM</span>}
                          </CommandItem>
                        )
                      })}
                    </CommandGroup>
                  </CommandList>
                </Command>
              </PopoverContent>
            </Popover>
          </>
        }
        actions={
          <Button onClick={handleRefresh} disabled={isLoading} className={TOOL_PRIMARY}>
            {isLoading ? 'Loading...' : 'Refresh'}
          </Button>
        }
      >
        <Select value={String(selectedDays)} onValueChange={(v) => setDays(parseInt(v, 10))}>
          <SelectTrigger aria-label="Days" className={cn('w-24', TOOL_SELECT)}>
            <SelectValue placeholder="Days" />
          </SelectTrigger>
          <SelectContent>
            {[1, 5, 10, 15, 30].map((d) => (
              <SelectItem key={d} value={String(d)}>
                {d} {d === 1 ? 'Day' : 'Days'}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        <span
          className={cn(
            'border-edge bg-raised rounded-md border px-2.5 py-1 font-mono text-xs',
            status?.state === 'running' && !isUnsupported && !isRateLimited
              ? 'text-profit'
              : isUnsupported || isRateLimited || status?.state === 'error'
                ? 'text-loss'
                : 'text-text-2'
          )}
        >
          {collectorBadgeLabel(status?.state, status?.broker)}
        </span>
      </ToolControlBand>

      {/* Status / honest provenance bar */}
      <div className="border-line text-text-2 flex flex-wrap items-center justify-between gap-2 border-b px-3 py-1.5 text-xs [--tw-border-style:var(--rule-style)] xl:px-4">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span>
            <span className="text-text-3">Source: </span>
            <span className="text-foreground font-mono">broker_live</span>
          </span>
          <span>
            <span className="text-text-3">Last Snapshot: </span>
            <span className="text-foreground font-mono">{formatIstClock(snapshot?.bucket_ts)}</span>
          </span>
          <span>
            <span className="text-text-3">Recorded Bars: </span>
            <span className="text-foreground font-mono">{activeExpiryInfo?.bucket_count ?? 0}</span>
          </span>
          <span>
            <span className="text-text-3">Poll Cadence: </span>
            <span className="text-foreground font-mono">{status?.poll_seconds ?? 60}s</span>
          </span>
          {activeSlotHealth && activeSlotHealth.rejected_count > 0 && (
            <span className="text-loss font-mono">
              Rejected legs: {activeSlotHealth.rejected_count}
            </span>
          )}
        </div>
        <span className="text-text-3">
          Broker live API records forward only; earlier candles cannot be backfilled.
        </span>
      </div>

      {/* Explicit error / unsupported banners (strict broker-only, zero fallback) */}
      {(error || isUnsupported || isRateLimited || status?.state === 'waiting_for_auth') && (
        <div
          role="alert"
          className="border-line bg-raised text-loss border-b px-3 py-2 text-xs leading-5 [--tw-border-style:var(--rule-style)] xl:px-4"
        >
          {error
            ? error
            : isUnsupported
              ? activeSlotHealth?.message ||
                `Active broker (${status?.broker || 'unknown'}) does not provide native live Option Greeks for ${selectedUnderlying} (${selectedExchange}). No synthetic fallback is shown.`
              : isRateLimited
                ? `Broker rate limit hit while polling ${selectedUnderlying} ${selectedExpiry}: ${activeSlotHealth?.message || 'cooling down'}.`
                : 'Collector is waiting for an active broker login session. Recording starts automatically after login.'}
        </div>
      )}

      {/* Primary view tabs */}
      <div className="border-line flex flex-wrap items-center justify-between gap-2 border-b px-2 [--tw-border-style:var(--rule-style)]">
        <Tabs value={viewTab} onValueChange={(v) => setViewTab(v as 'chain' | 'charts')}>
          <TabsList className="border-b-0">
            <TabsTrigger value="chain">Live Chain ({chainByStrike.length})</TabsTrigger>
            <TabsTrigger value="charts">Recorded Charts</TabsTrigger>
          </TabsList>
        </Tabs>

        {viewTab === 'chain' ? (
          <div className="flex items-center gap-1.5 pr-2">
            <Button
              size="sm"
              variant={chainScope === 'atm10' ? 'default' : 'outline'}
              onClick={() => setChainScope('atm10')}
            >
              ATM ± 10
            </Button>
            <Button
              size="sm"
              variant={chainScope === 'all' ? 'default' : 'outline'}
              onClick={() => setChainScope('all')}
            >
              All Strikes
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-2 pr-2">
            <Tabs value={activeMetric} onValueChange={(v) => setActiveMetric(v as MetricKey)}>
              <TabsList className="border-b-0">
                {METRICS.map((m) => (
                  <TabsTrigger key={m} value={m}>
                    {METRIC_CONFIG[m].label}
                  </TabsTrigger>
                ))}
              </TabsList>
            </Tabs>
            <Button
              size="sm"
              variant={compareBlack76 ? 'default' : 'outline'}
              aria-pressed={compareBlack76}
              onClick={() => setCompareBlack76((prev) => !prev)}
            >
              Compare Black-76
            </Button>
          </div>
        )}
      </div>

      {/* Live Chain Table */}
      {viewTab === 'chain' && (
        <div className="overflow-x-auto">
          {visibleRows.length === 0 ? (
            <div className="text-text-2 px-4 py-12 text-center text-sm">
              {isUnsupported
                ? `No broker-native Greek data available for ${selectedUnderlying} (${selectedExchange}) on ${status?.broker || 'active broker'}.`
                : 'No recorded broker Greek snapshots yet for this expiry.'}
            </div>
          ) : (
            <table className="w-full border-collapse text-xs">
              <thead className="bg-surface border-line border-b [--tw-border-style:var(--rule-style)]">
                <tr className="text-text-3 font-mono">
                  <th className="px-2 py-2 text-right font-medium">Vol</th>
                  <th className="px-2 py-2 text-right font-medium">Vega</th>
                  <th className="px-2 py-2 text-right font-medium">Theta</th>
                  <th className="px-2 py-2 text-right font-medium">Gamma</th>
                  <th className="px-2 py-2 text-right font-medium">Delta</th>
                  <th className="px-2 py-2 text-right font-medium text-profit">CE IV</th>
                  <th className="bg-raised px-3 py-2 text-center font-semibold text-foreground">
                    Strike
                  </th>
                  <th className="px-2 py-2 text-left font-medium text-loss">PE IV</th>
                  <th className="px-2 py-2 text-left font-medium">Delta</th>
                  <th className="px-2 py-2 text-left font-medium">Gamma</th>
                  <th className="px-2 py-2 text-left font-medium">Theta</th>
                  <th className="px-2 py-2 text-left font-medium">Vega</th>
                  <th className="px-2 py-2 text-left font-medium">Vol</th>
                </tr>
              </thead>
              <tbody className="divide-line divide-y *:[--tw-border-style:var(--rule-style)] font-mono">
                {visibleRows.map(({ strike, ce, pe }) => {
                  const isAtm = atmStrike !== null && Math.abs(strike - atmStrike) < 1e-6
                  const isSelected = selectedStrike !== null && Math.abs(strike - selectedStrike) < 1e-6
                  return (
                    <tr
                      key={strike}
                      className={cn(
                        'hover:bg-raised/70 transition-colors',
                        isSelected && 'bg-raised'
                      )}
                    >
                      <td className="px-2 py-1.5 text-right">{formatVol(ce?.trade_volume)}</td>
                      <td className="px-2 py-1.5 text-right">{formatMetricCell('vega', ce?.vega)}</td>
                      <td className="px-2 py-1.5 text-right">{formatMetricCell('theta', ce?.theta)}</td>
                      <td className="px-2 py-1.5 text-right">{formatMetricCell('gamma', ce?.gamma)}</td>
                      <td className="px-2 py-1.5 text-right">{formatMetricCell('delta', ce?.delta)}</td>
                      <td className="text-profit px-2 py-1.5 text-right">{formatMetricCell('iv', ce?.iv)}</td>
                      <td className="bg-raised px-3 py-1.5 text-center font-semibold">
                        <button
                          type="button"
                          onClick={() => {
                            setStrike(strike)
                            setViewTab('charts')
                          }}
                          className="hover:underline"
                        >
                          {formatStrike(strike)}
                          {isAtm ? ' ATM' : ''}
                        </button>
                      </td>
                      <td className="text-loss px-2 py-1.5 text-left">{formatMetricCell('iv', pe?.iv)}</td>
                      <td className="px-2 py-1.5 text-left">{formatMetricCell('delta', pe?.delta)}</td>
                      <td className="px-2 py-1.5 text-left">{formatMetricCell('gamma', pe?.gamma)}</td>
                      <td className="px-2 py-1.5 text-left">{formatMetricCell('theta', pe?.theta)}</td>
                      <td className="px-2 py-1.5 text-left">{formatMetricCell('vega', pe?.vega)}</td>
                      <td className="px-2 py-1.5 text-left">{formatVol(pe?.trade_volume)}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          )}
        </div>
      )}

      {/* Recorded Intraday Greek Charts */}
      {viewTab === 'charts' && (
        <div>
          {compareBlack76 && (
            <div className="border-line bg-raised text-text-2 flex flex-wrap items-center justify-between gap-2 border-b px-3 py-1.5 font-mono text-xs [--tw-border-style:var(--rule-style)] xl:px-4">
              {compareError ? (
                <span className="text-loss">{compareError}</span>
              ) : (
                <>
                  <span>
                    Read-only Compare ({METRIC_CONFIG[activeMetric].label}, not saved to DB):
                  </span>
                  <span className="text-profit">
                    CE Broker {latestSeriesValue('CE', activeMetric)} vs Black-76{' '}
                    {formatMetricCell(activeMetric, latestCompareNumeric('CE', activeMetric))} (Δ{' '}
                    {formatDiff(
                      latestSeriesNumeric('CE', activeMetric),
                      latestCompareNumeric('CE', activeMetric),
                      activeMetric
                    )}
                    )
                  </span>
                  <span className="text-loss">
                    PE Broker {latestSeriesValue('PE', activeMetric)} vs Black-76{' '}
                    {formatMetricCell(activeMetric, latestCompareNumeric('PE', activeMetric))} (Δ{' '}
                    {formatDiff(
                      latestSeriesNumeric('PE', activeMetric),
                      latestCompareNumeric('PE', activeMetric),
                      activeMetric
                    )}
                    )
                  </span>
                </>
              )}
            </div>
          )}
          {METRICS.map((metric) => (
            <div
              key={metric}
              className={activeMetric !== metric ? 'h-0 overflow-hidden pointer-events-none' : ''}
            >
              <div className="divide-line grid grid-cols-1 divide-y *:[--tw-border-style:var(--rule-style)] md:grid-cols-2 md:divide-x md:divide-y-0">
                <div className="min-w-0">
                  <div className="border-line flex min-h-10 items-center justify-between gap-3 border-b px-3 py-2 [--tw-border-style:var(--rule-style)] xl:px-4">
                    <span className="text-profit text-sm font-medium">
                      {selectedUnderlying} {selectedExpiry}{' '}
                      {selectedStrike !== null ? formatStrike(selectedStrike) : ''} CE{' '}
                      {METRIC_CONFIG[metric].label}
                    </span>
                    <span className="text-foreground font-mono text-base">
                      {latestSeriesValue('CE', metric)}
                    </span>
                  </div>
                  <div ref={refCallbacks[`${metric}-ce`]} className={CHART_HOST} />
                </div>
                <div className="min-w-0">
                  <div className="border-line flex min-h-10 items-center justify-between gap-3 border-b px-3 py-2 [--tw-border-style:var(--rule-style)] xl:px-4">
                    <span className="text-loss text-sm font-medium">
                      {selectedUnderlying} {selectedExpiry}{' '}
                      {selectedStrike !== null ? formatStrike(selectedStrike) : ''} PE{' '}
                      {METRIC_CONFIG[metric].label}
                    </span>
                    <span className="text-foreground font-mono text-base">
                      {latestSeriesValue('PE', metric)}
                    </span>
                  </div>
                  <div ref={refCallbacks[`${metric}-pe`]} className={CHART_HOST} />
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
