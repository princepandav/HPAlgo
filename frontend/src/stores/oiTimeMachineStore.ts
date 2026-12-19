import { create } from 'zustand'

const INTERVAL_SECONDS_MAP: Record<string, number> = {
  '1m': 60,
  '3m': 180,
  '5m': 300,
}

const IST_DATE_FMT = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Kolkata',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})
import type {
  BackfillStatus,
  ChartLadderBucket,
  ChartPatch,
  ChartSpotLevels,
  DataHealthReport,
  ExpiryCoverage,
  OITimeMachineChartResponse,
  OITimeMachineResponse,
  SpotCandleBar,
  StorageInfo,
  TimeMachineExpirySlot,
} from '@/api/oi-time-machine'

export interface UiAlertError {
  code: string
  title: string
  detail: string
}

export interface OITimeMachineState {
  underlying: string
  exchange: string
  underlyingExchange: string
  currentExpiry: string
  selectedExpiry: string
  availableExpiries: TimeMachineExpirySlot[]
  coverage: ExpiryCoverage | null
  chartInterval: '1m' | '3m'
  oiMetric: 'total' | 'chg'
  useSellerOI: boolean
  autoRescanSec: 60 | 15 | 0
  isLoadingOlder: boolean
  lastPrependedCount: number

  candles: SpotCandleBar[]
  candleByTs: Record<string, SpotCandleBar>
  strikes: number[]
  ladderByTs: Record<string, ChartLadderBucket>
  spotLevels: ChartSpotLevels | null
  snapshotData: OITimeMachineResponse | null
  backfillStatus: BackfillStatus | null
  storageInfo: StorageInfo | null
  dataHealth: DataHealthReport
  lastError: UiAlertError | null
  alertDismissed: boolean

  hoveredTs: number | null
  pinnedTs: number | null

  hydrateSeq: number
  patchSeq: number
  lastPatchedBar: SpotCandleBar | null
  lastPatchWasNewBar: boolean

  setContext: (underlying: string, exchange: string) => void
  setSelectedExpiry: (expiry: string) => void
  setChartInterval: (interval: '1m' | '3m') => void
  setIsLoadingOlder: (loading: boolean) => void
  setOiMetric: (metric: 'total' | 'chg') => void
  toggleSellerOI: () => void
  cycleAutoRescanSec: () => void
  setHoveredTs: (ts: number | null) => void
  togglePinnedTs: (ts: number | null) => void
  setSnapshotData: (snap: OITimeMachineResponse | null) => void
  setBackfillStatus: (status: BackfillStatus | null) => void
  setLastError: (err: UiAlertError | null) => void
  setAlertDismissed: (dismissed: boolean) => void
  hydrateChart: (res: OITimeMachineChartResponse) => void
  applyScanPatch: (patch?: ChartPatch | null, snap?: OITimeMachineResponse | null) => void
  applyLiveWsTick: (ltp: number, timestamp?: string) => SpotCandleBar | null
}

function buildCandleMap(candles: SpotCandleBar[]): Record<string, SpotCandleBar> {
  const map: Record<string, SpotCandleBar> = {}
  for (const bar of candles) {
    map[String(bar.ts)] = bar
  }
  return map
}

export const useOITimeMachineStore = create<OITimeMachineState>()((set, get) => ({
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
  autoRescanSec: 60,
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
  dataHealth: { status: 'OK', source: 'INIT', persisted: true, summary: 'Verified', issues: [] },
  lastError: null,
  alertDismissed: false,

  hoveredTs: null,
  pinnedTs: null,

  hydrateSeq: 0,
  patchSeq: 0,
  lastPatchedBar: null,
  lastPatchWasNewBar: false,

  setContext: (underlying, exchange) =>
    set((prev) =>
      prev.underlying === underlying && prev.exchange === exchange
        ? prev
        : {
            underlying,
            exchange,
            currentExpiry: '',
            selectedExpiry: '',
            availableExpiries: [],
            coverage: null,
            candles: [],
            candleByTs: {},
            strikes: [],
            ladderByTs: {},
            spotLevels: null,
            snapshotData: null,
            backfillStatus: null,
            lastPrependedCount: 0,
            hoveredTs: null,
            pinnedTs: null,
            hydrateSeq: prev.hydrateSeq + 1,
          }
    ),

  setSelectedExpiry: (selectedExpiry) =>
    set((prev) =>
      prev.selectedExpiry === selectedExpiry
        ? prev
        : {
            selectedExpiry,
            currentExpiry: selectedExpiry || prev.currentExpiry,
            ladderByTs: {},
            strikes: [],
            coverage: null,
            lastPrependedCount: 0,
            hoveredTs: null,
            pinnedTs: null,
          }
    ),

  setChartInterval: (chartInterval) =>
    set({
      chartInterval,
      lastPrependedCount: 0,
      hoveredTs: null,
      pinnedTs: null,
    }),

  setIsLoadingOlder: (isLoadingOlder) => set({ isLoadingOlder }),

  setOiMetric: (oiMetric) => set({ oiMetric }),
  toggleSellerOI: () => set((s) => ({ useSellerOI: !s.useSellerOI })),
  cycleAutoRescanSec: () =>
    set((s) => ({
      autoRescanSec: s.autoRescanSec === 60 ? 15 : s.autoRescanSec === 15 ? 0 : 60,
    })),
  setHoveredTs: (hoveredTs) => set((s) => (s.hoveredTs === hoveredTs ? s : { hoveredTs })),
  togglePinnedTs: (ts) =>
    set((s) => ({
      pinnedTs: ts === null ? null : s.pinnedTs === ts ? null : ts,
    })),
  setSnapshotData: (snapshotData) => set({ snapshotData }),
  setBackfillStatus: (backfillStatus) => set({ backfillStatus }),
  setLastError: (lastError) =>
    set((s) => ({ lastError, alertDismissed: lastError ? false : s.alertDismissed })),
  setAlertDismissed: (alertDismissed) => set({ alertDismissed }),

  hydrateChart: (res) =>
    set((prev) => {
      if (res.status !== 'success') return prev
      if (res.underlying && res.underlying !== prev.underlying) return prev
      if (res.exchange && res.exchange !== prev.exchange) return prev
      if (res.interval && res.interval !== prev.chartInterval) return prev
      if (
        prev.selectedExpiry &&
        res.current_expiry &&
        res.current_expiry.toUpperCase() !== prev.selectedExpiry.toUpperCase()
      ) {
        return prev
      }
      const nextExpiry = res.current_expiry || prev.currentExpiry
      const sameContext =
        prev.underlying === (res.underlying || prev.underlying) &&
        prev.chartInterval === (res.interval || prev.chartInterval) &&
        (!prev.currentExpiry || !nextExpiry || prev.currentExpiry === nextExpiry)

      const nextCandles = [...(res.candles || [])]
      const nextByTs = buildCandleMap(nextCandles)
      const nextLadder: Record<string, ChartLadderBucket> = { ...(res.ladder_by_ts || {}) }

      // Keep any fresher live-scanned bars stored in RAM that delta response may not contain yet
      if (sameContext) {
        for (const [tsKey, bkt] of Object.entries(prev.ladderByTs)) {
          if (!nextLadder[tsKey]) nextLadder[tsKey] = bkt
        }
        for (const [tsKey, bar] of Object.entries(prev.candleByTs)) {
          if (!nextByTs[tsKey] && nextLadder[tsKey]) {
            nextByTs[tsKey] = bar
            nextCandles.push(bar)
          }
        }
        nextCandles.sort((a, b) => a.ts - b.ts)
      }

      const strikeSet = new Set<number>(res.strikes || [])
      if (sameContext) {
        prev.strikes.forEach((k) => strikeSet.add(k))
      }

      return {
        underlying: res.underlying || prev.underlying,
        exchange: res.exchange || prev.exchange,
        underlyingExchange: res.underlying_exchange || prev.underlyingExchange,
        currentExpiry: nextExpiry,
        availableExpiries: res.available_expiries?.length
          ? res.available_expiries
          : prev.availableExpiries,
        coverage: res.coverage ?? prev.coverage,
        lastPrependedCount: res.prepended_count ?? 0,
        candles: nextCandles,
        candleByTs: nextByTs,
        strikes: Array.from(strikeSet).sort((a, b) => a - b),
        ladderByTs: nextLadder,
        spotLevels: res.spot_levels || prev.spotLevels,
        backfillStatus: res.backfill_status || prev.backfillStatus,
        storageInfo: res.storage || prev.storageInfo,
        ...(res.data_health
          ? {
              dataHealth: res.data_health,
              alertDismissed: res.data_health.status !== 'OK' ? false : prev.alertDismissed,
            }
          : {}),
        lastError: null,
        hydrateSeq: prev.hydrateSeq + 1,
      }
    }),

  applyScanPatch: (patch, snap) =>
    set((prev) => {
      if (snap?.underlying && snap.underlying !== prev.underlying) return prev
      if (snap?.exchange && snap.exchange !== prev.exchange) return prev
      if (patch?.interval && patch.interval !== prev.chartInterval) return prev
      const patchExpiry = patch?.current_expiry || snap?.chart_patch?.current_expiry || ''
      if (
        prev.selectedExpiry &&
        patchExpiry &&
        patchExpiry.toUpperCase() !== prev.selectedExpiry.toUpperCase()
      ) {
        return prev
      }
      const next: Partial<OITimeMachineState> = {}
      const incomingHealth = patch?.data_health || snap?.data_health
      if (incomingHealth) {
        next.dataHealth = incomingHealth
        if (incomingHealth.status !== 'OK') next.alertDismissed = false
      }
      if (snap?.status === 'success') {
        next.snapshotData = snap
        if (snap.backfill_status) next.backfillStatus = snap.backfill_status
        if (snap.storage) next.storageInfo = snap.storage
        next.lastError = null
      }
      if (!patch || patch.rejected) return next

      const strikeSet = new Set<number>([...prev.strikes, ...(patch.strikes || [])])
      next.currentExpiry = patch.current_expiry || prev.currentExpiry
      next.spotLevels = patch.spot_levels || prev.spotLevels
      next.strikes = Array.from(strikeSet).sort((a, b) => a - b)

      if (patch.interval === prev.chartInterval && patch.candle && Number.isFinite(patch.bucket_ts)) {
        const key = String(patch.bucket_ts)
        const prevBar = prev.candleByTs[key]
        const spotClose = Number(patch.spot_levels?.spot_price || patch.candle.close || 0)

        const mergedBar: SpotCandleBar = prevBar
          ? {
              ...prevBar,
              ...patch.candle,
              open: prevBar.open,
              high: Math.max(prevBar.high, patch.candle.high || spotClose, spotClose || prevBar.high),
              low: Math.min(prevBar.low, patch.candle.low || spotClose, spotClose || prevBar.low),
              close: spotClose || patch.candle.close || prevBar.close,
              has_oi: true,
            }
          : { ...patch.candle, has_oi: true }

        const nextByTs = { ...prev.candleByTs, [key]: mergedBar }
        const nextCandles = [...prev.candles]
        const existingIdx = nextCandles.findIndex((c) => c.ts === mergedBar.ts)
        const isNewBar = existingIdx < 0
        if (existingIdx >= 0) {
          nextCandles[existingIdx] = mergedBar
        } else {
          nextCandles.push(mergedBar)
          nextCandles.sort((a, b) => a.ts - b.ts)
        }

        next.candles = nextCandles
        next.candleByTs = nextByTs
        if (patch.ladder_bucket) {
          next.ladderByTs = { ...prev.ladderByTs, [key]: patch.ladder_bucket }
        }
        next.lastPatchedBar = mergedBar
        next.lastPatchWasNewBar = isNewBar
        next.patchSeq = prev.patchSeq + 1
      }
      return next
    }),

  applyLiveWsTick: (ltp, timestamp) => {
    if (!Number.isFinite(ltp) || ltp <= 0) return null
    const prev = get()
    const lastCandle = prev.candles.length ? prev.candles[prev.candles.length - 1] : null
    const refClose = lastCandle ? Number(lastCandle.close || 0) : 0
    if (refClose > 0 && Math.abs(ltp - refClose) / refClose > 0.12) {
      set({
        lastError: {
          code: 'WS_TICK_ANOMALY',
          title: 'Abnormal Live Spot Tick Blocked',
          detail: `WebSocket LTP ${ltp.toFixed(2)} deviated >12% from last close ${refClose.toFixed(2)}.`,
        },
        alertDismissed: false,
      })
      return null
    }
    const parsed = timestamp ? Date.parse(timestamp) : Number.NaN
    const sec = INTERVAL_SECONDS_MAP[prev.chartInterval] ?? 180
    const epochUtc = Number.isNaN(parsed) ? Math.floor(Date.now() / 1000) : Math.floor(parsed / 1000)
    const bucket = Math.floor(epochUtc / sec) * sec
    if (lastCandle && bucket < lastCandle.ts) {
      return null
    }
    const key = String(bucket)
    const existing = prev.candleByTs[key]

    const bar: SpotCandleBar = existing
      ? {
          ...existing,
          high: Math.max(existing.high, ltp),
          low: Math.min(existing.low, ltp),
          close: ltp,
        }
      : {
          ts: bucket,
          iso: new Date(bucket * 1000).toISOString(),
          label: new Date(bucket * 1000)
            .toLocaleString('en-GB', {
              timeZone: 'Asia/Kolkata',
              day: '2-digit',
              month: 'short',
              hour: '2-digit',
              minute: '2-digit',
              hour12: false,
            })
            .replace(',', ''),
          trading_date: IST_DATE_FMT.format(new Date(bucket * 1000)),
          open: ltp,
          high: ltp,
          low: ltp,
          close: ltp,
          volume: 0,
          total_ce_oi: 0,
          total_pe_oi: 0,
          ce_chg_total: 0,
          pe_chg_total: 0,
          candle_ce_doi: 0,
          candle_pe_doi: 0,
          net_candle_doi: 0,
          has_oi: false,
        }

    const nextCandles = [...prev.candles]
    if (existing) {
      const idx = nextCandles.findIndex((c) => c.ts === bucket)
      if (idx >= 0) nextCandles[idx] = bar
    } else {
      nextCandles.push(bar)
    }

    set({
      candles: nextCandles,
      candleByTs: { ...prev.candleByTs, [key]: bar },
      spotLevels: prev.spotLevels ? { ...prev.spotLevels, spot_price: ltp } : prev.spotLevels,
    })
    return bar
  },
}))
