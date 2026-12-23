import { Check, ChevronsUpDown, History, RefreshCw } from 'lucide-react'
import { type Chart, createChart, darkTheme, lightTheme, type SeriesApi } from 'openalgo-charts'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  type ChartLadderBucket,
  oiTimeMachineApi,
  type SpotCandleBar,
  type StrikeDetailsResponse,
} from '@/api/oi-time-machine'
import { strikeProfileApi } from '@/api/strike-profile'
import { Navbar } from '@/components/layout/Navbar'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from '@/components/ui/command'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useMarketData } from '@/hooks/useMarketData'
import { useSupportedExchanges } from '@/hooks/useSupportedExchanges'
import { serverSentence } from '@/lib/serverSentence'
import { compactIndian, formatIndian, formatStrike } from '@/lib/trading/format'
import { useOITimeMachineStore } from '@/stores/oiTimeMachineStore'
import { useThemeStore } from '@/stores/themeStore'
import { showToast } from '@/utils/toast'

function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  const e = err as { name?: string; code?: string }
  return e.name === 'AbortError' || e.name === 'CanceledError' || e.code === 'ERR_CANCELED'
}

export default function OITimeMachine() {
  const { mode, appMode } = useThemeStore()
  const {
    toolsFnoExchanges: fnoExchanges,
    defaultToolsFnoExchange: defaultFnoExchange,
    defaultUnderlyings,
  } = useSupportedExchanges()
  const isDark = mode === 'dark' || appMode === 'analyzer'

  const {
    underlying: selectedUnderlying,
    exchange: selectedExchange,
    underlyingExchange,
    currentExpiry,
    selectedExpiry,
    availableExpiries,
    coverage,
    chartInterval,
    oiMetric,
    useSellerOI,
    autoRescanSec,
    isLoadingOlder,
    candles,
    candleByTs,
    strikes,
    ladderByTs,
    spotLevels,
    snapshotData,
    backfillStatus,
    storageInfo,
    dataHealth,
    lastError,
    alertDismissed,
    hoveredTs,
    pinnedTs,
    hydrateSeq,
    patchSeq,
    setContext,
    setSelectedExpiry,
    setChartInterval,
    setIsLoadingOlder,
    setOiMetric,
    toggleSellerOI,
    cycleAutoRescanSec,
    setHoveredTs,
    togglePinnedTs,
    setSnapshotData,
    setLastError,
    setAlertDismissed,
    hydrateChart,
    applyScanPatch,
    applyLiveWsTick,
  } = useOITimeMachineStore()

  const [underlyings, setUnderlyings] = useState<string[]>(
    defaultUnderlyings[defaultFnoExchange || 'NFO'] || ['NIFTY', 'BANKNIFTY', 'FINNIFTY']
  )
  const [underlyingOpen, setUnderlyingOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [selectedStrike, setSelectedStrike] = useState<number | null>(null)
  const [strikeDetails, setStrikeDetails] = useState<StrikeDetailsResponse | null>(null)

  const scanningRef = useRef(false)
  const loadingOlderRef = useRef(false)
  const chartAbortRef = useRef<AbortController | null>(null)
  const olderAbortRef = useRef<AbortController | null>(null)
  const snapAbortRef = useRef<AbortController | null>(null)
  const scanAbortRef = useRef<AbortController | null>(null)
  const chartReqSeqRef = useRef(0)
  const olderReqSeqRef = useRef(0)
  const scanReqSeqRef = useRef(0)
  const bootstrapReqSeqRef = useRef(0)
  const prevLogicalRangeRef = useRef<{ from: number; to: number } | null>(null)
  const loadOlderTriggerRef = useRef<() => void>(() => {})
  const tvMountRef = useRef<HTMLDivElement | null>(null)
  const tvChartRef = useRef<Chart | null>(null)
  const tvCandleRef = useRef<SeriesApi | null>(null)
  const tvNetOiRef = useRef<SeriesApi | null>(null)
  const tvPriceLinesRef = useRef<unknown[]>([])
  const oiPrimRef = useRef<{
    setData: (items: Array<{ k: number; peVal: number; ceVal: number }>, hl: Set<number>) => void
  } | null>(null)

  const spotExchange =
    underlyingExchange || (selectedExchange === 'BFO' ? 'BSE_INDEX' : 'NSE_INDEX')
  const { data: liveStream } = useMarketData({
    symbols: selectedUnderlying ? [{ symbol: selectedUnderlying, exchange: spotExchange }] : [],
    mode: 'Quote',
    enabled: Boolean(selectedUnderlying && spotExchange),
    autoReconnect: true,
  })

  useEffect(() => {
    if (!fnoExchanges.some((ex) => ex.value === selectedExchange) && defaultFnoExchange) {
      setContext(selectedUnderlying, defaultFnoExchange)
    }
  }, [defaultFnoExchange, fnoExchanges, selectedExchange, selectedUnderlying, setContext])

  useEffect(() => {
    let active = true
    strikeProfileApi
      .getUnderlyings(selectedExchange)
      .then((res) => {
        if (!active) return
        if (res.status === 'success' && res.underlyings?.length) {
          setUnderlyings(res.underlyings)
          if (!res.underlyings.includes(selectedUnderlying)) {
            setContext(res.underlyings[0], selectedExchange)
          }
        }
      })
      .catch(() => {
        if (active) setUnderlyings(defaultUnderlyings[selectedExchange] || ['NIFTY'])
      })
    return () => {
      active = false
    }
  }, [selectedExchange, defaultUnderlyings, selectedUnderlying, setContext])

  const loadChart = useCallback(
    async (refreshSpot = false) => {
      chartAbortRef.current?.abort()
      const controller = new AbortController()
      chartAbortRef.current = controller
      chartReqSeqRef.current += 1
      const reqId = chartReqSeqRef.current
      try {
        const res = await oiTimeMachineApi.getChart(
          {
            underlying: selectedUnderlying,
            exchange: selectedExchange,
            interval: chartInterval,
            expiry: selectedExpiry || undefined,
            action: 'ensure_live',
            bars_limit: 900,
            refresh_spot: refreshSpot,
          },
          controller.signal
        )
        if (reqId !== chartReqSeqRef.current || controller.signal.aborted) return
        if (res.status === 'success') hydrateChart(res)
      } catch (err) {
        if (isAbortError(err) || reqId !== chartReqSeqRef.current) return
        // Silent if memory window has no bars yet
      } finally {
        if (chartAbortRef.current === controller) chartAbortRef.current = null
      }
    },
    [selectedUnderlying, selectedExchange, chartInterval, selectedExpiry, hydrateChart]
  )

  const loadOlderBars = useCallback(async () => {
    const st = useOITimeMachineStore.getState()
    if (loadingOlderRef.current || st.coverage?.exhausted_left) return
    const earliest = st.coverage?.earliest_ts ?? st.candles[0]?.ts
    if (!earliest) return

    olderAbortRef.current?.abort()
    const controller = new AbortController()
    olderAbortRef.current = controller
    olderReqSeqRef.current += 1
    const reqId = olderReqSeqRef.current
    loadingOlderRef.current = true
    setIsLoadingOlder(true)
    const curRange = tvChartRef.current?.getVisibleLogicalRange?.()
    if (curRange && Number.isFinite(curRange.from) && Number.isFinite(curRange.to)) {
      prevLogicalRangeRef.current = { from: curRange.from, to: curRange.to }
    }
    try {
      const res = await oiTimeMachineApi.getChart(
        {
          underlying: selectedUnderlying,
          exchange: selectedExchange,
          interval: chartInterval,
          expiry: selectedExpiry || undefined,
          action: 'scroll_left',
          before_ts: earliest,
          bars_limit: 900,
          refresh_spot: false,
        },
        controller.signal
      )
      if (reqId !== olderReqSeqRef.current || controller.signal.aborted) return
      if (res.status === 'success') {
        hydrateChart(res)
      } else {
        prevLogicalRangeRef.current = null
        const msg = serverSentence(res, 'Older OI history fetch failed')
        setLastError({ code: 'SCROLL_LEFT_FAILED', title: 'Older History Load Failed', detail: msg })
        showToast.error(msg)
      }
    } catch (err) {
      if (isAbortError(err) || reqId !== olderReqSeqRef.current) return
      prevLogicalRangeRef.current = null
      const msg = serverSentence(err, 'Failed to load older OI history')
      setLastError({ code: 'SCROLL_LEFT_ERROR', title: 'Older History Load Error', detail: msg })
      showToast.error(msg)
    } finally {
      if (olderAbortRef.current === controller) olderAbortRef.current = null
      if (reqId === olderReqSeqRef.current) {
        loadingOlderRef.current = false
        setIsLoadingOlder(false)
      }
    }
  }, [selectedUnderlying, selectedExchange, chartInterval, selectedExpiry, hydrateChart, setIsLoadingOlder, setLastError])

  useEffect(() => {
    loadOlderTriggerRef.current = () => {
      void loadOlderBars()
    }
  }, [loadOlderBars])

  const runLiveScan = useCallback(async () => {
    if (scanningRef.current) return
    scanningRef.current = true
    scanAbortRef.current?.abort()
    const controller = new AbortController()
    scanAbortRef.current = controller
    scanReqSeqRef.current += 1
    const reqId = scanReqSeqRef.current
    setIsLoading(true)
    try {
      const res = await oiTimeMachineApi.scanLive(
        {
          underlying: selectedUnderlying,
          exchange: selectedExchange,
          interval: chartInterval,
          expiry: selectedExpiry || undefined,
        },
        controller.signal
      )
      if (reqId !== scanReqSeqRef.current || controller.signal.aborted) return
      if (res.status === 'success') {
        const hadCandles = useOITimeMachineStore.getState().candles.length > 0
        applyScanPatch(res.chart_patch, res)
        if (!hadCandles) await loadChart(false)
      } else {
        const msg = serverSentence(res, 'Live OI scan failed')
        setLastError({ code: 'SCAN_FAILED', title: 'Live OI Scan Failed', detail: msg })
        showToast.error(msg)
      }
    } catch (err) {
      if (isAbortError(err) || reqId !== scanReqSeqRef.current) return
      const msg = serverSentence(err, 'Failed to scan live OI')
      setLastError({ code: 'SCAN_ERROR', title: 'Live OI Scan Error', detail: msg })
      showToast.error(msg)
    } finally {
      if (scanAbortRef.current === controller) scanAbortRef.current = null
      if (reqId === scanReqSeqRef.current) {
        scanningRef.current = false
        setIsLoading(false)
      }
    }
  }, [selectedUnderlying, selectedExchange, chartInterval, selectedExpiry, applyScanPatch, loadChart, setLastError])

  const bootstrap = useCallback(async () => {
    snapAbortRef.current?.abort()
    const controller = new AbortController()
    snapAbortRef.current = controller
    bootstrapReqSeqRef.current += 1
    const bootId = bootstrapReqSeqRef.current
    setIsLoading(true)
    try {
      const snap = await oiTimeMachineApi
        .getSnapshot(
          {
            underlying: selectedUnderlying,
            exchange: selectedExchange,
            expiry: selectedExpiry || undefined,
          },
          controller.signal
        )
        .catch(() => null)
      if (bootId !== bootstrapReqSeqRef.current || controller.signal.aborted) return
      if (snap?.status === 'success') setSnapshotData(snap)
      await loadChart(true)
      if (bootId !== bootstrapReqSeqRef.current || controller.signal.aborted) return
      const st = useOITimeMachineStore.getState()
      if (!st.snapshotData && (!st.candles.length || !st.candles.some((c) => c.has_oi))) {
        await runLiveScan()
      }
    } finally {
      if (snapAbortRef.current === controller) snapAbortRef.current = null
      if (bootId === bootstrapReqSeqRef.current) setIsLoading(false)
    }
  }, [selectedUnderlying, selectedExchange, selectedExpiry, setSnapshotData, loadChart, runLiveScan])

  const inspectStrike = useCallback(
    async (strike: number) => {
      setSelectedStrike(strike)
      try {
        const res = await oiTimeMachineApi.getStrikeDetails({
          underlying: selectedUnderlying,
          exchange: selectedExchange,
          strike,
          expiry: selectedExpiry || currentExpiry || undefined,
        })
        if (res.status === 'success') setStrikeDetails(res)
      } catch (err) {
        showToast.error(serverSentence(err, 'Failed to load strike details'))
      }
    },
    [selectedUnderlying, selectedExchange, selectedExpiry, currentExpiry]
  )

  useEffect(() => {
    void bootstrap()
    return () => {
      chartReqSeqRef.current += 1
      olderReqSeqRef.current += 1
      scanReqSeqRef.current += 1
      bootstrapReqSeqRef.current += 1
      chartAbortRef.current?.abort()
      olderAbortRef.current?.abort()
      snapAbortRef.current?.abort()
      scanAbortRef.current?.abort()
      scanningRef.current = false
      loadingOlderRef.current = false
      prevLogicalRangeRef.current = null
      setIsLoadingOlder(false)
    }
  }, [bootstrap, setIsLoadingOlder])

  // Automatic 1-minute (default) / 15-second live rescan
  useEffect(() => {
    if (autoRescanSec <= 0) return
    const timer = window.setInterval(runLiveScan, autoRescanSec * 1000)
    return () => window.clearInterval(timer)
  }, [autoRescanSec, runLiveScan])

  // Background Phase-2 wing strike refresh when progressive backfill is running
  useEffect(() => {
    if (!backfillStatus?.wings_pending) return
    const timer = window.setInterval(() => {
      loadChart(false)
    }, 4000)
    return () => window.clearInterval(timer)
  }, [backfillStatus?.wings_pending, loadChart])

  const activeCandle: SpotCandleBar | null = useMemo(() => {
    if (!candles.length) return null
    const target = hoveredTs ?? pinnedTs
    if (target !== null) {
      return (
        candleByTs[String(target)] ||
        candles.reduce((best, c) =>
          Math.abs(c.ts - target) < Math.abs(best.ts - target) ? c : best
        )
      )
    }
    for (let i = candles.length - 1; i >= 0; i--) {
      if (ladderByTs[String(candles[i].ts)]) return candles[i]
    }
    return candles[candles.length - 1]
  }, [candles, candleByTs, ladderByTs, hoveredTs, pinnedTs])

  const activeBucket: ChartLadderBucket | null = useMemo(() => {
    if (activeCandle && ladderByTs[String(activeCandle.ts)]) {
      return ladderByTs[String(activeCandle.ts)]
    }
    if (hoveredTs === null && pinnedTs === null && snapshotData?.strike_rows) {
      const curExp = currentExpiry || snapshotData.expiries?.[0]?.expiry || ''
      const map: ChartLadderBucket['strikes'] = {}
      snapshotData.strike_rows.forEach((r) => {
        const cell = curExp && r.by_tier ? r.by_tier[curExp] : null
        if (cell) {
          map[Number.isInteger(r.strike) ? String(r.strike) : String(r.strike)] = {
            ce_oi: cell.ce_oi || 0,
            pe_oi: cell.pe_oi || 0,
            ce_chg: r.ce_session_chg_oi || 0,
            pe_chg: r.pe_session_chg_oi || 0,
            ce_bar_doi: cell.ce_delta_oi || 0,
            pe_bar_doi: cell.pe_delta_oi || 0,
            seller_ce_oi: (cell.ce_oi || 0) * (cell.ce_purity || 1),
            seller_pe_oi: (cell.pe_oi || 0) * (cell.pe_purity || 1),
          }
        }
      })
      if (Object.keys(map).length) {
        return {
          ts: activeCandle?.ts || 0,
          label: activeCandle?.label || 'LIVE',
          spot_price: snapshotData.spot_price || 0,
          atm_strike: snapshotData.atm_strike || 0,
          total_ce_oi: 0,
          total_pe_oi: 0,
          ce_chg_total: 0,
          pe_chg_total: 0,
          candle_ce_doi: 0,
          candle_pe_doi: 0,
          strikes: map,
        }
      }
    }
    return null
  }, [activeCandle, ladderByTs, hoveredTs, pinnedTs, snapshotData, currentExpiry])

  const ascStrikes = useMemo(() => {
    const s = new Set<number>(strikes)
    if (!s.size && activeBucket) {
      Object.keys(activeBucket.strikes).forEach((k) => s.add(Number(k)))
    }
    return Array.from(s).sort((a, b) => a - b)
  }, [strikes, activeBucket])

  const threeAtmStrikes = useMemo(() => {
    if (!ascStrikes.length) return { atmStrike: 0, trioDesc: [] as number[] }
    const spotRef = activeCandle?.close || activeBucket?.spot_price || snapshotData?.spot_price || 0
    let atmIdx = 0
    let bestD = Number.POSITIVE_INFINITY
    ascStrikes.forEach((k, idx) => {
      const d = Math.abs(k - spotRef)
      if (d < bestD) {
        bestD = d
        atmIdx = idx
      }
    })
    const start = Math.max(0, Math.min(ascStrikes.length - 3, atmIdx - 1))
    return {
      atmStrike: ascStrikes[atmIdx],
      trioDesc: ascStrikes.slice(start, start + 3).sort((a, b) => b - a),
    }
  }, [ascStrikes, activeCandle, activeBucket, snapshotData?.spot_price])

  // Build fullscreen OpenAlgo Chart engine + price-aligned Right OI bars
  useEffect(() => {
    const container = tvMountRef.current
    if (!container) return
    const baseTheme = isDark ? darkTheme : lightTheme
    const tvChart = createChart(container, {
      theme: {
        ...baseTheme,
        upColor: '#0f9d8a',
        downColor: '#ef5350',
        wickUpColor: '#0f9d8a',
        wickDownColor: '#ef5350',
      },
      timeScale: { rightOffset: 24 },
      axisChrome: { barCountdown: true },
      ariaLabel: 'Fullscreen Spot Live Chart',
    })
    const candles = tvChart.addSeries('candlestick', {
      priceFormat: { type: 'price', precision: 2, minMove: 0.05 },
    })
    const netOi = tvChart.addSeries('histogram', {
      paneIndex: 0,
      priceScaleId: '',
      priceFormat: { type: 'volume' },
    })
    netOi.priceScale().setOptions({ marginTop: 0.84, marginBottom: 0 })

    class OIProfilePrimitive {
      private host: { requestUpdate?: () => void } | null = null
      private items: Array<{ k: number; peVal: number; ceVal: number }> = []
      private hl = new Set<number>()
      attached(host: { requestUpdate?: () => void }) {
        this.host = host
      }
      detached() {
        this.host = null
      }
      zOrder() {
        return 'top' as const
      }
      autoscaleInfo() {
        return null
      }
      setData(items: Array<{ k: number; peVal: number; ceVal: number }>, hl: Set<number>) {
        this.items = items
        this.hl = hl
        this.host?.requestUpdate?.()
      }
      draw(
        ctx: CanvasRenderingContext2D,
        view: {
          dpr?: number
          plotWidth: number
          plotHeight: number
          priceScale?: { priceToY: (p: number) => number }
        }
      ) {
        if (!this.items.length || !view.priceScale) return
        const dpr = view.dpr || 1
        const plotW = Math.round(view.plotWidth * dpr)
        const plotH = Math.round(view.plotHeight * dpr)
        const maxBarPx = Math.min(230 * dpr, plotW * 0.25)
        const maxVal = Math.max(
          1,
          ...this.items.map((r) => Math.max(Math.abs(r.ceVal), Math.abs(r.peVal)))
        )
        const barH = Math.max(2 * dpr, Math.min(8 * dpr, Math.floor(9 * dpr)))
        const gap = Math.max(1 * dpr, Math.round(1.5 * dpr))

        ctx.save()
        for (const item of this.items) {
          const yCss = view.priceScale.priceToY(item.k)
          if (!Number.isFinite(yCss)) continue
          const y = Math.round(yCss * dpr)
          if (y < -barH * 2 || y > plotH + barH * 2) continue
          if (this.hl.has(item.k)) {
            ctx.fillStyle = 'rgba(34,211,238,0.07)'
            ctx.fillRect(
              plotW - maxBarPx - 48 * dpr,
              y - barH - gap,
              maxBarPx + 48 * dpr,
              barH * 2 + gap * 2
            )
          }
          if (item.ceVal !== 0) {
            const wCe = Math.max(2 * dpr, (Math.abs(item.ceVal) / maxVal) * maxBarPx)
            ctx.fillStyle = item.ceVal < 0 ? 'rgba(245,158,11,0.85)' : 'rgba(239,83,80,0.88)'
            ctx.fillRect(plotW - wCe, y - gap / 2 - barH, wCe, barH)
          }
          if (item.peVal !== 0) {
            const wPe = Math.max(2 * dpr, (Math.abs(item.peVal) / maxVal) * maxBarPx)
            ctx.fillStyle = item.peVal < 0 ? 'rgba(245,158,11,0.85)' : 'rgba(15,157,138,0.90)'
            ctx.fillRect(plotW - wPe, y + gap / 2, wPe, barH)
          }
        }
        ctx.restore()
      }
    }

    const prim = new OIProfilePrimitive()
    const hostAny = tvChart as unknown as {
      _primitives?: { _addPrimitive: (pane: number, p: unknown) => void }
    }
    hostAny._primitives?._addPrimitive(0, prim)

    tvChartRef.current = tvChart
    tvCandleRef.current = candles
    tvNetOiRef.current = netOi
    oiPrimRef.current = prim

    let lastHoverTime: number | null = null
    const offCross = tvChart.subscribeCrosshairMove((ev) => {
      const t = typeof ev?.time === 'number' ? ev.time : null
      lastHoverTime = t
      setHoveredTs(t)
    })
    let scrollTimer: number | null = null
    const maybeTriggerScrollLeft = (ev: { logicalFrom?: number }) => {
      if (typeof ev?.logicalFrom !== 'number' || ev.logicalFrom > 8) return
      if (loadingOlderRef.current) return
      const st = useOITimeMachineStore.getState()
      if (!st.candles.length || st.coverage?.exhausted_left) return
      if (scrollTimer !== null) window.clearTimeout(scrollTimer)
      scrollTimer = window.setTimeout(() => {
        loadOlderTriggerRef.current()
      }, 180)
    }
    const offPan = tvChart.on('pan', maybeTriggerScrollLeft)
    const offZoom = tvChart.on('zoom', maybeTriggerScrollLeft)
    const onContainerClick = () => {
      if (typeof lastHoverTime === 'number') {
        togglePinnedTs(lastHoverTime)
      }
    }
    container.addEventListener('click', onContainerClick)

    return () => {
      if (scrollTimer !== null) window.clearTimeout(scrollTimer)
      offPan()
      offZoom()
      offCross()
      container.removeEventListener('click', onContainerClick)
      tvChart.destroy()
      container.innerHTML = ''
      tvChartRef.current = null
      tvCandleRef.current = null
      tvNetOiRef.current = null
      oiPrimRef.current = null
      tvPriceLinesRef.current = []
    }
  }, [isDark, setHoveredTs, togglePinnedTs])

  const syncPriceLines = useCallback(() => {
    const tvChart = tvChartRef.current
    if (!tvChart) return
    for (const pl of tvPriceLinesRef.current) {
      try {
        tvChart.removePrimitive(pl as never)
      } catch {
        // ignore stale
      }
    }
    tvPriceLinesRef.current = []
    const lv = spotLevels
    if (!lv) return
    const mp = useSellerOI
      ? (lv.max_pain_seller ?? lv.max_pain_strike)
      : (lv.max_pain_raw ?? lv.max_pain_strike)
    const mpLabel = useSellerOI ? 'Max Pain (Seller)' : 'Max Pain (Raw)'
    const specs = [
      {
        id: 'expected-move',
        price: lv.expected_high,
        color: '#22d3ee',
        lineStyle: 'dotted' as const,
        leftLabel: lv.expected_high ? `Expected move ${Math.round(lv.expected_high)}` : '',
      },
      {
        id: 'resistance-strike',
        price: lv.primary_call_fortress,
        color: '#ef5350',
        lineStyle: 'dotted' as const,
        leftLabel: lv.primary_call_fortress ? `Resistance strike ${Math.round(lv.primary_call_fortress)}` : '',
      },
      {
        id: 'max-pain',
        price: mp,
        color: '#f59e0b',
        lineStyle: 'dashed' as const,
        leftLabel: mp ? `${mpLabel} ${Math.round(mp)}` : '',
      },
      {
        id: 'support-strike',
        price: lv.primary_put_fortress,
        color: '#26a69a',
        lineStyle: 'dotted' as const,
        leftLabel: lv.primary_put_fortress ? `Support strike ${Math.round(lv.primary_put_fortress)}` : '',
      },
    ]
    for (const spec of specs) {
      if (spec.price && spec.price > 0) {
        const pl = tvChart.addPriceLine(
          {
            id: spec.id,
            price: spec.price,
            color: spec.color,
            lineWidth: 1,
            lineStyle: spec.lineStyle,
            leftLabel: spec.leftLabel,
            extentFromRight: 0.64,
          },
          0
        )
        if (pl) tvPriceLinesRef.current.push(pl)
      }
    }
  }, [spotLevels, useSellerOI])

  // Full hydrate on initial load / timeframe switch / scroll-left reload
  useEffect(() => {
    if (!hydrateSeq) return
    const tvChart = tvChartRef.current
    const candlesSeries = tvCandleRef.current
    const netOiSeries = tvNetOiRef.current
    if (!tvChart || !candlesSeries || !netOiSeries) return
    const st = useOITimeMachineStore.getState()
    const exch = st.underlyingExchange || (st.exchange === 'BFO' ? 'BSE_INDEX' : 'NSE_INDEX')

    tvChart.setDataContext({
      symbol: st.underlying,
      exchange: exch,
      interval: st.chartInterval,
    })
    candlesSeries.setData(
      st.candles.map((c) => ({
        time: c.ts,
        open: c.open,
        high: c.high,
        low: c.low,
        close: c.close,
        volume: 0,
      }))
    )
    netOiSeries.setData(
      st.candles.map((c) => ({
        time: c.ts,
        open: 0,
        high: Math.abs(c.net_candle_doi || 0),
        low: 0,
        close: Math.abs(c.net_candle_doi || 0),
        color: (c.net_candle_doi || 0) >= 0 ? 'rgba(15,157,138,0.55)' : 'rgba(239,83,80,0.55)',
      }))
    )
    if (st.candles.length) {
      if (st.lastPrependedCount > 0 && prevLogicalRangeRef.current) {
        const pr = prevLogicalRangeRef.current
        prevLogicalRangeRef.current = null
        try {
          tvChart.setVisibleLogicalRange({
            from: pr.from + st.lastPrependedCount,
            to: pr.to + st.lastPrependedCount,
          })
        } catch {
          tvChart.fitContent()
        }
      } else {
        prevLogicalRangeRef.current = null
        tvChart.fitContent()
      }
    }
  }, [hydrateSeq])

  // Incremental live patch update from Scan Live / Auto 1m rescan (no full reload or zoom reset)
  useEffect(() => {
    if (!patchSeq) return
    const tvChart = tvChartRef.current
    const candlesSeries = tvCandleRef.current
    const netOiSeries = tvNetOiRef.current
    if (!tvChart || !candlesSeries || !netOiSeries) return
    const st = useOITimeMachineStore.getState()
    const bar = st.lastPatchedBar
    if (!bar) return

    if (st.lastPatchWasNewBar) {
      candlesSeries.setData(
        st.candles.map((c) => ({
          time: c.ts,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
          volume: 0,
        }))
      )
      netOiSeries.setData(
        st.candles.map((c) => ({
          time: c.ts,
          open: 0,
          high: Math.abs(c.net_candle_doi || 0),
          low: 0,
          close: Math.abs(c.net_candle_doi || 0),
          color: (c.net_candle_doi || 0) >= 0 ? 'rgba(15,157,138,0.55)' : 'rgba(239,83,80,0.55)',
        }))
      )
    } else {
      candlesSeries.update({
        time: bar.ts,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
        volume: 0,
      })
      netOiSeries.update({
        time: bar.ts,
        open: 0,
        high: Math.abs(bar.net_candle_doi || 0),
        low: 0,
        close: Math.abs(bar.net_candle_doi || 0),
        color:
          (bar.net_candle_doi || 0) >= 0 ? 'rgba(15,157,138,0.55)' : 'rgba(239,83,80,0.55)',
      })
    }
  }, [patchSeq])

  // Keep price lines synced with latest Spot / Max Pain / Support / Resistance levels
  useEffect(() => {
    if (hydrateSeq || patchSeq || spotLevels) syncPriceLines()
  }, [hydrateSeq, patchSeq, spotLevels, syncPriceLines])

  // Sync on-chart Right OI bars (Total OI vs Session Change OI)
  useEffect(() => {
    const prim = oiPrimRef.current
    if (!prim) return
    if (!activeBucket || !ascStrikes.length) {
      prim.setData([], new Set(threeAtmStrikes.trioDesc))
      return
    }
    const items = [...ascStrikes].reverse().map((k) => {
      const d = activeBucket.strikes[Number.isInteger(k) ? String(k) : String(k)]
      const peVal = d
        ? oiMetric === 'chg'
          ? d.pe_chg
          : useSellerOI
            ? d.seller_pe_oi
            : d.pe_oi
        : 0
      const ceVal = d
        ? oiMetric === 'chg'
          ? d.ce_chg
          : useSellerOI
            ? d.seller_ce_oi
            : d.ce_oi
        : 0
      return { k, peVal, ceVal }
    })
    prim.setData(items, new Set(threeAtmStrikes.trioDesc))
  }, [activeBucket, ascStrikes, oiMetric, useSellerOI, threeAtmStrikes])

  const liveTick = liveStream.get(`${spotExchange}:${selectedUnderlying}`)?.data
  const liveLtp = liveTick?.ltp
  const liveTs = liveTick?.timestamp
  useEffect(() => {
    const candlesSeries = tvCandleRef.current
    const netOiSeries = tvNetOiRef.current
    if (!candlesSeries || liveLtp == null || !Number.isFinite(liveLtp)) return
    const bar = applyLiveWsTick(liveLtp, liveTs)
    if (!bar) return
    candlesSeries.update({
      time: bar.ts,
      open: bar.open,
      high: bar.high,
      low: bar.low,
      close: bar.close,
      volume: 0,
    })
    if (netOiSeries) {
      netOiSeries.update({
        time: bar.ts,
        open: 0,
        high: Math.abs(bar.net_candle_doi || 0),
        low: 0,
        close: Math.abs(bar.net_candle_doi || 0),
        color:
          (bar.net_candle_doi || 0) >= 0 ? 'rgba(15,157,138,0.55)' : 'rgba(239,83,80,0.55)',
      })
    }
  }, [liveLtp, liveTs, applyLiveWsTick])

  return (
    <div className="flex flex-col h-screen w-screen overflow-hidden bg-background">
      <Navbar menuOpen={menuOpen} onMenuOpenChange={setMenuOpen} />
      {/* Slim Fullscreen Chart Control Header (Always Pinned Below Navbar) */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 border-b bg-card shrink-0 z-30">
        <div className="flex flex-wrap items-center gap-2">
          <Select value={selectedExchange} onValueChange={(ex) => setContext(selectedUnderlying, ex)}>
            <SelectTrigger className="w-[82px] h-7 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {fnoExchanges.map((ex) => (
                <SelectItem key={ex.value} value={ex.value}>
                  {ex.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Popover open={underlyingOpen} onOpenChange={setUnderlyingOpen}>
            <PopoverTrigger asChild>
              <Button variant="outline" size="sm" role="combobox" className="h-7 px-2.5 text-xs">
                {selectedUnderlying}
                <ChevronsUpDown className="ml-1.5 h-3.5 w-3.5 opacity-50" />
              </Button>
            </PopoverTrigger>
            <PopoverContent className="w-[180px] p-0">
              <Command>
                <CommandInput placeholder="Symbol..." />
                <CommandList>
                  <CommandEmpty>No symbol found.</CommandEmpty>
                  <CommandGroup>
                    {underlyings.map((sym) => (
                      <CommandItem
                        key={sym}
                        value={sym}
                        onSelect={() => {
                          setContext(sym, selectedExchange)
                          setUnderlyingOpen(false)
                        }}
                      >
                        <Check
                          className={`mr-2 h-3.5 w-3.5 ${selectedUnderlying === sym ? 'opacity-100' : 'opacity-0'}`}
                        />
                        {sym}
                      </CommandItem>
                    ))}
                  </CommandGroup>
                </CommandList>
              </Command>
            </PopoverContent>
          </Popover>

          <Select
            value={selectedExpiry || currentExpiry || availableExpiries[0]?.expiry || ''}
            onValueChange={(val) => {
              if (val) setSelectedExpiry(val)
            }}
          >
            <SelectTrigger
              className="h-7 w-[148px] px-2 text-xs font-mono text-emerald-500 border-emerald-500/40"
              aria-label="Select Option Expiry"
            >
              <SelectValue placeholder={currentExpiry || 'Expiry'} />
            </SelectTrigger>
            <SelectContent>
              {(availableExpiries.length
                ? availableExpiries
                : currentExpiry
                  ? [{ expiry: currentExpiry, tier: 'WEEKLY' as const, expiry_date: '', dte: 0 }]
                  : []
              ).map((slot) => (
                <SelectItem key={slot.expiry} value={slot.expiry} className="text-xs font-mono">
                  {slot.expiry} • {slot.tier.slice(0, 1)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          <Badge
            variant="outline"
            className="h-7 text-[11px] font-mono"
            title={
              [
                storageInfo?.mode ? `Mode: ${storageInfo.mode}` : 'Hybrid L1+DB',
                storageInfo?.source ? `Source: ${storageInfo.source}` : '',
                storageInfo?.cached_days?.length ? `DB Days: ${storageInfo.cached_days.join(', ')}` : '',
                coverage?.earliest_label && coverage?.latest_label
                  ? `Range: ${coverage.earliest_label} -> ${coverage.latest_label}`
                  : '',
              ]
                .filter(Boolean)
                .join(' • ')
            }
          >
            {storageInfo?.mode === 'HYBRID' ? 'L1+DB' : storageInfo?.mode === 'DB' ? 'DB' : 'RAM'}{' '}
            {Object.keys(ladderByTs).length}/{candles.length}
            {storageInfo?.source ? ` • ${storageInfo.source}` : ''}
            {backfillStatus?.wings_pending ? ' • wings...' : ''}
          </Badge>

          <div className="flex items-center border rounded p-0.5 bg-background">
            {(['1m', '3m'] as const).map((tf) => (
              <Button
                key={tf}
                size="sm"
                variant={chartInterval === tf ? 'default' : 'ghost'}
                className="h-6 px-2 text-[11px]"
                onClick={() => setChartInterval(tf)}
              >
                {tf}
              </Button>
            ))}
          </div>

          <div className="flex items-center border rounded p-0.5 bg-background">
            <Button
              size="sm"
              variant={oiMetric === 'total' ? 'default' : 'ghost'}
              className="h-6 px-2 text-[11px]"
              onClick={() => setOiMetric('total')}
            >
              Total OI
            </Button>
            <Button
              size="sm"
              variant={oiMetric === 'chg' ? 'default' : 'ghost'}
              className="h-6 px-2 text-[11px]"
              onClick={() => setOiMetric('chg')}
            >
              Session Change OI
            </Button>
          </div>

          <Button
            size="sm"
            variant={useSellerOI ? 'default' : 'outline'}
            className="h-7 px-2 text-[11px]"
            onClick={toggleSellerOI}
          >
            {useSellerOI ? 'Seller Seated' : 'Raw OI'}
          </Button>
        </div>

        <div className="flex items-center gap-1.5">
          {(() => {
            const cnt = (dataHealth.issues?.length || 0) + (lastError ? 1 : 0)
            const hasCrit = Boolean(lastError) || dataHealth.issues?.some((i) => i.severity === 'CRITICAL')
            return (
              <Badge
                variant="outline"
                onClick={() => setAlertDismissed(false)}
                className={`h-7 text-[11px] cursor-pointer ${
                  cnt === 0
                    ? 'text-emerald-500 border-emerald-500/40'
                    : hasCrit
                      ? 'text-rose-400 border-rose-500/60 bg-rose-500/15'
                      : 'text-amber-400 border-amber-500/60 bg-amber-500/15'
                }`}
              >
                {cnt === 0 ? 'Data OK' : hasCrit ? `CRITICAL (${cnt})` : `WARN (${cnt})`}
              </Badge>
            )
          })()}
          {pinnedTs !== null && (
            <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => togglePinnedTs(null)}>
              Unpin
            </Button>
          )}
          <Button size="sm" className="h-7 px-2.5 text-xs" onClick={runLiveScan} disabled={isLoading}>
            <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
            {isLoading ? 'Scanning...' : 'Scan Live'}
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-7 px-2.5 text-xs"
            onClick={() => void loadOlderBars()}
            disabled={isLoadingOlder || Boolean(coverage?.exhausted_left) || !candles.length}
            title={
              coverage?.exhausted_left
                ? 'Earliest available trading window already loaded'
                : 'Fetch earlier trading day into memory (auto-loads when scrolling left)'
            }
          >
            <History className="mr-1.5 h-3.5 w-3.5" />
            {coverage?.exhausted_left
              ? 'Earliest Loaded'
              : isLoadingOlder
                ? 'Loading Older...'
                : 'Load Older'}
          </Button>
          <Button
            size="sm"
            variant={autoRescanSec > 0 ? 'default' : 'outline'}
            className="h-7 px-2 text-xs"
            onClick={cycleAutoRescanSec}
          >
            {autoRescanSec === 60 ? 'Auto 1m: ON' : autoRescanSec > 0 ? `Auto ${autoRescanSec}s: ON` : 'Auto: OFF'}
          </Button>
          <Button
            size="sm"
            variant="outline"
            className="h-7 px-2 text-xs"
            onClick={() => tvChartRef.current?.fitContent()}
          >
            Fit
          </Button>
        </div>
      </div>

      {/* Immediate Live + DB Data Integrity Alert Strip */}
      {(() => {
        const allIssues = [
          ...(lastError ? [{ severity: 'CRITICAL' as const, scope: 'FEED', ...lastError }] : []),
          ...(dataHealth.issues || []),
        ]
        if (!allIssues.length || alertDismissed) return null
        const hasCrit = allIssues.some((i) => i.severity === 'CRITICAL')
        return (
          <div
            className={`flex flex-wrap items-center justify-between gap-2 px-3 py-1.5 text-xs border-b shrink-0 ${
              hasCrit ? 'bg-rose-950/60 border-l-4 border-l-rose-500' : 'bg-amber-950/50 border-l-4 border-l-amber-500'
            }`}
          >
            <div className="flex flex-wrap items-center gap-2">
              <strong className={hasCrit ? 'text-rose-400' : 'text-amber-400'}>
                {hasCrit ? 'DATA INTEGRITY ERROR:' : 'DATA WARNING:'}
              </strong>
              {allIssues.slice(0, 4).map((iss, idx) => (
                <span key={`${iss.code}-${idx}`} className="rounded border border-white/15 bg-background/70 px-2 py-0.5 text-[11px]">
                  <b>[{iss.scope}:{iss.code}]</b> {iss.title} — <span className="text-muted-foreground">{iss.detail}</span>
                </span>
              ))}
            </div>
            <Button size="sm" variant="ghost" className="h-6 px-2 text-[11px]" onClick={() => setAlertDismissed(true)}>
              Hide
            </Button>
          </div>
        )
      })()}

      {/* 100% Fullscreen OpenAlgo Chart */}
      <div className="relative flex-1 min-h-0 w-full">
        <div ref={tvMountRef} className="absolute inset-0" />

        {activeBucket && (
          <div className="pointer-events-none absolute right-20 top-2 z-10 rounded border bg-background/90 px-2.5 py-1 text-[11px] font-mono">
            Right: <b>{oiMetric === 'chg' ? 'Session Change OI' : useSellerOI ? 'Total OI (Seller)' : 'Total OI (Raw)'}</b>
            <span className="ml-2 text-muted-foreground">
              PCR {activeBucket.total_ce_oi > 0 ? (activeBucket.total_pe_oi / activeBucket.total_ce_oi).toFixed(2) : '—'}
            </span>
          </div>
        )}

        {activeCandle && (
          <div className="pointer-events-none absolute left-3 top-2 z-10 flex flex-col gap-1.5 max-w-[calc(100%-300px)]">
            <div className="rounded border bg-background/90 px-2.5 py-1 text-xs flex flex-wrap gap-3 font-mono tabular-nums">
              <b>
                {selectedUnderlying} • {chartInterval}
                {currentExpiry ? ` • ${currentExpiry}` : ''}
              </b>
              <span className="text-muted-foreground">{activeCandle.label} IST</span>
              <span>
                O <b>{formatIndian(activeCandle.open, 2)}</b> H <b>{formatIndian(activeCandle.high, 2)}</b> L{' '}
                <b>{formatIndian(activeCandle.low, 2)}</b> C <b>{formatIndian(activeCandle.close, 2)}</b>
              </span>
            </div>

            {activeBucket && threeAtmStrikes.trioDesc.length > 0 && (() => {
              const rows = threeAtmStrikes.trioDesc
                .map((k) => ({ k, row: activeBucket.strikes[Number.isInteger(k) ? String(k) : String(k)] }))
                .filter((x) => Boolean(x.row))
              const maxAbs = Math.max(
                1,
                ...rows.map((x) => Math.max(Math.abs(x.row!.pe_bar_doi), Math.abs(x.row!.ce_bar_doi)))
              )
              const netPe = rows.reduce((acc, x) => acc + (x.row?.pe_bar_doi || 0), 0)
              const netCe = rows.reduce((acc, x) => acc + (x.row?.ce_bar_doi || 0), 0)
              return (
                <div className="pointer-events-auto rounded border bg-background/95 px-2.5 py-2 text-[11px] font-mono tabular-nums w-fit space-y-1">
                  <div className="flex items-center justify-between gap-4 border-b pb-1">
                    <span className="font-semibold">
                      Left: {chartInterval} Candle OI Change <span className="text-muted-foreground">(ATM±1)</span>
                    </span>
                    <span className="text-[10px] text-muted-foreground">Click strike for state</span>
                  </div>
                  <div className="grid grid-cols-[84px_124px_124px_76px] gap-2 text-[10px] uppercase text-muted-foreground font-semibold px-1">
                    <span>Strike</span>
                    <span>PE {chartInterval} ΔOI</span>
                    <span>CE {chartInterval} ΔOI</span>
                    <span>Signal</span>
                  </div>
                  {rows.map(({ k, row }) => {
                    const isAtm = Math.abs(k - threeAtmStrikes.atmStrike) < 1e-6
                    const wPe = Math.min(100, Math.round((Math.abs(row!.pe_bar_doi) / maxAbs) * 100))
                    const wCe = Math.min(100, Math.round((Math.abs(row!.ce_bar_doi) / maxAbs) * 100))
                    const sig =
                      Math.abs(row!.pe_bar_doi) < 500 && Math.abs(row!.ce_bar_doi) < 500
                        ? 'Quiet'
                        : row!.pe_bar_doi > row!.ce_bar_doi
                          ? 'PE Lead'
                          : 'CE Lead'
                    return (
                      <button
                        key={k}
                        type="button"
                        onClick={() => inspectStrike(k)}
                        className={`w-full text-left grid grid-cols-[84px_124px_124px_76px] gap-2 items-center px-1.5 py-1 rounded cursor-pointer hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-cyan-400 ${
                          isAtm ? 'bg-cyan-500/15 font-bold text-cyan-400 border-l-2 border-cyan-400' : ''
                        }`}
                      >
                        <span>
                          {formatStrike(k)} {isAtm ? 'ATM' : k > threeAtmStrikes.atmStrike ? '+1' : '-1'}
                        </span>
                        <div className="space-y-0.5">
                          <div className={row!.pe_bar_doi < 0 ? 'text-amber-400' : 'text-emerald-500'}>
                            {row!.pe_bar_doi >= 0 ? '+' : ''}
                            {compactIndian(row!.pe_bar_doi)}
                          </div>
                          <div className="h-0.5 w-full bg-white/10 rounded overflow-hidden">
                            <div className="h-full bg-emerald-500" style={{ width: `${wPe}%` }} />
                          </div>
                        </div>
                        <div className="space-y-0.5">
                          <div className={row!.ce_bar_doi < 0 ? 'text-amber-400' : 'text-rose-500'}>
                            {row!.ce_bar_doi >= 0 ? '+' : ''}
                            {compactIndian(row!.ce_bar_doi)}
                          </div>
                          <div className="h-0.5 w-full bg-white/10 rounded overflow-hidden">
                            <div className="h-full bg-rose-500" style={{ width: `${wCe}%` }} />
                          </div>
                        </div>
                        <span className="text-[10px] font-semibold">{sig}</span>
                      </button>
                    )
                  })}
                  <div className="flex items-center justify-between gap-4 border-t pt-1 text-[10px]">
                    <span>
                      3-Strike Net: <b className="text-emerald-500">PE {netPe >= 0 ? '+' : ''}{compactIndian(netPe)}</b>{' '}
                      | <b className="text-rose-500">CE {netCe >= 0 ? '+' : ''}{compactIndian(netCe)}</b>
                    </span>
                    <span className={netPe >= netCe ? 'text-emerald-500' : 'text-rose-500'}>
                      {netPe >= netCe ? 'Bullish Flow' : 'Bearish Flow'}
                    </span>
                  </div>
                </div>
              )
            })()}
          </div>
        )}
      </div>

      {/* On-Demand Strike Details Modal (Radix Dialog for Escape/focus trap/ARIA) */}
      <Dialog
        open={selectedStrike !== null && Boolean(strikeDetails)}
        onOpenChange={(open) => {
          if (!open) setSelectedStrike(null)
        }}
      >
        <DialogContent className="sm:max-w-2xl max-h-[80vh] overflow-auto">
          <DialogHeader>
            <DialogTitle className="text-sm">
              Strike State Machine: {selectedUnderlying}{' '}
              {selectedStrike !== null ? formatStrike(selectedStrike) : ''}
              {currentExpiry ? ` • ${currentExpiry}` : ''}
            </DialogTitle>
            <DialogDescription className="text-xs">
              Past-to-current lifecycle state and OI positioning for the active expiry.
            </DialogDescription>
          </DialogHeader>
          <table className="w-full text-xs">
            <thead>
              <tr className="border-b text-muted-foreground text-left">
                <th className="py-1.5 pr-2">Expiry</th>
                <th className="py-1.5 pr-2">Side</th>
                <th className="py-1.5 pr-2">State</th>
                <th className="py-1.5 pr-2">OI</th>
                <th className="py-1.5">Reason</th>
              </tr>
            </thead>
            <tbody>
              {(strikeDetails?.states || []).map((st) => (
                <tr key={`${st.expiry}-${st.option_type}`} className="border-b border-border/50">
                  <td className="py-1.5 pr-2">{st.expiry}</td>
                  <td className="py-1.5 pr-2">{st.option_type}</td>
                  <td className="py-1.5 pr-2">{st.state}</td>
                  <td className="py-1.5 pr-2">{compactIndian(st.oi)}</td>
                  <td className="py-1.5 text-muted-foreground">{st.state_reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </DialogContent>
      </Dialog>
    </div>
  )
}
