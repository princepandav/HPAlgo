# -*- coding: utf-8 -*-
"""
Thread-Safe In-Memory Rolling Cache Store for OI Time Machine.

Replaces heavy DuckDB disk persistence for on-demand interactive sessions:
  - Shares Spot OHLC candles across expiries per `(underlying, interval)`
  - Caches Option OI timelines per `(underlying, expiry, interval)` with bounded LRU eviction
  - Tracks `[covered_from_ts .. covered_to_ts]` watermarks so returning to the UI or
    scrolling left only fetches missing delta bars from Angel One / OpenAlgo.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")

INTERVAL_SECONDS: Dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "10m": 600,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
}


def _to_epoch_sec(ts: datetime) -> int:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=IST)
    return int(ts.timestamp())


def _from_epoch_sec(sec: int) -> datetime:
    return datetime.fromtimestamp(int(sec), tz=IST)


def _seller_adjusted(
    oi_val: int, vol_val: int, churn_neutral_ratio: float, churn_penalty_slope: float
) -> float:
    if oi_val <= 0:
        return 0.0
    churn = float(vol_val) / max(float(oi_val), 1.0)
    excess = max(0.0, churn - churn_neutral_ratio)
    ret = 1.0 / (1.0 + churn_penalty_slope * excess)
    return round(oi_val * max(0.15, ret), 1)


@dataclass
class _ExpiryMemorySeries:
    underlying: str
    expiry: str
    interval: str
    step_sec: int
    oi_points: Dict[int, Dict[float, Dict[str, Any]]] = field(default_factory=dict)
    covered_from_ts: Optional[int] = None
    covered_to_ts: Optional[int] = None
    exhausted_left: bool = False
    history_bootstrapped: bool = False
    db_hydrated: bool = False
    cached_days: set[str] = field(default_factory=set)
    complete_days: set[str] = field(default_factory=set)
    db_oi_bars: int = 0
    last_source: str = "RAM"
    last_accessed: float = field(default_factory=time.monotonic)


class InMemoryTimeMachineStore:
    """Bounded LRU in-memory time-series store for Spot candles + Expiry Option OI."""

    def __init__(self, max_series: int = 16) -> None:
        self._max_series = max(4, int(max_series))
        self._lock = threading.RLock()
        self._spot_series: Dict[Tuple[str, str], Dict[int, Dict[str, Any]]] = {}
        self._spot_bounds: Dict[Tuple[str, str], Tuple[int, int]] = {}
        self._oi_series: OrderedDict[Tuple[str, str, str], _ExpiryMemorySeries] = OrderedDict()
        self._snapshots: Dict[str, OrderedDict[int, Dict[str, Any]]] = {}

    def _get_or_create_series(self, underlying: str, expiry: str, interval: str) -> _ExpiryMemorySeries:
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        step_sec = INTERVAL_SECONDS.get(ivl, 180)
        key = (u, exp, ivl)
        ser = self._oi_series.get(key)
        if ser is None:
            ser = _ExpiryMemorySeries(
                underlying=u,
                expiry=exp,
                interval=ivl,
                step_sec=INTERVAL_SECONDS.get(ivl, 180),
            )
            self._oi_series[key] = ser
            while len(self._oi_series) > self._max_series:
                self._oi_series.popitem(last=False)
        else:
            self._oi_series.move_to_end(key)
        ser.last_accessed = time.monotonic()
        return ser

    def clear(self, underlying: Optional[str] = None) -> None:
        with self._lock:
            if underlying is None:
                self._spot_series.clear()
                self._spot_bounds.clear()
                self._oi_series.clear()
                return
            u = underlying.strip().upper()
            for k in [k for k in self._spot_series if k[0] == u]:
                self._spot_series.pop(k, None)
                self._spot_bounds.pop(k, None)
            for k in [k for k in self._oi_series if k[0] == u]:
                self._oi_series.pop(k, None)

    def get_spot_bounds(self, underlying: str, interval: str) -> Optional[Tuple[int, int]]:
        with self._lock:
            return self._spot_bounds.get((underlying.strip().upper(), str(interval or "3m").strip()))

    def get_oi_coverage(self, underlying: str, expiry: str, interval: str) -> Dict[str, Any]:
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        step_sec = INTERVAL_SECONDS.get(ivl, 180)
        with self._lock:
            spot_map = self._spot_series.get((u, ivl), {})
            ser = self._oi_series.get((u, exp, ivl))
            oi_keys = sorted(ser.oi_points.keys()) if ser else []
            spot_keys = sorted(spot_map.keys()) if spot_map else []
            earliest_ts = oi_keys[0] if oi_keys else (spot_keys[0] if spot_keys else None)
            latest_ts = oi_keys[-1] if oi_keys else (spot_keys[-1] if spot_keys else None)
            return {
                "has_data": bool(oi_keys),
                "has_spot": bool(spot_keys),
                "covered_from_ts": ser.covered_from_ts if ser else None,
                "covered_to_ts": ser.covered_to_ts if ser else None,
                "earliest_ts": earliest_ts,
                "latest_ts": latest_ts,
                "earliest_label": _from_epoch_sec(earliest_ts).strftime("%d-%b %H:%M") if earliest_ts else "",
                "latest_label": _from_epoch_sec(latest_ts).strftime("%d-%b %H:%M") if latest_ts else "",
                "candle_count": len(spot_keys),
                "oi_bar_count": len(oi_keys),
                "exhausted_left": ser.exhausted_left if ser else False,
                "history_bootstrapped": ser.history_bootstrapped if ser else False,
                "db_hydrated": ser.db_hydrated if ser else False,
                "cached_days": sorted(ser.cached_days) if ser else [],
                "complete_days": sorted(ser.complete_days) if ser else [],
                "db_oi_bars": ser.db_oi_bars if ser else 0,
                "last_source": ser.last_source if ser else "INIT",
            }

    def mark_history_bootstrapped(self, underlying: str, expiry: str, interval: str, flag: bool = True) -> None:
        with self._lock:
            ser = self._get_or_create_series(underlying, expiry, interval)
            ser.history_bootstrapped = bool(flag)

    def mark_db_hydrated(
        self,
        underlying: str,
        expiry: str,
        interval: str,
        flag: bool = True,
        *,
        cached_days: Optional[Iterable[str]] = None,
        complete_days: Optional[Iterable[str]] = None,
        db_oi_bars: Optional[int] = None,
        exhausted_left: Optional[bool] = None,
    ) -> None:
        with self._lock:
            ser = self._get_or_create_series(underlying, expiry, interval)
            ser.db_hydrated = bool(flag)
            if cached_days is not None:
                ser.cached_days.update(str(d) for d in cached_days if d)
            if complete_days is not None:
                ser.complete_days.update(str(d) for d in complete_days if d)
            if db_oi_bars is not None:
                ser.db_oi_bars = max(int(ser.db_oi_bars), int(db_oi_bars))
            if exhausted_left is not None and exhausted_left:
                ser.exhausted_left = True

    def record_day_state(
        self,
        underlying: str,
        expiry: str,
        interval: str,
        trading_date: str,
        *,
        is_complete: bool = False,
    ) -> None:
        if not trading_date:
            return
        with self._lock:
            ser = self._get_or_create_series(underlying, expiry, interval)
            ser.cached_days.add(str(trading_date))
            if is_complete:
                ser.complete_days.add(str(trading_date))

    def set_last_source(self, underlying: str, expiry: str, interval: str, source: str) -> None:
        with self._lock:
            ser = self._get_or_create_series(underlying, expiry, interval)
            ser.last_source = str(source)

    def upsert_spot_rows(
        self, underlying: str, interval: str, rows: List[Dict[str, Any]]
    ) -> int:
        """Hydrate Spot OHLC rows directly from L2 DuckDB into L1 RAM without DataFrame overhead."""
        if not rows:
            return 0
        u = underlying.strip().upper()
        ivl = str(interval or "3m").strip()
        step = INTERVAL_SECONDS.get(ivl, 180)
        with self._lock:
            smap = self._spot_series.setdefault((u, ivl), {})
            added = 0
            for r in rows:
                b_ts = (int(r["ts"]) // step) * step
                o = float(r.get("open") or 0.0)
                h = float(r.get("high") or o)
                lo = float(r.get("low") or o)
                c = float(r.get("close") or o)
                v = int(r.get("volume") or 0)
                if c <= 0:
                    continue
                cur = smap.get(b_ts)
                if cur is None:
                    b_dt = _from_epoch_sec(b_ts)
                    smap[b_ts] = {
                        "ts": b_ts,
                        "trading_date": str(r.get("trading_date") or b_dt.strftime("%Y-%m-%d")),
                        "iso": b_dt.isoformat(),
                        "label": b_dt.strftime("%d-%b %H:%M"),
                        "time_only": b_dt.strftime("%H:%M"),
                        "open": o if o > 0 else c,
                        "high": max(h, o, c),
                        "low": min(x for x in (lo, o, c) if x > 0),
                        "close": c,
                        "volume": v,
                    }
                    added += 1
                else:
                    cur["high"] = max(cur["high"], h, c)
                    pos_lows = [x for x in (cur["low"], lo, c) if x > 0]
                    cur["low"] = min(pos_lows) if pos_lows else c
                    cur["close"] = c
                    cur["volume"] = max(cur["volume"], v)
            if smap:
                self._spot_bounds[(u, ivl)] = (min(smap.keys()), max(smap.keys()))
            return added

    def get_spot_close_map(self, underlying: str, interval: str) -> Dict[int, float]:
        u = underlying.strip().upper()
        ivl = str(interval or "3m").strip()
        with self._lock:
            smap = self._spot_series.get((u, ivl), {})
            return {ts: float(bar["close"]) for ts, bar in smap.items() if float(bar.get("close") or 0.0) > 0}

    def mark_exhausted_left(self, underlying: str, expiry: str, interval: str, flag: bool = True) -> None:
        with self._lock:
            ser = self._get_or_create_series(underlying, expiry, interval)
            ser.exhausted_left = bool(flag)

    def upsert_spot_df(self, underlying: str, interval: str, spot_df: pd.DataFrame) -> int:
        if spot_df is None or spot_df.empty:
            return 0
        u = underlying.strip().upper()
        ivl = str(interval or "3m").strip()
        step = INTERVAL_SECONDS.get(ivl, 180)

        with self._lock:
            smap = self._spot_series.setdefault((u, ivl), {})
            added = 0
            for row in spot_df.itertuples(index=False):
                dt = pd.Timestamp(row.timestamp).to_pydatetime()
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=IST)
                else:
                    dt = dt.astimezone(IST)
                b_ts = (_to_epoch_sec(dt) // step) * step
                o, h, l, c = float(row.open), float(row.high), float(row.low), float(row.close)
                v = int(float(getattr(row, "volume", 0) or 0))
                if c <= 0:
                    continue
                cur = smap.get(b_ts)
                if cur is None:
                    b_dt = _from_epoch_sec(b_ts)
                    smap[b_ts] = {
                        "ts": b_ts,
                        "trading_date": b_dt.strftime("%Y-%m-%d"),
                        "iso": b_dt.isoformat(),
                        "label": b_dt.strftime("%d-%b %H:%M"),
                        "time_only": b_dt.strftime("%H:%M"),
                        "open": o if o > 0 else c,
                        "high": max(h, o, c),
                        "low": min(x for x in (l, o, c) if x > 0),
                        "close": c,
                        "volume": v,
                    }
                    added += 1
                else:
                    cur["high"] = max(cur["high"], h, c)
                    pos_lows = [x for x in (cur["low"], l, c) if x > 0]
                    cur["low"] = min(pos_lows) if pos_lows else c
                    cur["close"] = c
                    cur["volume"] = max(cur["volume"], v)

            if smap:
                self._spot_bounds[(u, ivl)] = (min(smap.keys()), max(smap.keys()))
            return added

    def upsert_live_spot_tick(
        self,
        underlying: str,
        spot_price: float,
        timestamp: datetime,
        intervals: Iterable[str] = ("1m", "3m"),
    ) -> None:
        if spot_price <= 0:
            return
        u = underlying.strip().upper()
        ts_sec = _to_epoch_sec(timestamp)
        with self._lock:
            for ivl in intervals:
                step = INTERVAL_SECONDS.get(ivl, 180)
                b_ts = (ts_sec // step) * step
                smap = self._spot_series.setdefault((u, ivl), {})
                cur = smap.get(b_ts)
                if cur is None:
                    b_dt = _from_epoch_sec(b_ts)
                    smap[b_ts] = {
                        "ts": b_ts,
                        "trading_date": b_dt.strftime("%Y-%m-%d"),
                        "iso": b_dt.isoformat(),
                        "label": b_dt.strftime("%d-%b %H:%M"),
                        "time_only": b_dt.strftime("%H:%M"),
                        "open": float(spot_price),
                        "high": float(spot_price),
                        "low": float(spot_price),
                        "close": float(spot_price),
                        "volume": 0,
                    }
                else:
                    cur["high"] = max(cur["high"], float(spot_price))
                    cur["low"] = min(cur["low"], float(spot_price))
                    cur["close"] = float(spot_price)
                self._spot_bounds[(u, ivl)] = (min(smap.keys()), max(smap.keys()))

    def upsert_oi_timeline(
        self,
        underlying: str,
        expiry: str,
        interval: str,
        timeline: Dict[int, Dict[float, Dict[str, Any]]],
        *,
        covered_from_ts: Optional[int] = None,
        covered_to_ts: Optional[int] = None,
    ) -> int:
        with self._lock:
            ser = self._get_or_create_series(underlying, expiry, interval)
            rows_merged = 0
            for b_ts, strikes_dict in timeline.items():
                target_bkt = ser.oi_points.setdefault(int(b_ts), {})
                for k, vals in strikes_dict.items():
                    kf = float(k)
                    existing = target_bkt.get(kf)
                    if existing is None:
                        target_bkt[kf] = {
                            "ce_oi": int(vals.get("ce_oi") or 0),
                            "pe_oi": int(vals.get("pe_oi") or 0),
                            "ce_ltp": float(vals.get("ce_ltp") or 0.0),
                            "pe_ltp": float(vals.get("pe_ltp") or 0.0),
                            "ce_vol": int(vals.get("ce_vol") or 0),
                            "pe_vol": int(vals.get("pe_vol") or 0),
                        }
                    else:
                        # Update without clobbering existing non-zero OI with 0 from a sparse patch
                        if int(vals.get("ce_oi") or 0) > 0 or existing["ce_oi"] == 0:
                            existing["ce_oi"] = int(vals.get("ce_oi") or 0)
                        if int(vals.get("pe_oi") or 0) > 0 or existing["pe_oi"] == 0:
                            existing["pe_oi"] = int(vals.get("pe_oi") or 0)
                        if float(vals.get("ce_ltp") or 0.0) > 0:
                            existing["ce_ltp"] = float(vals.get("ce_ltp") or 0.0)
                        if float(vals.get("pe_ltp") or 0.0) > 0:
                            existing["pe_ltp"] = float(vals.get("pe_ltp") or 0.0)
                        if int(vals.get("ce_vol") or 0) > 0:
                            existing["ce_vol"] = int(vals.get("ce_vol") or 0)
                        if int(vals.get("pe_vol") or 0) > 0:
                            existing["pe_vol"] = int(vals.get("pe_vol") or 0)
                    rows_merged += 1

            if covered_from_ts is not None:
                ser.covered_from_ts = (
                    covered_from_ts if ser.covered_from_ts is None else min(ser.covered_from_ts, covered_from_ts)
                )
            elif ser.oi_points:
                min_k = min(ser.oi_points.keys())
                ser.covered_from_ts = min_k if ser.covered_from_ts is None else min(ser.covered_from_ts, min_k)

            if covered_to_ts is not None:
                ser.covered_to_ts = (
                    covered_to_ts if ser.covered_to_ts is None else max(ser.covered_to_ts, covered_to_ts)
                )
            elif ser.oi_points:
                max_k = max(ser.oi_points.keys())
                ser.covered_to_ts = max_k if ser.covered_to_ts is None else max(ser.covered_to_ts, max_k)
            return rows_merged

    def upsert_live_chain_frame(
        self,
        underlying: str,
        expiry: str,
        timestamp: datetime,
        spot_price: float,
        rows: List[Dict[str, Any]],
        intervals: Iterable[str] = ("1m", "3m"),
    ) -> None:
        self.upsert_live_spot_tick(underlying, spot_price, timestamp, intervals=intervals)
        ts_sec = _to_epoch_sec(timestamp)
        strike_payload: Dict[float, Dict[str, Any]] = {}
        for r in rows:
            k = float(r.get("strike") or 0.0)
            ce = r.get("ce") or {}
            pe = r.get("pe") or {}
            strike_payload[k] = {
                "ce_oi": int(ce.get("oi") or 0),
                "pe_oi": int(pe.get("oi") or 0),
                "ce_ltp": float(ce.get("ltp") or 0.0),
                "pe_ltp": float(pe.get("ltp") or 0.0),
                "ce_vol": int(ce.get("volume") or 0),
                "pe_vol": int(pe.get("volume") or 0),
            }
        for ivl in intervals:
            step = INTERVAL_SECONDS.get(ivl, 180)
            b_ts = (ts_sec // step) * step
            self.upsert_oi_timeline(
                underlying,
                expiry,
                ivl,
                {b_ts: strike_payload},
                covered_to_ts=b_ts,
            )

    def get_chart_bundle(
        self,
        underlying: str,
        *,
        expiry: str,
        interval: str = "3m",
        bars_limit: int = 800,
        churn_neutral_ratio: float = 1.25,
        churn_penalty_slope: float = 0.45,
    ) -> Dict[str, Any]:
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        step_sec = INTERVAL_SECONDS.get(ivl, 180)

        with self._lock:
            spot_map = dict(self._spot_series.get((u, ivl), {}))
            ser = self._oi_series.get((u, exp, ivl))
            if ser is not None:
                self._oi_series.move_to_end((u, exp, ivl))
                ser.last_accessed = time.monotonic()
            oi_points = {b_ts: {k: dict(v) for k, v in sdict.items()} for b_ts, sdict in (ser.oi_points.items() if ser else [])}
            exhausted_left = ser.exhausted_left if ser else False
            cov_from = ser.covered_from_ts if ser else None
            cov_to = ser.covered_to_ts if ser else None

        all_ts = sorted(set(spot_map.keys()) | set(oi_points.keys()))
        if not all_ts:
            return {
                "interval": ivl,
                "expiry_tier": "SELECTED",
                "current_expiry": exp,
                "candles": [],
                "strikes": [],
                "ladder_by_ts": {},
                "coverage": {
                    "has_data": False,
                    "has_spot": False,
                    "covered_from_ts": cov_from,
                    "covered_to_ts": cov_to,
                    "earliest_ts": None,
                    "latest_ts": None,
                    "earliest_label": "",
                    "latest_label": "",
                    "candle_count": 0,
                    "oi_bar_count": 0,
                    "exhausted_left": exhausted_left,
                },
            }

        ordered_candles: List[Dict[str, Any]] = []
        active_legs: Dict[float, Dict[str, Any]] = {}
        day_base: Dict[float, Tuple[int, int]] = {}
        prev_strike_oi: Dict[float, Tuple[int, int]] = {}
        prev_oi_ts: Optional[int] = None
        all_strikes: set[float] = set()
        ladder_by_ts: Dict[str, Dict[str, Any]] = {}
        current_day: Optional[str] = None
        last_known_spot = 0.0

        for b_ts in all_ts:
            b_dt = _from_epoch_sec(b_ts)
            t_day = b_dt.strftime("%Y-%m-%d")
            c_raw = spot_map.get(b_ts)
            if c_raw is not None:
                c = dict(c_raw)
                last_known_spot = float(c["close"])
            else:
                if last_known_spot <= 0:
                    continue
                c = {
                    "ts": b_ts,
                    "trading_date": t_day,
                    "iso": b_dt.isoformat(),
                    "label": b_dt.strftime("%d-%b %H:%M"),
                    "time_only": b_dt.strftime("%H:%M"),
                    "open": last_known_spot,
                    "high": last_known_spot,
                    "low": last_known_spot,
                    "close": last_known_spot,
                    "volume": 0,
                }

            if current_day != t_day:
                day_base = {k: (v["ce_oi"], v["pe_oi"]) for k, v in active_legs.items()}
                prev_strike_oi.clear()
                prev_oi_ts = None
                current_day = t_day

            b_oi = oi_points.get(b_ts)
            if b_oi:
                for k, vals in b_oi.items():
                    all_strikes.add(k)
                    if k not in day_base:
                        day_base[k] = (vals["ce_oi"], vals["pe_oi"])
                    active_legs[k] = dict(vals)

            if active_legs and b_oi is not None:
                formatted_strikes: Dict[str, Dict[str, Any]] = {}
                tot_ce = tot_pe = tot_ce_chg = tot_pe_chg = tot_bar_ce = tot_bar_pe = 0
                is_contiguous = (
                    bool(prev_strike_oi)
                    and prev_oi_ts is not None
                    and (b_ts - prev_oi_ts) == step_sec
                )
                bar_doi_gap = prev_oi_ts is not None and (b_ts - prev_oi_ts) != step_sec
                for k, info in active_legs.items():
                    ce_oi = int(info["ce_oi"])
                    pe_oi = int(info["pe_oi"])
                    base_ce, base_pe = day_base.get(k, (ce_oi, pe_oi))
                    ce_chg = ce_oi - base_ce
                    pe_chg = pe_oi - base_pe
                    if is_contiguous and k in prev_strike_oi:
                        ce_bar_doi = ce_oi - prev_strike_oi[k][0]
                        pe_bar_doi = pe_oi - prev_strike_oi[k][1]
                    else:
                        ce_bar_doi = 0
                        pe_bar_doi = 0
                    prev_strike_oi[k] = (ce_oi, pe_oi)

                    tot_ce += ce_oi
                    tot_pe += pe_oi
                    tot_ce_chg += ce_chg
                    tot_pe_chg += pe_chg
                    tot_bar_ce += ce_bar_doi
                    tot_bar_pe += pe_bar_doi

                    k_key = str(int(k)) if float(k).is_integer() else str(k)
                    formatted_strikes[k_key] = {
                        "ce_oi": ce_oi,
                        "pe_oi": pe_oi,
                        "ce_chg": ce_chg,
                        "pe_chg": pe_chg,
                        "ce_bar_doi": ce_bar_doi,
                        "pe_bar_doi": pe_bar_doi,
                        "seller_ce_oi": _seller_adjusted(ce_oi, info["ce_vol"], churn_neutral_ratio, churn_penalty_slope),
                        "seller_pe_oi": _seller_adjusted(pe_oi, info["pe_vol"], churn_neutral_ratio, churn_penalty_slope),
                        "ce_ltp": round(float(info["ce_ltp"]), 2),
                        "pe_ltp": round(float(info["pe_ltp"]), 2),
                    }

                c.update(
                    {
                        "total_ce_oi": tot_ce,
                        "total_pe_oi": tot_pe,
                        "ce_chg_total": tot_ce_chg,
                        "pe_chg_total": tot_pe_chg,
                        "candle_ce_doi": tot_bar_ce,
                        "candle_pe_doi": tot_bar_pe,
                        "net_candle_doi": tot_bar_pe - tot_bar_ce,
                        "has_oi": True,
                        "bar_doi_gap": bar_doi_gap,
                    }
                )
                prev_oi_ts = b_ts
                use_spot = float(c["close"])
                atm_k = min(active_legs.keys(), key=lambda x: abs(x - use_spot)) if use_spot > 0 else 0.0
                ladder_by_ts[str(b_ts)] = {
                    "ts": b_ts,
                    "label": c["label"],
                    "spot_price": round(use_spot, 2),
                    "atm_strike": atm_k,
                    "total_ce_oi": tot_ce,
                    "total_pe_oi": tot_pe,
                    "ce_chg_total": tot_ce_chg,
                    "pe_chg_total": tot_pe_chg,
                    "candle_ce_doi": tot_bar_ce,
                    "candle_pe_doi": tot_bar_pe,
                    "strikes": formatted_strikes,
                }
            else:
                prev_strike_oi.clear()
                prev_oi_ts = None
                c.update(
                    {
                        "total_ce_oi": 0,
                        "total_pe_oi": 0,
                        "ce_chg_total": 0,
                        "pe_chg_total": 0,
                        "candle_ce_doi": 0,
                        "candle_pe_doi": 0,
                        "net_candle_doi": 0,
                        "has_oi": False,
                    }
                )

            ordered_candles.append(c)

        sliced = ordered_candles[-int(bars_limit) :] if bars_limit > 0 else ordered_candles
        valid_ts = {str(x["ts"]) for x in sliced}
        trimmed_ladder = {k: v for k, v in ladder_by_ts.items() if k in valid_ts}
        earliest_ts = sliced[0]["ts"] if sliced else None
        latest_ts = sliced[-1]["ts"] if sliced else None
        return {
            "interval": ivl,
            "expiry_tier": "SELECTED",
            "current_expiry": exp,
            "candles": sliced,
            "strikes": sorted(all_strikes),
            "ladder_by_ts": trimmed_ladder,
            "coverage": {
                "has_data": bool(trimmed_ladder),
                "has_spot": bool(sliced),
                "covered_from_ts": cov_from,
                "covered_to_ts": cov_to,
                "earliest_ts": earliest_ts,
                "latest_ts": latest_ts,
                "earliest_label": _from_epoch_sec(earliest_ts).strftime("%d-%b %H:%M") if earliest_ts else "",
                "latest_label": _from_epoch_sec(latest_ts).strftime("%d-%b %H:%M") if latest_ts else "",
                "candle_count": len(sliced),
                "oi_bar_count": len(trimmed_ladder),
                "exhausted_left": exhausted_left,
            },
        }

    def record_snapshot(self, underlying: str, snapshot: Any) -> None:
        """Keep a bounded rolling ring-buffer of recent live scan snapshots in RAM."""
        u = underlying.strip().upper()
        ts_sec = _to_epoch_sec(snapshot.timestamp)
        with self._lock:
            ring = self._snapshots.setdefault(u, OrderedDict())
            ring[ts_sec] = {
                "ts": ts_sec,
                "iso": snapshot.timestamp.isoformat(),
                "trading_date": snapshot.timestamp.strftime("%Y-%m-%d"),
                "label": snapshot.timestamp.strftime("%d-%b %H:%M:%S"),
                "spot_price": float(snapshot.spot_price),
                "regime": str(getattr(snapshot, "regime_verdict", "")),
                "snapshot": snapshot,
            }
            while len(ring) > 240:
                ring.popitem(last=False)

    def list_timestamps(
        self,
        underlying: str,
        *,
        trading_date: Optional[str] = None,
        limit: int = 300,
    ) -> List[Dict[str, Any]]:
        u = underlying.strip().upper()
        with self._lock:
            ring = self._snapshots.get(u, {})
            items = [
                {
                    "ts": rec["ts"],
                    "iso": rec["iso"],
                    "trading_date": rec["trading_date"],
                    "spot_price": rec["spot_price"],
                    "regime": rec["regime"],
                }
                for rec in ring.values()
                if not trading_date or rec["trading_date"] == trading_date
            ]
        items.sort(key=lambda r: r["ts"])
        return items[-int(limit) :] if limit > 0 else items

    def get_snapshot_as_of(self, underlying: str, target_ts: int) -> Optional[Any]:
        u = underlying.strip().upper()
        t = int(target_ts)
        with self._lock:
            ring = self._snapshots.get(u, {})
            if not ring:
                return None
            candidates = [ts for ts in ring.keys() if ts <= t]
            chosen = max(candidates) if candidates else min(ring.keys())
            return ring[chosen]["snapshot"]
