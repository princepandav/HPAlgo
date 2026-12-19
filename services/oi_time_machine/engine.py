# -*- coding: utf-8 -*-
"""
Unified OI Time Machine Engine.

Combines:
  1. OpenAlgoAngelAdapter (Weekly + Monthly + Quarterly discovery, entire chain multiquotes, history)
  2. OITimeMachineDB (DuckDB snapshot ledger, backfill checkpoints, time-travel queries)
  3. MultiExpiryMatrixEngine + StrikeStateMachine (past-to-current strike states + seated capital)
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import date, datetime, timedelta
import math
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from .config import OITimeMachineConfig
from .matrix_engine import MultiExpiryMatrixEngine
from .memory_store import INTERVAL_SECONDS, InMemoryTimeMachineStore, _from_epoch_sec, _to_epoch_sec
from .models import ExpirySlot, OITimeMachineSnapshot, OptionContractMeta
from .openalgo_adapter import OpenAlgoAngelAdapter
from .time_machine_db import OITimeMachineDB
from .validator import (
    _is_live_market_hours,
    get_exchange_session_bounds,
    validate_chart_bundle_data,
    validate_live_snapshot_frame,
)
from utils.logging import get_logger

logger = get_logger(__name__)
IST = ZoneInfo("Asia/Kolkata")


class OITimeMachineEngine:
    """End-to-end orchestrator for Multi-Expiry OI Time Machine & Strike State Machine."""

    def __init__(
        self,
        config: Optional[OITimeMachineConfig] = None,
        *,
        client: Any = None,
        adapter: Optional[OpenAlgoAngelAdapter] = None,
        db: Optional[OITimeMachineDB] = None,
        hydrate_from_db: bool = True,
    ) -> None:
        self.config = config or OITimeMachineConfig()
        self.adapter = adapter or OpenAlgoAngelAdapter(self.config, client=client)
        self.db = db if db is not None else (OITimeMachineDB(self.config.db_path) if self.config.enable_db else None)
        self.memory = InMemoryTimeMachineStore(max_series=self.config.max_memory_series)
        self.matrix_engine = MultiExpiryMatrixEngine(self.config)

        self.expiry_slots: List[ExpirySlot] = []
        self.universe: Dict[str, List[OptionContractMeta]] = {}
        self._full_universe: Dict[str, List[OptionContractMeta]] = {}
        self._universe_date: Optional[date] = None
        self._pruned_expiries: set[str] = set()
        self._prune_done: bool = False
        self.latest_snapshot: Optional[OITimeMachineSnapshot] = None
        self._snapshots_by_expiry: Dict[str, OITimeMachineSnapshot] = {}
        self.latest_data_health: Optional[Dict[str, Any]] = None
        self._sync_lock = threading.Lock()
        self._live_scan_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._rate_limit_until: float = 0.0
        self._empty_bootstrap_retry_at: Dict[Tuple[str, str, str], float] = {}
        self._backfill_lock = threading.Lock()
        self._backfill_thread: Optional[threading.Thread] = None
        self._active_wing_key: Optional[Tuple[str, str, str]] = None
        self._wing_stop_event: threading.Event = threading.Event()
        self._backfill_status: Dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "wings_pending": False,
            "contracts_fetched": 0,
            "total_contracts": 0,
            "rate_limited": False,
            "cooldown_seconds": 0,
        }

        if hydrate_from_db and self.db is not None:
            self.hydrate_from_history()

    # ------------------------------------------------------------------
    # Discovery & Hydration
    # ------------------------------------------------------------------

    def initialize_universe(self, spot_hint: float = 0.0, force_refresh: bool = False) -> List[ExpirySlot]:
        """Discover active expiries and traded strikes (Current Expiry or W+M+Q)."""
        today_ist = datetime.now(IST).date()
        if force_refresh:
            self.adapter.get_instruments_df(force_refresh=True)
            self._prune_done = False
            self._pruned_expiries.clear()
        self.expiry_slots = self.adapter.discover_expiries()
        full = self.adapter.build_chain_universe(self.expiry_slots, spot_hint=spot_hint)
        self._full_universe = {k: list(v) for k, v in full.items()}
        self.universe = {k: list(v) for k, v in full.items()}
        self._universe_date = today_ist
        active_exps = {s.expiry for s in self.expiry_slots}
        if active_exps:
            self._snapshots_by_expiry = {
                k: v for k, v in self._snapshots_by_expiry.items() if k in active_exps
            }
        return self.expiry_slots

    def _ensure_universe_fresh(self, *, force_refresh: bool = False) -> List[ExpirySlot]:
        """Refresh expiry_slots and universe on cold start, explicit force, or IST day rollover."""
        today_ist = datetime.now(IST).date()
        day_rolled = self._universe_date is not None and self._universe_date != today_ist
        if force_refresh or day_rolled or not self.expiry_slots or not self.universe:
            return self.initialize_universe(force_refresh=(force_refresh or day_rolled))
        return self.expiry_slots

    def _resolve_target_slot(self, target_expiry: Optional[str] = None) -> Optional[ExpirySlot]:
        if not self.expiry_slots:
            return None
        req = (target_expiry or "").strip().upper()
        if req and req not in ("CURRENT", "ALL"):
            for s in self.expiry_slots:
                if s.expiry.upper() == req or s.expiry_db.upper() == req:
                    return s
            for s in self.expiry_slots:
                if s.tier.value.upper() == req or req in [r.upper() for r in s.roles]:
                    return s
        return min(self.expiry_slots, key=lambda s: (s.dte, s.expiry_date))

    def _prune_inactive_universe(
        self, spot_price: float, chains_by_expiry: Dict[str, List[Dict[str, Any]]]
    ) -> None:
        """Keep all active strikes (oi>0 or vol>0) plus an ATM safety corridor; drop dead outer strikes."""
        if not self.config.prune_inactive_strikes or spot_price <= 0 or not self._full_universe:
            return
        corridor = max(500.0, spot_price * self.config.active_atm_corridor_pct)
        for exp, rows in chains_by_expiry.items():
            keep: set[float] = set()
            for r in rows:
                k = float(r.get("strike") or 0.0)
                ce = r.get("ce") or {}
                pe = r.get("pe") or {}
                has_activity = (
                    float(ce.get("oi") or 0) > 0
                    or float(pe.get("oi") or 0) > 0
                    or float(ce.get("volume") or 0) > 0
                    or float(pe.get("volume") or 0) > 0
                )
                if has_activity or abs(k - spot_price) <= corridor:
                    keep.add(k)
            full_list = self._full_universe.get(exp, [])
            if keep and full_list:
                self.universe[exp] = [
                    c for c in full_list if c.strike in keep or abs(c.strike - spot_price) <= corridor
                ]
            self._pruned_expiries.add(exp)
        self._prune_done = True

    def _is_hybrid_active(self) -> bool:
        return self.db is not None and bool(self.config.use_hybrid_cache)

    def hydrate_latest_snapshot_for_expiry(
        self, target_expiry: Optional[str] = None
    ) -> Optional[OITimeMachineSnapshot]:
        """Fast single-frame L2 DuckDB hydration for snapshot/strike inspection (no full replay)."""
        if self.db is None:
            return self.latest_snapshot
        slot = self._resolve_target_slot(target_expiry) if target_expiry else None
        exp = slot.expiry if slot is not None else (target_expiry.strip().upper() if target_expiry else None)
        frame = self.db.load_latest_expiry_frame(self.config.underlying, expiry=exp)
        if not frame:
            return None
        snap = self.matrix_engine.process_frame(
            timestamp=frame["timestamp"],
            spot_price=frame["spot_price"],
            fut_prices=frame["fut_prices"],
            expiry_slots=frame["expiry_slots"],
            chains_by_expiry=frame["chains_by_expiry"],
        )
        self.latest_snapshot = snap
        for s in frame["expiry_slots"]:
            self._snapshots_by_expiry[s.expiry] = snap
        self.memory.record_snapshot(self.config.underlying, snap)
        return snap

    def hydrate_from_history(self, trading_date: Optional[str] = None) -> int:
        """
        Replay persisted DuckDB frames in chronological order when `enable_db=True`.
        """
        if self.db is None:
            return 0
        frames = self.db.load_frames_in_range(
            self.config.underlying,
            trading_date=trading_date,
        )
        if not frames:
            return 0

        self.matrix_engine.reset()
        for frame in frames:
            snap = self.matrix_engine.process_frame(
                timestamp=frame["timestamp"],
                spot_price=frame["spot_price"],
                fut_prices=frame["fut_prices"],
                expiry_slots=frame["expiry_slots"],
                chains_by_expiry=frame["chains_by_expiry"],
            )
            self.latest_snapshot = snap
        return len(frames)

    # ------------------------------------------------------------------
    # Live Snapshot Capture
    # ------------------------------------------------------------------

    def capture_live_snapshot(
        self,
        persist: bool = True,
        timestamp: Optional[datetime] = None,
        target_expiry: Optional[str] = None,
    ) -> OITimeMachineSnapshot:
        """
        Fetch live Spot + Futures + option chain via OpenAlgo multiquotes,
        update Strike State Machines + In-Memory Store (and DuckDB if enabled).
        When `target_expiry` or `current_expiry_only` is active, polls ONLY that expiry.
        """
        with self._live_scan_lock:
            self._ensure_universe_fresh()

            if timestamp is not None:
                now_ist = (timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=IST)).replace(microsecond=0)
            else:
                now_ist = datetime.now(IST).replace(microsecond=0)
                if self.latest_snapshot is not None:
                    prev_ts = self.latest_snapshot.timestamp.replace(microsecond=0)
                    if int(now_ist.timestamp()) <= int(prev_ts.timestamp()):
                        now_ist = prev_ts + timedelta(seconds=1)

            single_slot: Optional[ExpirySlot] = None
            if (
                target_expiry
                or self.config.current_expiry_only
                or not self.config.enable_db
                or self.config.use_hybrid_cache
            ):
                single_slot = self._resolve_target_slot(target_expiry)
            capture_slots = [single_slot] if single_slot is not None else list(self.expiry_slots)
            capture_universe = (
                {single_slot.expiry: self.universe.get(single_slot.expiry, [])}
                if single_slot is not None
                else self.universe
            )

            spot_price, fut_prices, chains_by_expiry = self.adapter.fetch_spot_and_entire_chains(
                capture_slots, capture_universe
            )

            with self._state_lock:
                prev_ref = (
                    self._snapshots_by_expiry.get(single_slot.expiry)
                    if single_slot is not None
                    else self.latest_snapshot
                )
                # Validate live data BEFORE mutating state machine or stores
                live_health = validate_live_snapshot_frame(
                    timestamp=now_ist,
                    spot_price=spot_price,
                    expiry_slots=capture_slots,
                    chains_by_expiry=chains_by_expiry,
                    prev_snapshot=prev_ref,
                    exchange=self.config.exchange,
                )
                self.latest_data_health = live_health
                if not live_health["persisted"]:
                    logger.warning(f"Live OI scan blocked by validator: {live_health['summary']}")
                    if prev_ref is not None:
                        return replace(prev_ref, data_health=live_health)
                    # Cold-boot glitch: return ephemeral snapshot without polluting StrikeStateMachine
                    return OITimeMachineSnapshot(
                        timestamp=now_ist,
                        underlying=self.config.underlying,
                        exchange=self.config.exchange,
                        spot_price=float(spot_price) if math.isfinite(spot_price) and spot_price > 0 else 0.0,
                        fut_price=next((float(v) for v in fut_prices.values() if v > 0), 0.0),
                        atm_strike=0.0,
                        expiries=capture_slots,
                        regime_verdict="BLOCKED_INVALID_DATA",
                        data_health=live_health,
                    )

                # Prune completely inactive far-OTM strikes per expiry after Scan #1
                if self.config.prune_inactive_strikes and spot_price > 0:
                    unpruned = {exp: rows for exp, rows in chains_by_expiry.items() if exp not in self._pruned_expiries}
                    if unpruned:
                        self._prune_inactive_universe(spot_price, unpruned)
                    elif self._full_universe:
                        corridor = max(500.0, spot_price * self.config.active_atm_corridor_pct)
                        for s in capture_slots:
                            full_list = self._full_universe.get(s.expiry, [])
                            cur_strikes = {c.strike for c in self.universe.get(s.expiry, [])}
                            missing = [
                                c for c in full_list
                                if c.strike not in cur_strikes and abs(c.strike - spot_price) <= corridor
                            ]
                            if missing:
                                self.universe.setdefault(s.expiry, []).extend(missing)

                snapshot = self.matrix_engine.process_frame(
                    timestamp=now_ist,
                    spot_price=spot_price,
                    fut_prices=fut_prices,
                    expiry_slots=capture_slots,
                    chains_by_expiry=chains_by_expiry,
                )
                snapshot.data_health = live_health
                self.latest_snapshot = snapshot
                for s in capture_slots:
                    self._snapshots_by_expiry[s.expiry] = snapshot

                # Always keep InMemoryTimeMachineStore warm with latest live OI tick
                for exp, rows in chains_by_expiry.items():
                    self.memory.upsert_live_chain_frame(
                        self.config.underlying,
                        exp,
                        now_ist,
                        spot_price,
                        rows,
                        intervals=self.config.chart_intervals,
                    )
                self.memory.record_snapshot(self.config.underlying, snapshot)

                if persist and self.db is not None:
                    self.db.upsert_live_spot_tick(
                        timestamp=now_ist,
                        underlying=self.config.underlying,
                        exchange=self.config.underlying_exchange,
                        spot_price=spot_price,
                        intervals=self.config.chart_intervals,
                    )
                    self.db.save_chain_snapshot(
                        timestamp=now_ist,
                        underlying=self.config.underlying,
                        exchange=self.config.exchange,
                        spot_price=spot_price,
                        fut_prices=fut_prices,
                        expiry_slots=capture_slots,
                        chains_by_expiry=chains_by_expiry,
                    )
                    if snapshot.transitions:
                        self.db.save_transitions(snapshot.transitions)
                    t_date = (now_ist.astimezone(IST) if now_ist.tzinfo else now_ist).strftime("%Y-%m-%d")
                    ts_sec = _to_epoch_sec(now_ist)
                    for s in capture_slots:
                        strike_cnt = len(chains_by_expiry.get(s.expiry, []))
                        for ivl in self.config.chart_intervals:
                            step_s = INTERVAL_SECONDS.get(ivl, 180)
                            b_ts = (ts_sec // step_s) * step_s
                            self.db.upsert_expiry_day_cache(
                                underlying=self.config.underlying,
                                expiry=s.expiry,
                                interval=ivl,
                                trading_date=t_date,
                                bar_count=1,
                                strike_count=strike_cnt,
                                covered_from_ts=b_ts,
                                covered_to_ts=b_ts,
                                is_complete=False,
                                history_bootstrapped=False,
                            )
                            self.memory.record_day_state(
                                self.config.underlying, s.expiry, ivl, t_date, is_complete=False
                            )

                return snapshot

    # ------------------------------------------------------------------
    # Selective Angel One Historical Backfill into Time Machine
    # ------------------------------------------------------------------

    def get_backfill_status(self) -> Dict[str, Any]:
        """Return current status of progressive Phase 1/Phase 2 background backfill."""
        with self._backfill_lock:
            return dict(self._backfill_status)

    def wait_for_backfill(self, timeout: float = 15.0) -> bool:
        """Block until any active background Phase 2 wing backfill finishes (mainly for tests/CLI)."""
        th = self._backfill_thread
        if th is not None and th.is_alive():
            th.join(timeout=timeout)
        return th is None or not th.is_alive()

    def _backfill_contract_batch(
        self,
        *,
        slot_contracts: List[Tuple[ExpirySlot, List[OptionContractMeta]]],
        spot_series: Dict[pd.Timestamp, float],
        fut_bars_by_exp: Dict[str, Dict[pd.Timestamp, float]],
        ivl: str,
        start_str: str,
        end_str: str,
        req_start_sec: int,
        req_end_sec: int,
        step_sec: int,
        oi_only: bool,
        force_refresh: bool,
        background: bool,
    ) -> Tuple[int, int, int]:
        """Fetch and persist historical bars for a batch of `(slot, contracts)` into DuckDB."""
        timeline_buckets: Dict[datetime, Dict[str, Dict[float, Dict[str, Any]]]] = {}
        contracts_fetched = 0

        for slot, contracts in slot_contracts:
            for c in contracts:
                sym_start_str = start_str
                if not force_refresh:
                    wm_range = self.db.get_backfill_range(c.symbol, c.exchange, ivl)
                    if wm_range is not None:
                        wm_first, wm_last = wm_range
                        covers_start = wm_first > 0 and wm_first <= req_start_sec + 86400
                        is_fresh_tail = wm_last >= (req_end_sec - max(300, step_sec * 2))
                        if covers_start and is_fresh_tail:
                            continue
                        if covers_start and wm_last > req_start_sec:
                            sym_start_str = (
                                datetime.fromtimestamp(wm_last, tz=IST) - timedelta(days=1)
                            ).strftime("%Y-%m-%d")

                if oi_only:
                    odf = self.adapter.fetch_oi_history(
                        symbol=c.symbol,
                        exchange=c.exchange,
                        interval=ivl,
                        start_date=sym_start_str,
                        end_date=end_str,
                        background=background,
                    )
                else:
                    odf = self.adapter.fetch_history(
                        symbol=c.symbol,
                        exchange=c.exchange,
                        interval=ivl,
                        start_date=sym_start_str,
                        end_date=end_str,
                    )
                if odf.empty:
                    continue
                contracts_fetched += 1
                self.db.upsert_backfill_watermark(
                    c.symbol,
                    c.exchange,
                    ivl,
                    _to_epoch_sec(odf["timestamp"].iloc[-1].to_pydatetime()),
                    len(odf),
                    first_ts=_to_epoch_sec(odf["timestamp"].iloc[0].to_pydatetime()),
                )
                for row in odf.itertuples(index=False):
                    ts_dt = row.timestamp.to_pydatetime() if hasattr(row.timestamp, "to_pydatetime") else row.timestamp
                    exp_map = timeline_buckets.setdefault(ts_dt, {}).setdefault(slot.expiry, {})
                    strike_entry = exp_map.setdefault(
                        c.strike, {"strike": c.strike, "ce": None, "pe": None}
                    )
                    leg_payload = {
                        "symbol": c.symbol,
                        "ltp": float(getattr(row, "close", 0.0) or 0.0),
                        "open": float(getattr(row, "open", 0.0) or 0.0),
                        "high": float(getattr(row, "high", 0.0) or 0.0),
                        "low": float(getattr(row, "low", 0.0) or 0.0),
                        "volume": int(getattr(row, "volume", 0) or 0),
                        "oi": int(getattr(row, "oi", 0) or 0),
                        "lotsize": c.lotsize,
                    }
                    strike_entry["ce" if c.option_type == "CE" else "pe"] = leg_payload

        rows_written = 0
        slot_by_exp = {s.expiry: s for s, _ in slot_contracts}
        for ts_dt in sorted(timeline_buckets.keys()):
            spot_val = float(spot_series.get(ts_dt, 0.0))
            if spot_val <= 0 and spot_series:
                nearest_ts = min(spot_series.keys(), key=lambda t: abs((t - ts_dt).total_seconds()))
                if abs((nearest_ts - ts_dt).total_seconds()) <= 600:
                    spot_val = float(spot_series[nearest_ts])
            if spot_val <= 0:
                continue

            fut_prices_t: Dict[str, float] = {}
            chains_t: Dict[str, List[Dict[str, Any]]] = {}
            hist_slots: List[ExpirySlot] = []
            for exp, strike_dict in timeline_buckets[ts_dt].items():
                slot = slot_by_exp.get(exp)
                if slot is None:
                    continue
                f_map = fut_bars_by_exp.get(exp, {})
                if ts_dt in f_map:
                    fut_prices_t[exp] = float(f_map[ts_dt])
                chain_rows = [strike_dict[k] for k in sorted(strike_dict.keys())]
                hist_dte = max(0, (slot.expiry_date - ts_dt.date()).days)
                fwd = (
                    self.adapter._estimate_forward(chain_rows, spot_val, fut_prices_t.get(exp, 0.0))
                    if not oi_only
                    else (fut_prices_t.get(exp, 0.0) or spot_val)
                )
                hist_slot = ExpirySlot(
                    expiry=slot.expiry,
                    expiry_db=slot.expiry_db,
                    expiry_date=slot.expiry_date,
                    tier=slot.tier,
                    roles=list(slot.roles),
                    dte=hist_dte,
                    lot_size=slot.lot_size,
                    futures_symbol=slot.futures_symbol,
                    forward_price=fwd,
                )
                if not oi_only and self.config.compute_greeks and chain_rows and fwd > 0:
                    self.adapter.attach_local_black76_greeks(chain_rows, hist_slot, fwd, ts_dt)
                hist_slots.append(hist_slot)
                chains_t[exp] = chain_rows

            rows_written += self.db.save_chain_snapshot(
                timestamp=ts_dt,
                underlying=self.config.underlying,
                exchange=self.config.exchange,
                spot_price=spot_val,
                fut_prices=fut_prices_t,
                expiry_slots=hist_slots,
                chains_by_expiry=chains_t,
            )

        return contracts_fetched, len(timeline_buckets), rows_written

    def backfill_from_openalgo_history(
        self,
        *,
        days_back: Optional[int] = None,
        interval: Optional[str] = None,
        top_strikes_per_expiry: Optional[int] = None,
        strikes_filter: Optional[List[float]] = None,
        current_expiry_only: bool = False,
        force_refresh: bool = False,
        oi_only: bool = False,
        progressive: bool = False,
    ) -> Dict[str, Any]:
        """
        Bootstrap past (time, spot_price, option_price, oi) bars using OpenAlgo
        history and persist them into DuckDB, then re-hydrate the State Machine.

        Optimizations:
          - `current_expiry_only=True`: fetches only nearest active expiry (~3x fewer symbols).
          - `oi_only=True`: calls Angel One `getOIData` only (skips `getCandleData` per option
            and Futures history -> ~2x faster when Spot OHLC already drives the chart).
          - `progressive=True`: synchronously loads innermost ATM +/- 4 core strikes first
            so hover ΔOI works immediately, then backfills outer wing strikes in background.
        """
        if self.db is None:
            return {
                "status": "success",
                **self.sync_memory_window(
                    interval=interval or self.config.history_interval,
                    target_expiry="CURRENT" if current_expiry_only else None,
                    action="ensure_live",
                    force_refresh=force_refresh,
                    top_strikes_per_expiry=top_strikes_per_expiry,
                    strikes_filter=strikes_filter,
                ),
            }
        if not self.expiry_slots or not self.universe:
            self.initialize_universe()

        ivl = interval or self.config.history_interval
        lookback = int(days_back if days_back is not None else self.config.history_lookback_days)
        top_n = int(
            top_strikes_per_expiry
            if top_strikes_per_expiry is not None
            else self.config.backfill_top_strikes_per_expiry
        )

        now_ist = datetime.now(IST)
        end_str = now_ist.strftime("%Y-%m-%d")
        start_dt = now_ist - timedelta(days=max(1, lookback))
        start_str = start_dt.strftime("%Y-%m-%d")
        req_start_sec = int(start_dt.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
        req_end_sec = int(now_ist.timestamp())
        step_sec = {"1m": 60, "3m": 180, "5m": 300, "10m": 600, "15m": 900}.get(ivl, 180)

        target_slots = (
            [min(self.expiry_slots, key=lambda s: (s.dte, s.expiry_date))]
            if (current_expiry_only and self.expiry_slots)
            else list(self.expiry_slots)
        )

        # 1. Fetch Spot history
        spot_df = self.adapter.fetch_history(
            symbol=self.config.underlying,
            exchange=self.config.underlying_exchange,
            interval=ivl,
            start_date=start_str,
            end_date=end_str,
        )
        if spot_df.empty:
            return {
                "status": "error",
                "message": "No historical spot candles returned from OpenAlgo.",
                "bars_written": 0,
            }

        self.db.save_spot_candles(
            underlying=self.config.underlying,
            exchange=self.config.underlying_exchange,
            interval=ivl,
            spot_df=spot_df,
        )
        spot_series = spot_df.set_index("timestamp")["close"].to_dict()
        latest_spot = float(spot_df["close"].iloc[-1])
        spot_band_min = float(spot_df["low"].min()) if "low" in spot_df.columns else latest_spot
        spot_band_max = float(spot_df["high"].max()) if "high" in spot_df.columns else latest_spot

        # 2. Fetch Futures history only when full Greeks/premium backfill requested
        fut_bars_by_exp: Dict[str, Dict[pd.Timestamp, float]] = {}
        seen_fut_df: Dict[str, Dict[pd.Timestamp, float]] = {}
        if not oi_only:
            for slot in target_slots:
                if not slot.futures_symbol:
                    continue
                if slot.futures_symbol not in seen_fut_df:
                    fdf = self.adapter.fetch_history(
                        symbol=slot.futures_symbol,
                        exchange=self.config.exchange,
                        interval=ivl,
                        start_date=start_str,
                        end_date=end_str,
                    )
                    seen_fut_df[slot.futures_symbol] = (
                        fdf.set_index("timestamp")["close"].to_dict() if not fdf.empty else {}
                    )
                fut_bars_by_exp[slot.expiry] = seen_fut_df[slot.futures_symbol]

        # 3. Partition selected strikes into Phase-1 Core (ATM +/- 4) and Phase-2 Outer Wings
        core_batches: List[Tuple[ExpirySlot, List[OptionContractMeta]]] = []
        wing_batches: List[Tuple[ExpirySlot, List[OptionContractMeta]]] = []
        core_n = max(3, int(self.config.progressive_core_strikes))

        for slot in target_slots:
            contracts = (self._full_universe or self.universe).get(slot.expiry, [])
            if not contracts:
                continue

            if strikes_filter:
                keep_set = {float(k) for k in strikes_filter}
                ranked_strikes = sorted(keep_set, key=lambda k: abs(k - latest_spot))
            else:
                strike_ranks: Dict[float, Tuple[float, float, float]] = {}
                for c in contracts:
                    node = self.matrix_engine.state_machine.get_node(slot.expiry, c.strike, c.option_type)
                    oi_score = node.oi if node else 0.0
                    band_dist = (
                        0.0
                        if spot_band_min <= c.strike <= spot_band_max
                        else min(abs(c.strike - spot_band_min), abs(c.strike - spot_band_max))
                    )
                    cur_best = strike_ranks.get(c.strike)
                    cand = (round(band_dist, 2), -oi_score, abs(c.strike - latest_spot))
                    if cur_best is None or cand < cur_best:
                        strike_ranks[c.strike] = cand

                ranked_strikes = sorted(strike_ranks.keys(), key=lambda k: strike_ranks[k])[:top_n]

            if progressive and len(ranked_strikes) > core_n:
                # Center Phase-1 strikes directly around current Spot (ATM +/- 4)
                core_strikes = set(sorted(ranked_strikes, key=lambda k: abs(k - latest_spot))[:core_n])
                wing_strikes = set(ranked_strikes) - core_strikes
            else:
                core_strikes = set(ranked_strikes)
                wing_strikes = set()

            core_contracts = [c for c in contracts if c.strike in core_strikes]
            wing_contracts = [c for c in contracts if c.strike in wing_strikes]
            if core_contracts:
                core_batches.append((slot, core_contracts))
            if wing_contracts:
                wing_batches.append((slot, wing_contracts))

        total_contracts = sum(len(cs) for _, cs in core_batches) + sum(len(ws) for _, ws in wing_batches)
        with self._backfill_lock:
            self._backfill_status = {
                "running": True,
                "phase": "core_loading",
                "wings_pending": bool(wing_batches),
                "contracts_fetched": 0,
                "total_contracts": total_contracts,
            }

        # 4. Execute Phase 1 synchronously
        c_fetched, ts_count, rows_written = self._backfill_contract_batch(
            slot_contracts=core_batches,
            spot_series=spot_series,
            fut_bars_by_exp=fut_bars_by_exp,
            ivl=ivl,
            start_str=start_str,
            end_str=end_str,
            req_start_sec=req_start_sec,
            req_end_sec=req_end_sec,
            step_sec=step_sec,
            oi_only=oi_only,
            force_refresh=force_refresh,
            background=False,
        )
        frames_hydrated = self.hydrate_from_history()

        # 5. Schedule Phase 2 background wings if progressive
        if wing_batches:
            with self._backfill_lock:
                self._backfill_status = {
                    "running": True,
                    "phase": "wings_background",
                    "wings_pending": True,
                    "contracts_fetched": c_fetched,
                    "total_contracts": total_contracts,
                }

            def _run_wings() -> None:
                try:
                    w_fetched, _, _ = self._backfill_contract_batch(
                        slot_contracts=wing_batches,
                        spot_series=spot_series,
                        fut_bars_by_exp=fut_bars_by_exp,
                        ivl=ivl,
                        start_str=start_str,
                        end_str=end_str,
                        req_start_sec=req_start_sec,
                        req_end_sec=req_end_sec,
                        step_sec=step_sec,
                        oi_only=oi_only,
                        force_refresh=force_refresh,
                        background=True,
                    )
                    self.hydrate_from_history()
                    with self._backfill_lock:
                        self._backfill_status = {
                            "running": False,
                            "phase": "complete",
                            "wings_pending": False,
                            "contracts_fetched": c_fetched + w_fetched,
                            "total_contracts": total_contracts,
                        }
                except Exception as exc:
                    logger.warning(f"Background Phase-2 wing backfill error: {exc}")
                    with self._backfill_lock:
                        self._backfill_status["running"] = False
                        self._backfill_status["wings_pending"] = False
                        self._backfill_status["phase"] = "error"

            self._backfill_thread = threading.Thread(target=_run_wings, daemon=True)
            self._backfill_thread.start()
        else:
            with self._backfill_lock:
                self._backfill_status = {
                    "running": False,
                    "phase": "complete",
                    "wings_pending": False,
                    "contracts_fetched": c_fetched,
                    "total_contracts": total_contracts,
                }

        return {
            "status": "success",
            "contracts_fetched": c_fetched,
            "total_contracts": total_contracts,
            "timestamps_backfilled": ts_count,
            "rows_written": rows_written,
            "frames_hydrated": frames_hydrated,
            "phase": "core_ready" if wing_batches else "complete",
            "wings_pending": bool(wing_batches),
            "oi_only": oi_only,
        }

    # ------------------------------------------------------------------
    # Time-Travel Queries ("OI Data Time Machine")
    # ------------------------------------------------------------------

    def time_travel_as_of(self, target_ts: int) -> Optional[OITimeMachineSnapshot]:
        """
        Reconstruct the exact Multi-Expiry Matrix & Strike State Machines
        as of any past epoch timestamp `target_ts` by replaying persisted frames
        from session start up to `target_ts`.
        """
        if self.db is None:
            return self.memory.get_snapshot_as_of(self.config.underlying, int(target_ts)) or self.latest_snapshot
        frames = self.db.load_frames_in_range(self.config.underlying, end_ts=int(target_ts))
        if not frames:
            return None

        # Replay on a fresh transient matrix engine so live state is never mutated
        replay_engine = MultiExpiryMatrixEngine(self.config)
        snap: Optional[OITimeMachineSnapshot] = None
        for frame in frames:
            snap = replay_engine.process_frame(
                timestamp=frame["timestamp"],
                spot_price=frame["spot_price"],
                fut_prices=frame["fut_prices"],
                expiry_slots=frame["expiry_slots"],
                chains_by_expiry=frame["chains_by_expiry"],
            )
        return snap

    def get_strike_state_details(self, strike: float, expiry: Optional[str] = None) -> Dict[str, Any]:
        """Return past-to-current state machine details + DB timeline for a single strike."""
        exp_filter = expiry.strip().upper() if expiry else None
        nodes = self.matrix_engine.state_machine.get_nodes_for_strike(strike)
        if exp_filter:
            nodes = [n for n in nodes if n.expiry.upper() == exp_filter]
        timeline = (
            self.db.get_strike_timeline(self.config.underlying, strike, expiry=exp_filter)
            if self.db is not None
            else []
        )
        transitions = (
            self.db.get_transitions(self.config.underlying, expiry=exp_filter, strike=strike)
            if self.db is not None
            else []
        )
        return {
            "strike": float(strike),
            "underlying": self.config.underlying,
            "expiry": exp_filter or "",
            "states": [n.to_dict() for n in nodes],
            "timeline": timeline,
            "transitions": transitions,
        }

    # ------------------------------------------------------------------
    # Live 1m / 3m Spot Candlestick Chart & Hover Candle Strike ΔOI
    # ------------------------------------------------------------------

    def ensure_spot_candles(
        self,
        interval: str = "3m",
        *,
        days_back: Optional[int] = None,
        force_refresh: bool = False,
    ) -> int:
        """
        Fetch Spot OHLC history (single symbol call) for `1m`/`3m` if DuckDB/memory
        doesn't already hold fresh candles for today/recent session.
        """
        ivl = str(interval or "3m").strip()
        if not force_refresh:
            latest_ts = (
                self.db.get_latest_spot_candle_ts(self.config.underlying, ivl)
                if self.db is not None
                else (self.memory.get_spot_bounds(self.config.underlying, ivl) or (None, None))[1]
            )
            if latest_ts is not None:
                now_sec = int(datetime.now(IST).timestamp())
                fresh_sec = 90 if ivl == "1m" else 180
                if (now_sec - latest_ts) < fresh_sec:
                    return 0

        try:
            lookback = int(days_back or self.config.spot_history_lookback_days)
            now_ist = datetime.now(IST)
            start_str = (now_ist - timedelta(days=max(1, lookback))).strftime("%Y-%m-%d")
            end_str = now_ist.strftime("%Y-%m-%d")
            spot_df = self.adapter.fetch_history(
                symbol=self.config.underlying,
                exchange=self.config.underlying_exchange,
                interval=ivl,
                start_date=start_str,
                end_date=end_str,
                prefer_db_first=self.config.enable_db,
            )
            if spot_df is not None and not spot_df.empty:
                self.memory.upsert_spot_df(self.config.underlying, ivl, spot_df)
                if self.db is not None:
                    return self.db.save_spot_candles(
                        underlying=self.config.underlying,
                        exchange=self.config.underlying_exchange,
                        interval=ivl,
                        spot_df=spot_df,
                    )
                return len(spot_df)
        except Exception as exc:
            logger.debug(f"Spot candle history fetch skipped/failed for {self.config.underlying} ({ivl}): {exc}")
        return 0

    def _previous_trading_day(self, ref_day: datetime) -> datetime:
        d = ref_day - timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d

    def _persist_timeline_to_db(
        self,
        slot: ExpirySlot,
        ivl: str,
        timeline: Dict[int, Dict[float, Dict[str, Any]]],
        *,
        mark_bootstrapped: bool = False,
        force_complete_days: Optional[set[str]] = None,
        exhausted_left: bool = False,
        now_ist: Optional[datetime] = None,
    ) -> int:
        """Write-through fetched OI timeline from L1 RAM into L2 DuckDB + day-completeness ledger."""
        if self.db is None or not timeline:
            return 0
        ref_now = (now_ist if now_ist.tzinfo else now_ist.replace(tzinfo=IST)) if now_ist is not None else datetime.now(IST)
        today_str = ref_now.strftime("%Y-%m-%d")
        bounds = get_exchange_session_bounds(ref_now.date(), self.config.exchange)
        market_closed = bounds is None or ref_now >= (bounds[1] + timedelta(minutes=5))
        contracts = (self._full_universe or self.universe).get(slot.expiry, [])
        symbol_map: Dict[Tuple[float, str], str] = {
            (float(c.strike), c.option_type): c.symbol for c in contracts
        }
        spot_close_map = self.memory.get_spot_close_map(self.config.underlying, ivl)
        written = self.db.save_oi_timeline_batch(
            underlying=self.config.underlying,
            exchange=self.config.exchange,
            expiry=slot.expiry,
            expiry_tier=slot.tier.value,
            dte=slot.dte,
            lotsize=slot.lot_size,
            timeline=timeline,
            spot_close_by_ts=spot_close_map,
            symbol_map=symbol_map,
        )
        by_day: Dict[str, List[int]] = {}
        strikes_by_day: Dict[str, set[float]] = {}
        for b_ts, sdict in timeline.items():
            td = _from_epoch_sec(b_ts).strftime("%Y-%m-%d")
            by_day.setdefault(td, []).append(int(b_ts))
            strikes_by_day.setdefault(td, set()).update(float(k) for k in sdict.keys())
        for td, ts_list in by_day.items():
            is_done = bool(
                (force_complete_days and td in force_complete_days)
                or td < today_str
                or (td == today_str and market_closed)
            )
            self.db.upsert_expiry_day_cache(
                underlying=self.config.underlying,
                expiry=slot.expiry,
                interval=ivl,
                trading_date=td,
                bar_count=len(ts_list),
                strike_count=len(strikes_by_day.get(td, set())),
                covered_from_ts=min(ts_list),
                covered_to_ts=max(ts_list),
                is_complete=is_done,
                history_bootstrapped=mark_bootstrapped,
                exhausted_left=exhausted_left,
            )
            self.memory.record_day_state(
                self.config.underlying, slot.expiry, ivl, td, is_complete=is_done
            )
        return written

    def _hydrate_expiry_from_db(
        self,
        slot: ExpirySlot,
        ivl: str,
        *,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        trading_date: Optional[str] = None,
        mark_hydrated: bool = True,
    ) -> Dict[str, Any]:
        """Read-through selected expiry Spot + OI bars from L2 DuckDB into L1 RAM."""
        if self.db is None:
            return {
                "spot_bars_loaded": 0,
                "db_bars_loaded": 0,
                "cached_days": [],
                "complete_days": [],
                "history_bootstrapped": False,
                "exhausted_left": False,
            }
        spot_rows = self.db.load_spot_candles_range(
            self.config.underlying,
            ivl,
            start_ts=start_ts,
            end_ts=end_ts,
            limit=1500,
        )
        spot_added = self.memory.upsert_spot_rows(self.config.underlying, ivl, spot_rows)
        timeline, min_b, max_b, bar_count = self.db.load_expiry_oi_timeline(
            self.config.underlying,
            slot.expiry,
            ivl,
            start_ts=start_ts,
            end_ts=end_ts,
            trading_date=trading_date,
            limit_bars=1500,
        )
        if timeline:
            self.memory.upsert_oi_timeline(
                self.config.underlying,
                slot.expiry,
                ivl,
                timeline,
                covered_from_ts=min_b,
                covered_to_ts=max_b,
            )
        summary = self.db.get_expiry_cache_summary(self.config.underlying, slot.expiry, ivl)
        if mark_hydrated:
            self.memory.mark_db_hydrated(
                self.config.underlying,
                slot.expiry,
                ivl,
                True,
                cached_days=summary["cached_days"],
                complete_days=summary["complete_days"],
                db_oi_bars=summary["db_oi_bars"],
                exhausted_left=summary["exhausted_left"],
            )
            if summary.get("history_bootstrapped"):
                self.memory.mark_history_bootstrapped(self.config.underlying, slot.expiry, ivl, True)
        return {
            "spot_bars_loaded": spot_added,
            "db_bars_loaded": bar_count,
            "cached_days": summary["cached_days"],
            "complete_days": summary["complete_days"],
            "history_bootstrapped": bool(summary.get("history_bootstrapped")),
            "db_oi_bars": summary["db_oi_bars"],
            "exhausted_left": summary["exhausted_left"],
        }

    def _fetch_oi_window_to_memory(
        self,
        *,
        slot: ExpirySlot,
        ivl: str,
        start_str: str,
        end_str: str,
        req_start_sec: int,
        req_end_sec: int,
        top_strikes_per_expiry: Optional[int] = None,
        strikes_filter: Optional[List[float]] = None,
        progressive_wings: bool = True,
        mark_bootstrapped: bool = False,
        force_complete_days: Optional[set[str]] = None,
        now_ist: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Fetch Spot + Expiry OI (`getOIData` OI-only) for `[start_str .. end_str]` into
        L1 `self.memory` and write-through into L2 `self.db` (when enabled) with strict
        throttling, rate-limit cooldown, and progressive Core->Wings.
        """
        now_mono = time.monotonic()
        if now_mono < self._rate_limit_until:
            cool = int(round(self._rate_limit_until - now_mono))
            return {
                "contracts_fetched": 0,
                "bars_added": 0,
                "db_rows_written": 0,
                "rate_limited": True,
                "cooldown_seconds": cool,
                "wings_pending": False,
            }

        step_sec = INTERVAL_SECONDS.get(ivl, 180)
        top_n = int(top_strikes_per_expiry or self.config.backfill_top_strikes_per_expiry)

        # 1. Fetch Spot only if missing for requested range in shared Spot memory
        spot_bounds = self.memory.get_spot_bounds(self.config.underlying, ivl)
        need_spot = (
            spot_bounds is None
            or req_start_sec < (spot_bounds[0] - step_sec * 4)
            or req_end_sec > (spot_bounds[1] + step_sec * 2)
        )
        if need_spot:
            try:
                spot_df = self.adapter.fetch_history(
                    symbol=self.config.underlying,
                    exchange=self.config.underlying_exchange,
                    interval=ivl,
                    start_date=start_str,
                    end_date=end_str,
                    prefer_db_first=False,
                )
                if spot_df is not None and not spot_df.empty:
                    self.memory.upsert_spot_df(self.config.underlying, ivl, spot_df)
                    if self.db is not None:
                        self.db.save_spot_candles(
                            underlying=self.config.underlying,
                            exchange=self.config.underlying_exchange,
                            interval=ivl,
                            spot_df=spot_df,
                        )
            except Exception as exc:
                msg = str(exc).lower()
                if "rate limit" in msg or "busy" in msg or "403" in msg or "429" in msg:
                    self._rate_limit_until = time.monotonic() + 12.0
                    return {
                        "contracts_fetched": 0,
                        "bars_added": 0,
                        "db_rows_written": 0,
                        "rate_limited": True,
                        "cooldown_seconds": 12,
                        "wings_pending": False,
                    }
                logger.warning(f"Hybrid Spot fetch failed ({start_str}..{end_str}): {exc}")

        # Determine Spot corridor for strike selection
        spot_bundle = self.memory.get_chart_bundle(self.config.underlying, expiry=slot.expiry, interval=ivl, bars_limit=500)
        spot_candles = spot_bundle["candles"]
        latest_spot = float(spot_candles[-1]["close"]) if spot_candles else (
            self.latest_snapshot.spot_price if self.latest_snapshot else 0.0
        )
        if latest_spot <= 0:
            # Fallback quick live spot quote
            try:
                q = self.adapter.fetch_multiquotes([{"symbol": self.config.underlying, "exchange": self.config.underlying_exchange}])
                tick = q.get((self.config.underlying, self.config.underlying_exchange))
                if tick and tick.ltp > 0:
                    latest_spot = float(tick.ltp)
            except Exception:
                pass

        contracts = (self._full_universe or self.universe).get(slot.expiry, [])
        if not contracts:
            return {"contracts_fetched": 0, "bars_added": 0, "rate_limited": False, "cooldown_seconds": 0, "wings_pending": False}

        if strikes_filter:
            ranked_strikes = sorted({float(k) for k in strikes_filter}, key=lambda k: abs(k - latest_spot))
        else:
            all_k = sorted({c.strike for c in contracts})
            ranked_strikes = sorted(all_k, key=lambda k: abs(k - latest_spot))[:top_n] if latest_spot > 0 else all_k[:top_n]

        core_n = max(3, int(self.config.progressive_core_strikes))
        if progressive_wings and len(ranked_strikes) > core_n:
            core_strikes = set(sorted(ranked_strikes, key=lambda k: abs(k - latest_spot))[:core_n])
            wing_strikes = set(ranked_strikes) - core_strikes
        else:
            core_strikes = set(ranked_strikes)
            wing_strikes = set()

        core_contracts = [c for c in contracts if c.strike in core_strikes]
        wing_contracts = [c for c in contracts if c.strike in wing_strikes]

        def _run_batch(
            batch: List[OptionContractMeta],
            *,
            background: bool,
            stop_event: Optional[threading.Event] = None,
        ) -> Tuple[int, int, int, bool]:
            timeline: Dict[int, Dict[float, Dict[str, Any]]] = {}
            fetched = 0
            rate_hit = False
            delay = float(self.config.history_delay_seconds)
            for idx, c in enumerate(batch):
                if stop_event is not None and stop_event.is_set():
                    break
                if time.monotonic() < self._rate_limit_until:
                    rate_hit = True
                    break
                if idx > 0 and delay > 0:
                    time.sleep(delay)
                    if stop_event is not None and stop_event.is_set():
                        break
                try:
                    odf = self.adapter.fetch_oi_history(
                        symbol=c.symbol,
                        exchange=c.exchange,
                        interval=ivl,
                        start_date=start_str,
                        end_date=end_str,
                        background=background,
                    )
                except Exception as exc:
                    msg = str(exc).lower()
                    if "rate limit" in msg or "busy" in msg or "403" in msg or "429" in msg:
                        self._rate_limit_until = time.monotonic() + 12.0
                        rate_hit = True
                        break
                    continue

                if odf.empty:
                    continue
                fetched += 1
                for row in odf.itertuples(index=False):
                    ts_dt = row.timestamp.to_pydatetime() if hasattr(row.timestamp, "to_pydatetime") else row.timestamp
                    if ts_dt.tzinfo is None:
                        ts_dt = ts_dt.replace(tzinfo=IST)
                    b_ts = (_to_epoch_sec(ts_dt) // step_sec) * step_sec
                    leg = timeline.setdefault(b_ts, {}).setdefault(
                        float(c.strike),
                        {"ce_oi": 0, "pe_oi": 0, "ce_ltp": 0.0, "pe_ltp": 0.0, "ce_vol": 0, "pe_vol": 0},
                    )
                    oi_val = int(getattr(row, "oi", 0) or 0)
                    ltp_val = float(getattr(row, "close", 0.0) or 0.0)
                    vol_val = int(getattr(row, "volume", 0) or 0)
                    if c.option_type == "CE":
                        leg["ce_oi"] = oi_val
                        if ltp_val > 0:
                            leg["ce_ltp"] = ltp_val
                        if vol_val > 0:
                            leg["ce_vol"] = vol_val
                    else:
                        leg["pe_oi"] = oi_val
                        if ltp_val > 0:
                            leg["pe_ltp"] = ltp_val
                        if vol_val > 0:
                            leg["pe_vol"] = vol_val

            cov_from = min(timeline.keys()) if timeline else None
            cov_to = max(timeline.keys()) if timeline else None
            merged = 0
            db_written = 0
            if timeline:
                with self._state_lock:
                    merged = self.memory.upsert_oi_timeline(
                        self.config.underlying,
                        slot.expiry,
                        ivl,
                        timeline,
                        covered_from_ts=cov_from,
                        covered_to_ts=cov_to,
                    )
                    if self.db is not None:
                        db_written = self._persist_timeline_to_db(
                            slot,
                            ivl,
                            timeline,
                            mark_bootstrapped=(mark_bootstrapped and fetched > 0 and not rate_hit and not background),
                            force_complete_days=(force_complete_days if not rate_hit else None),
                            now_ist=now_ist,
                        )
            return fetched, merged, db_written, rate_hit

        total_contracts = len(core_contracts) + len(wing_contracts)
        with self._backfill_lock:
            self._backfill_status = {
                "running": True,
                "phase": "core_loading",
                "wings_pending": bool(wing_contracts),
                "contracts_fetched": 0,
                "total_contracts": total_contracts,
                "rate_limited": False,
                "cooldown_seconds": 0,
            }

        c_fetched, rows_merged, db_written, rate_hit = _run_batch(core_contracts, background=False)
        spawned_wings = False

        if wing_contracts and not rate_hit:
            wing_key = (self.config.underlying, slot.expiry, ivl)
            stop_event: Optional[threading.Event] = None
            with self._backfill_lock:
                alive = self._backfill_thread is not None and self._backfill_thread.is_alive()
                if alive and self._active_wing_key == wing_key:
                    # Same expiry+interval already fetching wings — do not stack duplicate broker threads
                    spawned_wings = True
                else:
                    if alive:
                        self._wing_stop_event.set()
                    stop_event = threading.Event()
                    self._wing_stop_event = stop_event
                    self._active_wing_key = wing_key
                    self._backfill_status = {
                        "running": True,
                        "phase": "wings_background",
                        "wings_pending": True,
                        "contracts_fetched": c_fetched,
                        "total_contracts": total_contracts,
                        "rate_limited": False,
                        "cooldown_seconds": 0,
                    }

            if stop_event is not None:
                local_stop = stop_event

                def _bg_wings() -> None:
                    try:
                        w_fetched, _, _w_db, w_rate = _run_batch(
                            wing_contracts, background=True, stop_event=local_stop
                        )
                        with self._backfill_lock:
                            if not local_stop.is_set() and self._wing_stop_event is local_stop:
                                self._active_wing_key = None
                                self._backfill_status = {
                                    "running": False,
                                    "phase": "rate_limited" if w_rate else "complete",
                                    "wings_pending": False,
                                    "contracts_fetched": c_fetched + w_fetched,
                                    "total_contracts": total_contracts,
                                    "rate_limited": w_rate,
                                    "cooldown_seconds": 12 if w_rate else 0,
                                }
                    except Exception as exc:
                        logger.warning(f"Background memory wing sync error: {exc}")
                        with self._backfill_lock:
                            if not local_stop.is_set() and self._wing_stop_event is local_stop:
                                self._active_wing_key = None
                                self._backfill_status["running"] = False
                                self._backfill_status["wings_pending"] = False
                                self._backfill_status["phase"] = "error"

                self._backfill_thread = threading.Thread(
                    target=_bg_wings, daemon=True, name="OITimeMachineMemWings"
                )
                self._backfill_thread.start()
                spawned_wings = True
        else:
            with self._backfill_lock:
                self._backfill_status = {
                    "running": False,
                    "phase": "rate_limited" if rate_hit else "complete",
                    "wings_pending": False,
                    "contracts_fetched": c_fetched,
                    "total_contracts": total_contracts,
                    "rate_limited": rate_hit,
                    "cooldown_seconds": 12 if rate_hit else 0,
                }

        return {
            "contracts_fetched": c_fetched,
            "bars_added": rows_merged,
            "db_rows_written": db_written,
            "rate_limited": rate_hit,
            "cooldown_seconds": 12 if rate_hit else 0,
            "wings_pending": spawned_wings,
        }

    def sync_memory_window(
        self,
        *,
        interval: str = "3m",
        target_expiry: Optional[str] = None,
        action: str = "ensure_live",
        before_ts: Optional[int] = None,
        force_refresh: bool = False,
        top_strikes_per_expiry: Optional[int] = None,
        strikes_filter: Optional[List[float]] = None,
        now_ist: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Hybrid L1 (In-Memory) + L2 (DuckDB) selected-expiry synchronization:
          - Cold L1 miss: read-through selected expiry from L2 DuckDB into L1 RAM first.
          - Initial boot (no DB history): fetch 1 trading day -> write-through L1 + L2.
          - Returning later / warm L1 hit: serve from RAM; during live hours fetch ONLY delta tail.
          - `action='scroll_left'`: check L2 DuckDB day ledger first -> broker only on DB miss -> write-through.
        """
        self._ensure_universe_fresh()

        slot = self._resolve_target_slot(target_expiry)
        if slot is None:
            return {
                "expiry": "",
                "prepended_count": 0,
                "contracts_fetched": 0,
                "fetched_new": False,
                "source": "INIT",
                "db_bars_loaded": 0,
                "db_rows_written": 0,
                "rate_limited": False,
            }

        ivl = str(interval or "3m").strip()
        step_sec = INTERVAL_SECONDS.get(ivl, 180)
        now_ist = (now_ist if now_ist.tzinfo else now_ist.replace(tzinfo=IST)) if now_ist is not None else datetime.now(IST)
        now_sec = int(now_ist.timestamp())
        has_db = self.db is not None

        with self._sync_lock:
            cov = self.memory.get_oi_coverage(self.config.underlying, slot.expiry, ivl)
            prepended_count = 0
            fetched_new = False
            contracts_fetched = 0
            db_bars_loaded = 0
            db_rows_written = 0
            rate_limited = False
            source = "RAM"

            # Step A: Cold L1 -> L2 DuckDB read-through (only runs once per (underlying, expiry, interval)!)
            if has_db and not cov.get("db_hydrated"):
                hyd = self._hydrate_expiry_from_db(slot, ivl)
                db_bars_loaded = int(hyd.get("db_bars_loaded") or 0)
                if db_bars_loaded > 0 or int(hyd.get("spot_bars_loaded") or 0) > 0:
                    source = "DB+RAM"
                cov = self.memory.get_oi_coverage(self.config.underlying, slot.expiry, ivl)

            if action == "scroll_left" and not cov.get("exhausted_left"):
                anchor_ts = int(before_ts or cov.get("earliest_ts") or now_sec)
                anchor_dt = datetime.fromtimestamp(anchor_ts, tz=IST)
                target_start = anchor_dt
                steps_left = max(1, int(self.config.scroll_chunk_days))
                while steps_left > 0:
                    target_start = self._previous_trading_day(target_start)
                    steps_left -= 1

                if (now_ist.date() - target_start.date()).days > int(self.config.max_scroll_lookback_days):
                    self.memory.mark_exhausted_left(self.config.underlying, slot.expiry, ivl, True)
                    if has_db:
                        self.db.upsert_expiry_day_cache(
                            underlying=self.config.underlying,
                            expiry=slot.expiry,
                            interval=ivl,
                            trading_date=anchor_dt.strftime("%Y-%m-%d"),
                            exhausted_left=True,
                        )
                else:
                    old_count = int(cov.get("candle_count") or 0)
                    target_day_str = target_start.strftime("%Y-%m-%d")
                    day_start_sec = int(target_start.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
                    end_dt_slice = anchor_dt - timedelta(seconds=step_sec)
                    if end_dt_slice.date() > target_start.date():
                        end_dt_slice = target_start.replace(hour=15, minute=30, second=0, microsecond=0)
                    day_end_sec = int(end_dt_slice.timestamp())

                    # Check L2 DuckDB first for a completed trading day (0 Angel API calls!)
                    day_cache = (
                        self.db.get_expiry_day_cache(self.config.underlying, slot.expiry, ivl, trading_date=target_day_str).get(target_day_str)
                        if has_db
                        else None
                    )
                    if day_cache and day_cache.get("is_complete"):
                        hyd_d = self._hydrate_expiry_from_db(
                            slot,
                            ivl,
                            start_ts=day_start_sec,
                            end_ts=day_end_sec,
                            trading_date=target_day_str,
                            mark_hydrated=False,
                        )
                        db_bars_loaded += int(hyd_d.get("db_bars_loaded") or 0)
                        after_cov_db = self.memory.get_oi_coverage(self.config.underlying, slot.expiry, ivl)
                        prepended_count = max(0, int(after_cov_db.get("candle_count") or 0) - old_count)
                        source = "DB+RAM"
                        fetched_new = prepended_count > 0 or db_bars_loaded > 0
                    else:
                        if has_db and day_cache:
                            # Partial DB rows (e.g. afternoon live scan) -> hydrate first before filling morning gap
                            hyd_p = self._hydrate_expiry_from_db(
                                slot,
                                ivl,
                                start_ts=day_start_sec,
                                end_ts=day_end_sec,
                                trading_date=target_day_str,
                                mark_hydrated=False,
                            )
                            db_bars_loaded += int(hyd_p.get("db_bars_loaded") or 0)

                        start_s = target_start.strftime("%Y-%m-%d 09:15")
                        end_s = end_dt_slice.strftime("%Y-%m-%d %H:%M") if end_dt_slice > target_start else target_start.strftime("%Y-%m-%d 15:30")
                        res = self._fetch_oi_window_to_memory(
                            slot=slot,
                            ivl=ivl,
                            start_str=start_s,
                            end_str=end_s,
                            req_start_sec=day_start_sec,
                            req_end_sec=day_end_sec,
                            top_strikes_per_expiry=top_strikes_per_expiry,
                            strikes_filter=strikes_filter,
                            progressive_wings=True,
                            mark_bootstrapped=True,
                            force_complete_days={target_day_str},
                            now_ist=now_ist,
                        )
                        contracts_fetched = int(res.get("contracts_fetched") or 0)
                        db_rows_written += int(res.get("db_rows_written") or 0)
                        rate_limited = bool(res.get("rate_limited"))
                        source = "API->DB+RAM" if has_db else "API->RAM"
                        after_cov = self.memory.get_oi_coverage(self.config.underlying, slot.expiry, ivl)
                        new_count = int(after_cov.get("candle_count") or 0)
                        prepended_count = max(0, new_count - old_count)
                        fetched_new = contracts_fetched > 0 or prepended_count > 0

                        if prepended_count == 0 and not rate_limited:
                            # Holiday fallback: check one earlier trading day (DB first, then Angel)
                            prev2 = self._previous_trading_day(target_start)
                            prev2_str = prev2.strftime("%Y-%m-%d")
                            if (now_ist.date() - prev2.date()).days <= int(self.config.max_scroll_lookback_days):
                                p2_start = int(prev2.replace(hour=9, minute=15, second=0, microsecond=0).timestamp())
                                p2_end = int(prev2.replace(hour=15, minute=30, second=0, microsecond=0).timestamp())
                                p2_cache = (
                                    self.db.get_expiry_day_cache(self.config.underlying, slot.expiry, ivl, trading_date=prev2_str).get(prev2_str)
                                    if has_db
                                    else None
                                )
                                if p2_cache and p2_cache.get("is_complete"):
                                    hyd_p2 = self._hydrate_expiry_from_db(
                                        slot,
                                        ivl,
                                        start_ts=p2_start,
                                        end_ts=p2_end,
                                        trading_date=prev2_str,
                                        mark_hydrated=False,
                                    )
                                    db_bars_loaded += int(hyd_p2.get("db_bars_loaded") or 0)
                                    source = "DB+RAM"
                                else:
                                    res2 = self._fetch_oi_window_to_memory(
                                        slot=slot,
                                        ivl=ivl,
                                        start_str=prev2.strftime("%Y-%m-%d 09:15"),
                                        end_str=prev2.strftime("%Y-%m-%d 15:30"),
                                        req_start_sec=p2_start,
                                        req_end_sec=p2_end,
                                        top_strikes_per_expiry=top_strikes_per_expiry,
                                        strikes_filter=strikes_filter,
                                        progressive_wings=True,
                                        mark_bootstrapped=True,
                                        force_complete_days={prev2_str},
                                        now_ist=now_ist,
                                    )
                                    contracts_fetched += int(res2.get("contracts_fetched") or 0)
                                    db_rows_written += int(res2.get("db_rows_written") or 0)
                                    rate_limited = bool(res2.get("rate_limited"))
                                after_cov2 = self.memory.get_oi_coverage(self.config.underlying, slot.expiry, ivl)
                                prepended_count = max(0, int(after_cov2.get("candle_count") or 0) - old_count)
                                fetched_new = prepended_count > 0 or contracts_fetched > 0
                            if prepended_count == 0 and not rate_limited:
                                self.memory.mark_exhausted_left(self.config.underlying, slot.expiry, ivl, True)
                                if has_db:
                                    self.db.upsert_expiry_day_cache(
                                        underlying=self.config.underlying,
                                        expiry=slot.expiry,
                                        interval=ivl,
                                        trading_date=target_day_str,
                                        exhausted_left=True,
                                    )

            elif action != "load" and (
                force_refresh or not cov.get("has_data") or not cov.get("has_spot") or not cov.get("history_bootstrapped")
            ):
                boot_key = (self.config.underlying, slot.expiry, ivl)
                retry_after = self._empty_bootstrap_retry_at.get(boot_key, 0.0)
                if not force_refresh and time.monotonic() < retry_after:
                    source = "EMPTY_RETRY_WAIT"
                else:
                    # Initial on-demand load: compact 1 trading day (or weekend fallback) -> write-through L1 + L2
                    start_dt = now_ist
                    while start_dt.weekday() >= 5:
                        start_dt -= timedelta(days=1)
                    if start_dt.date() == now_ist.date() and now_ist.hour < 9:
                        start_dt = self._previous_trading_day(start_dt)
                    init_days = max(1, int(self.config.initial_chart_days))
                    if init_days > 1:
                        for _ in range(init_days - 1):
                            start_dt = self._previous_trading_day(start_dt)

                    res = self._fetch_oi_window_to_memory(
                        slot=slot,
                        ivl=ivl,
                        start_str=start_dt.strftime("%Y-%m-%d"),
                        end_str=now_ist.strftime("%Y-%m-%d"),
                        req_start_sec=int(start_dt.replace(hour=9, minute=15, second=0, microsecond=0).timestamp()),
                        req_end_sec=now_sec,
                        top_strikes_per_expiry=top_strikes_per_expiry,
                        strikes_filter=strikes_filter,
                        progressive_wings=True,
                        mark_bootstrapped=True,
                        now_ist=now_ist,
                    )
                    contracts_fetched = int(res.get("contracts_fetched") or 0)
                    db_rows_written = int(res.get("db_rows_written") or 0)
                    fetched_new = contracts_fetched > 0
                    rate_limited = bool(res.get("rate_limited"))
                    if contracts_fetched > 0 or not cov.get("has_data"):
                        source = "API->DB+RAM" if has_db else "API->RAM"
                    if not rate_limited and contracts_fetched > 0:
                        self._empty_bootstrap_retry_at.pop(boot_key, None)
                        self.memory.mark_history_bootstrapped(self.config.underlying, slot.expiry, ivl, True)
                    elif not rate_limited and contracts_fetched == 0:
                        # Avoid hammering broker on empty/holiday reply while allowing retry after 60s
                        self._empty_bootstrap_retry_at[boot_key] = time.monotonic() + 60.0

            elif action != "load":
                # Warm L1 Hit + Delta Right-Tail Check: fetch ONLY new bars since `covered_to_ts`!
                cov_to = int(cov.get("covered_to_ts") or 0)
                if cov_to > 0 and _is_live_market_hours(now_ist, self.config.exchange) and (now_sec - cov_to) > max(180, step_sec * 1.5):
                    tail_dt = datetime.fromtimestamp(max(0, cov_to - step_sec), tz=IST)
                    today_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
                    if tail_dt.date() < now_ist.date():
                        tail_dt = today_open
                    res = self._fetch_oi_window_to_memory(
                        slot=slot,
                        ivl=ivl,
                        start_str=tail_dt.strftime("%Y-%m-%d %H:%M"),
                        end_str=now_ist.strftime("%Y-%m-%d %H:%M"),
                        req_start_sec=int(tail_dt.timestamp()),
                        req_end_sec=now_sec,
                        top_strikes_per_expiry=top_strikes_per_expiry,
                        strikes_filter=strikes_filter,
                        progressive_wings=False,
                        mark_bootstrapped=True,
                        now_ist=now_ist,
                    )
                    contracts_fetched = int(res.get("contracts_fetched") or 0)
                    db_rows_written = int(res.get("db_rows_written") or 0)
                    fetched_new = contracts_fetched > 0
                    rate_limited = bool(res.get("rate_limited"))
                    if contracts_fetched > 0:
                        source = "DELTA->DB+RAM" if has_db else "DELTA->RAM"

            self.memory.set_last_source(self.config.underlying, slot.expiry, ivl, source)
            final_cov = self.memory.get_oi_coverage(self.config.underlying, slot.expiry, ivl)
            return {
                "expiry": slot.expiry,
                "prepended_count": prepended_count,
                "contracts_fetched": contracts_fetched,
                "fetched_new": fetched_new,
                "rate_limited": rate_limited,
                "source": source,
                "db_bars_loaded": db_bars_loaded,
                "db_rows_written": db_rows_written,
                "db_oi_bars": final_cov.get("db_oi_bars", 0),
                "cached_days": final_cov.get("cached_days", []),
            }

    def _compute_current_expiry_levels(
        self, snap: OITimeMachineSnapshot, cur_exp: str
    ) -> Tuple[Dict[str, Any], Dict[str, Dict[str, Any]]]:
        best_pe_k, best_pe_val = snap.primary_put_fortress, -1.0
        best_ce_k, best_ce_val = snap.primary_call_fortress, -1.0
        pain_raw_pairs: List[Tuple[float, float, float]] = []
        pain_seller_pairs: List[Tuple[float, float, float]] = []
        atm_straddle = 0.0
        strike_meta: Dict[str, Dict[str, Any]] = {}

        for row in snap.strike_rows:
            cell = row.by_tier.get(cur_exp) if cur_exp else None
            if cell:
                pe_val = float(cell.get("pe_oi", 0) or 0)
                ce_val = float(cell.get("ce_oi", 0) or 0)
                if pe_val > best_pe_val:
                    best_pe_val = pe_val
                    best_pe_k = row.strike
                if ce_val > best_ce_val:
                    best_ce_val = ce_val
                    best_ce_k = row.strike
                pain_raw_pairs.append((row.strike, ce_val, pe_val))
                ce_pur = float(cell.get("ce_purity", row.ce_seller_purity) or 0.0)
                pe_pur = float(cell.get("pe_purity", row.pe_seller_purity) or 0.0)
                pain_seller_pairs.append((row.strike, ce_val * ce_pur, pe_val * pe_pur))
                if abs(row.strike - snap.atm_strike) < 1e-6:
                    atm_straddle = float(cell.get("ce_ltp", 0.0) or 0.0) + float(cell.get("pe_ltp", 0.0) or 0.0)

                k_key = str(int(row.strike)) if float(row.strike).is_integer() else str(row.strike)
                strike_meta[k_key] = {
                    "ce_state": str(cell.get("ce_state", row.ce_state)),
                    "pe_state": str(cell.get("pe_state", row.pe_state)),
                    "ce_purity": ce_pur,
                    "pe_purity": pe_pur,
                    "ce_seated_cr": float(cell.get("ce_seated_cr", row.ce_seated_cr)),
                    "pe_seated_cr": float(cell.get("pe_seated_cr", row.pe_seated_cr)),
                    "fund_role": row.fund_role,
                }

        max_pain_raw = (
            self.matrix_engine._calculate_max_pain(pain_raw_pairs)
            if pain_raw_pairs
            else snap.max_pain_raw
        )
        max_pain_seller = (
            self.matrix_engine._calculate_max_pain(pain_seller_pairs)
            if pain_seller_pairs
            else snap.max_pain_seller or snap.max_pain_strike
        )
        levels = {
            "spot_price": snap.spot_price,
            "atm_strike": snap.atm_strike,
            "primary_put_fortress": best_pe_k,
            "primary_call_fortress": best_ce_k,
            "seated_range_low": snap.seated_range_low,
            "seated_range_high": snap.seated_range_high,
            "max_pain_strike": max_pain_seller,
            "max_pain_raw": max_pain_raw,
            "max_pain_seller": max_pain_seller,
            "atm_straddle": round(atm_straddle, 2),
            "expected_high": round(snap.spot_price + atm_straddle, 2) if atm_straddle > 0 and snap.spot_price > 0 else 0.0,
            "expected_low": round(snap.spot_price - atm_straddle, 2) if atm_straddle > 0 and snap.spot_price > 0 else 0.0,
            "regime_verdict": snap.regime_verdict,
        }
        return levels, strike_meta

    def build_live_chart_patch(
        self, snap: OITimeMachineSnapshot, *, interval: str = "3m"
    ) -> Dict[str, Any]:
        """Build a compact incremental patch for the active candle bucket after Scan Live."""
        ivl = str(interval or "3m").strip()
        step = {"1m": 60, "3m": 180, "5m": 300}.get(ivl, 180)
        ts_sec = _to_epoch_sec(snap.timestamp)
        bucket_ts = (ts_sec // step) * step
        cur_exp = (
            snap.expiries[0].expiry
            if snap.expiries
            else (self.expiry_slots[0].expiry if self.expiry_slots else "")
        )
        health = snap.data_health or self.latest_data_health or {
            "status": "OK",
            "source": "LIVE",
            "persisted": True,
            "summary": "Live scan OK",
            "issues": [],
            "stats": {},
        }
        if not health.get("persisted", True):
            return {
                "interval": ivl,
                "current_expiry": cur_exp,
                "bucket_ts": bucket_ts,
                "rejected": True,
                "data_health": health,
                "backfill_status": self.get_backfill_status(),
            }
        spot_levels, _ = self._compute_current_expiry_levels(snap, cur_exp)

        if self.db is not None and not self._is_hybrid_active():
            candles = self.db.get_spot_candles(self.config.underlying, ivl, limit=2)
        else:
            candles = self.memory.get_chart_bundle(
                self.config.underlying, expiry=cur_exp, interval=ivl, bars_limit=2
            )["candles"]
        candle_row = next((c for c in candles if c["ts"] == bucket_ts), None)
        if candle_row is None:
            dt_ist = snap.timestamp.astimezone(IST) if snap.timestamp.tzinfo else snap.timestamp.replace(tzinfo=IST)
            candle_row = {
                "ts": bucket_ts,
                "trading_date": dt_ist.strftime("%Y-%m-%d"),
                "iso": dt_ist.isoformat(),
                "label": dt_ist.strftime("%d-%b %H:%M"),
                "time_only": dt_ist.strftime("%H:%M"),
                "open": snap.spot_price,
                "high": snap.spot_price,
                "low": snap.spot_price,
                "close": snap.spot_price,
                "volume": 0,
            }

        strikes_map: Dict[str, Dict[str, Any]] = {}
        strikes_list: List[float] = []
        tot_ce = 0
        tot_pe = 0
        tot_ce_chg = 0
        tot_pe_chg = 0
        tot_bar_ce = 0
        tot_bar_pe = 0

        for row in snap.strike_rows:
            cell = row.by_tier.get(cur_exp) if cur_exp else None
            if not cell:
                continue
            k = row.strike
            strikes_list.append(k)
            k_key = str(int(k)) if float(k).is_integer() else str(k)
            ce_oi = int(cell.get("ce_oi", 0) or 0)
            pe_oi = int(cell.get("pe_oi", 0) or 0)
            ce_node = self.matrix_engine.state_machine.get_node(cur_exp, k, "CE")
            pe_node = self.matrix_engine.state_machine.get_node(cur_exp, k, "PE")
            ce_chg = int(round(ce_node.session_delta_oi)) if ce_node else 0
            pe_chg = int(round(pe_node.session_delta_oi)) if pe_node else 0
            ce_bar = int(round(cell.get("ce_delta_oi", 0) or 0))
            pe_bar = int(round(cell.get("pe_delta_oi", 0) or 0))

            tot_ce += ce_oi
            tot_pe += pe_oi
            tot_ce_chg += ce_chg
            tot_pe_chg += pe_chg
            tot_bar_ce += ce_bar
            tot_bar_pe += pe_bar

            strikes_map[k_key] = {
                "ce_oi": ce_oi,
                "pe_oi": pe_oi,
                "ce_chg": ce_chg,
                "pe_chg": pe_chg,
                "ce_bar_doi": ce_bar,
                "pe_bar_doi": pe_bar,
                "seller_ce_oi": round(ce_node.effective_seller_oi, 1) if ce_node else float(ce_oi),
                "seller_pe_oi": round(pe_node.effective_seller_oi, 1) if pe_node else float(pe_oi),
                "ce_ltp": float(cell.get("ce_ltp", 0.0) or 0.0),
                "pe_ltp": float(cell.get("pe_ltp", 0.0) or 0.0),
            }

        candle_row.update(
            {
                "total_ce_oi": tot_ce,
                "total_pe_oi": tot_pe,
                "ce_chg_total": tot_ce_chg,
                "pe_chg_total": tot_pe_chg,
                "candle_ce_doi": tot_bar_ce,
                "candle_pe_doi": tot_bar_pe,
                "net_candle_doi": tot_bar_pe - tot_bar_ce,
                "has_oi": bool(strikes_map),
            }
        )
        return {
            "interval": ivl,
            "current_expiry": cur_exp,
            "bucket_ts": bucket_ts,
            "candle": candle_row,
            "strikes": sorted(strikes_list),
            "spot_levels": spot_levels,
            "ladder_bucket": {
                "ts": bucket_ts,
                "label": candle_row["label"],
                "spot_price": snap.spot_price,
                "atm_strike": snap.atm_strike,
                "total_ce_oi": tot_ce,
                "total_pe_oi": tot_pe,
                "ce_chg_total": tot_ce_chg,
                "pe_chg_total": tot_pe_chg,
                "candle_ce_doi": tot_bar_ce,
                "candle_pe_doi": tot_bar_pe,
                "strikes": strikes_map,
            },
            "rejected": False,
            "data_health": health,
            "backfill_status": self.get_backfill_status(),
        }

    def get_live_chart_payload(
        self,
        *,
        interval: str = "3m",
        expiry_tier: str = "CURRENT",
        target_expiry: Optional[str] = None,
        action: str = "ensure_live",
        before_ts: Optional[int] = None,
        bars_limit: int = 800,
        refresh_spot: bool = False,
        now_ist: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Return `1m` or `3m` Spot OHLC candles + every-strike Total OI & Change OI
        for the selected expiry (`target_expiry` or nearest active).
        In zero-DB mode (`enable_db=False`), reads/syncs incrementally from
        `InMemoryTimeMachineStore` and supports `action='scroll_left'` lazy loading.
        """
        ivl = str(interval or "3m").strip()
        tier = (expiry_tier or "CURRENT").strip().upper()

        self._ensure_universe_fresh()

        slot = self._resolve_target_slot(target_expiry or (tier if tier not in ("CURRENT", "ALL") else None))
        resolved_exp = slot.expiry if slot is not None else ""
        prepended_count = 0
        rate_limited = False
        storage_info: Dict[str, Any] = {
            "mode": "HYBRID" if self._is_hybrid_active() else ("DB" if self.db is not None else "MEMORY"),
            "source": "DB" if self.db is not None else "RAM",
            "db_enabled": self.db is not None,
            "db_persisted": self.db is not None,
            "db_bars_loaded": 0,
            "db_rows_written": 0,
            "db_oi_bars": 0,
            "ram_oi_bars": 0,
            "cached_days": [],
        }

        use_hybrid_pipeline = self.db is None or (
            self._is_hybrid_active() and not (tier == "ALL" and not target_expiry)
        )
        if not use_hybrid_pipeline and self.db is not None:
            self.ensure_spot_candles(ivl, force_refresh=refresh_spot)
            db_target_exp = None if (tier == "ALL" and not target_expiry) else (resolved_exp or None)
            bundle = self.db.get_chart_bundle(
                self.config.underlying,
                interval=ivl,
                expiry_tier=tier,
                target_expiry=db_target_exp,
                bars_limit=bars_limit,
                churn_neutral_ratio=self.config.churn_neutral_ratio,
                churn_penalty_slope=self.config.churn_penalty_slope,
            )
            bundle.setdefault("coverage", {"has_data": bool(bundle["ladder_by_ts"]), "exhausted_left": False})
            storage_info["db_oi_bars"] = len(bundle["ladder_by_ts"])
        else:
            sync_info = self.sync_memory_window(
                interval=ivl,
                target_expiry=resolved_exp,
                action=action,
                before_ts=before_ts,
                force_refresh=False,
                now_ist=now_ist,
            )
            prepended_count = int(sync_info.get("prepended_count") or 0)
            rate_limited = bool(sync_info.get("rate_limited"))
            bundle = self.memory.get_chart_bundle(
                self.config.underlying,
                expiry=resolved_exp,
                interval=ivl,
                bars_limit=bars_limit,
                churn_neutral_ratio=self.config.churn_neutral_ratio,
                churn_penalty_slope=self.config.churn_penalty_slope,
            )
            storage_info.update(
                {
                    "source": sync_info.get("source", "RAM"),
                    "db_bars_loaded": int(sync_info.get("db_bars_loaded") or 0),
                    "db_rows_written": int(sync_info.get("db_rows_written") or 0),
                    "db_oi_bars": int(sync_info.get("db_oi_bars") or 0),
                    "ram_oi_bars": len(bundle["ladder_by_ts"]),
                    "cached_days": list(sync_info.get("cached_days") or []),
                }
            )

        snap = self._snapshots_by_expiry.get(resolved_exp) if resolved_exp else self.latest_snapshot
        if snap is None:
            snap = self.latest_snapshot
        cur_exp = resolved_exp or bundle.get("current_expiry") or (snap.expiries[0].expiry if snap and snap.expiries else "")
        strike_meta: Dict[str, Dict[str, Any]] = {}
        spot_levels: Dict[str, Any] = {
            "spot_price": 0.0,
            "atm_strike": 0.0,
            "primary_put_fortress": 0.0,
            "primary_call_fortress": 0.0,
            "seated_range_low": 0.0,
            "seated_range_high": 0.0,
            "max_pain_strike": 0.0,
            "atm_straddle": 0.0,
            "expected_high": 0.0,
            "expected_low": 0.0,
            "regime_verdict": "",
        }
        expiries_meta: List[Dict[str, Any]] = [e.to_dict() for e in self.expiry_slots] if self.expiry_slots else (
            [e.to_dict() for e in snap.expiries] if snap is not None else []
        )
        if snap is not None:
            spot_levels, strike_meta = self._compute_current_expiry_levels(snap, cur_exp)

        if not bundle["strikes"] and snap is not None:
            bundle["strikes"] = sorted([r.strike for r in snap.strike_rows])

        bundle.update(
            {
                "underlying": self.config.underlying,
                "exchange": self.config.exchange,
                "underlying_exchange": self.config.underlying_exchange,
                "current_expiry": cur_exp,
                "spot_levels": spot_levels,
                "expiries": expiries_meta,
                "available_expiries": expiries_meta,
                "strike_meta": strike_meta,
                "backfill_status": self.get_backfill_status(),
                "prepended_count": prepended_count,
                "rate_limited": rate_limited,
                "storage": storage_info,
            }
        )
        bundle["data_health"] = validate_chart_bundle_data(
            underlying=self.config.underlying,
            bundle=bundle,
            snapshot_health=self.latest_data_health,
            now_ist=now_ist,
            exchange=self.config.exchange,
            storage_mode=storage_info["mode"],
        )
        return bundle
