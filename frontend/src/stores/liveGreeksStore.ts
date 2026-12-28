import { create } from 'zustand'
import type {
  LiveGreekExpiryInfo,
  LiveGreekRow,
  LiveGreekSeriesData,
  LiveGreekSnapshotData,
  LiveGreeksStatusData,
  LiveGreekTarget,
} from '@/api/live-greeks'

const DEFAULT_TARGETS: LiveGreekTarget[] = [
  { underlying: 'NIFTY', exchange: 'NFO' },
  { underlying: 'SENSEX', exchange: 'BFO' },
]

/** Pick the strike whose CE delta sits closest to +0.50 (fallback: median strike). */
export function pickDefaultAtmStrike(rows: LiveGreekRow[]): number | null {
  if (rows.length === 0) return null
  let bestStrike: number | null = null
  let bestDist = Number.POSITIVE_INFINITY
  for (const row of rows) {
    if (row.option_type === 'CE' && row.delta !== null) {
      const dist = Math.abs(row.delta - 0.5)
      if (dist < bestDist) {
        bestDist = dist
        bestStrike = row.strike
      }
    }
  }
  if (bestStrike !== null) return bestStrike
  const unique = Array.from(new Set(rows.map((r) => r.strike))).sort((a, b) => a - b)
  return unique.length > 0 ? unique[Math.floor(unique.length / 2)] : null
}

interface LiveGreeksState {
  targets: LiveGreekTarget[]
  selectedUnderlying: string
  selectedExchange: string
  expiries: LiveGreekExpiryInfo[]
  selectedExpiry: string
  selectedStrike: number | null
  selectedDays: number
  status: LiveGreeksStatusData | null
  snapshot: LiveGreekSnapshotData | null
  series: LiveGreekSeriesData | null
  error: string | null
  isLoading: boolean
  statusSeq: number
  expiriesSeq: number
  snapshotSeq: number
  seriesSeq: number

  nextStatusSeq: () => number
  nextExpiriesSeq: () => number
  nextSnapshotSeq: () => number
  nextSeriesSeq: () => number

  setTarget: (underlying: string, exchange: string) => void
  setExpiry: (expiry: string) => void
  setStrike: (strike: number | null) => void
  setDays: (days: number) => void
  setLoading: (loading: boolean) => void
  setError: (error: string | null) => void
  applyStatus: (seq: number, data: LiveGreeksStatusData) => void
  applyExpiries: (seq: number, underlying: string, exchange: string, list: LiveGreekExpiryInfo[]) => void
  applySnapshot: (seq: number, underlying: string, exchange: string, expiry: string, data: LiveGreekSnapshotData) => void
  applySeries: (seq: number, underlying: string, exchange: string, expiry: string, strike: number, data: LiveGreekSeriesData) => void
  reset: () => void
}

export const useLiveGreeksStore = create<LiveGreeksState>((set, get) => ({
  targets: DEFAULT_TARGETS,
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

  nextStatusSeq: () => {
    const next = get().statusSeq + 1
    set({ statusSeq: next })
    return next
  },
  nextExpiriesSeq: () => {
    const next = get().expiriesSeq + 1
    set({ expiriesSeq: next })
    return next
  },
  nextSnapshotSeq: () => {
    const next = get().snapshotSeq + 1
    set({ snapshotSeq: next })
    return next
  },
  nextSeriesSeq: () => {
    const next = get().seriesSeq + 1
    set({ seriesSeq: next })
    return next
  },

  setTarget: (underlying, exchange) =>
    set((state) => ({
      selectedUnderlying: underlying.toUpperCase(),
      selectedExchange: exchange.toUpperCase(),
      expiries: [],
      selectedExpiry: '',
      selectedStrike: null,
      snapshot: null,
      series: null,
      error: null,
      expiriesSeq: state.expiriesSeq + 1,
      snapshotSeq: state.snapshotSeq + 1,
      seriesSeq: state.seriesSeq + 1,
    })),

  setExpiry: (expiry) =>
    set((state) => ({
      selectedExpiry: expiry.toUpperCase(),
      selectedStrike: null,
      snapshot: null,
      series: null,
      error: null,
      snapshotSeq: state.snapshotSeq + 1,
      seriesSeq: state.seriesSeq + 1,
    })),

  setStrike: (strike) =>
    set((state) => ({
      selectedStrike: strike,
      series: null,
      seriesSeq: state.seriesSeq + 1,
    })),

  setDays: (days) =>
    set((state) => ({
      selectedDays: days,
      seriesSeq: state.seriesSeq + 1,
    })),

  setLoading: (isLoading) => set({ isLoading }),
  setError: (error) => set({ error }),

  applyStatus: (seq, data) => {
    if (seq !== get().statusSeq) return
    set({
      status: data,
      targets: data.targets.length > 0 ? data.targets : DEFAULT_TARGETS,
    })
  },

  applyExpiries: (seq, underlying, exchange, list) => {
    const st = get()
    if (
      seq !== st.expiriesSeq ||
      st.selectedUnderlying !== underlying.toUpperCase() ||
      st.selectedExchange !== exchange.toUpperCase()
    ) {
      return
    }
    const stillValid = list.some((e) => e.expiry === st.selectedExpiry)
    const nextExpiry = stillValid ? st.selectedExpiry : list[0]?.expiry || ''
    set({ expiries: list, selectedExpiry: nextExpiry })
  },

  applySnapshot: (seq, underlying, exchange, expiry, data) => {
    const st = get()
    if (
      seq !== st.snapshotSeq ||
      st.selectedUnderlying !== underlying.toUpperCase() ||
      st.selectedExchange !== exchange.toUpperCase() ||
      st.selectedExpiry !== expiry.toUpperCase()
    ) {
      return
    }
    const availableStrikes = new Set(data.rows.map((r) => r.strike))
    const keepStrike =
      st.selectedStrike !== null && availableStrikes.has(st.selectedStrike)
        ? st.selectedStrike
        : pickDefaultAtmStrike(data.rows)
    set({ snapshot: data, selectedStrike: keepStrike, error: null })
  },

  applySeries: (seq, underlying, exchange, expiry, strike, data) => {
    const st = get()
    if (
      seq !== st.seriesSeq ||
      st.selectedUnderlying !== underlying.toUpperCase() ||
      st.selectedExchange !== exchange.toUpperCase() ||
      st.selectedExpiry !== expiry.toUpperCase() ||
      st.selectedStrike === null ||
      Math.abs(st.selectedStrike - strike) >= 1e-6
    ) {
      return
    }
    set({ series: data, error: null })
  },

  reset: () =>
    set({
      expiries: [],
      selectedExpiry: '',
      selectedStrike: null,
      snapshot: null,
      series: null,
      error: null,
      isLoading: false,
      statusSeq: 0,
      expiriesSeq: 0,
      snapshotSeq: 0,
      seriesSeq: 0,
    }),
}))
