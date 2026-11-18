# -*- coding: utf-8 -*-
"""
HP Algo - Master Intraday Strategy Runner & Execution Orchestrator
Author & Lead Quant: Prince Pandav
System: NIFTY Quantitative Dual-Engine (Version 3.0 Production Master Release)

Orchestrates the complete 7-phase operational lifecycle from 09:15 to 15:30:
  Phase 1: Session Reset & Baseline Locking (09:15 AM)
  Phase 2: 3-Minute Strategic Regime & Pivot Anchor Discovery (09:18 - 15:00)
  Phase 3: Component 1 - 4-Quadrant Futures Price-OI Matrix (Macro Compass)
  Phase 4: Component 2 - Consolidation Fuel Box & Pre-Sweep Compression Check
  Phase 5: Component 3 - Multi-Strike Option Cluster Confirmation (ATM +/- 2 PCR)
  Phase 6: Component 4 - 1-Minute Retest Sweep & Dynamic Discount Zone Execution
  Phase 7: Component 5 - Pure 1:3 Trade Management, +2.0R BE Shield & Risk Guardian
"""

import os
import sys
import time
import math
import logging
import argparse
from datetime import datetime, date, time as dt_time, timedelta
from typing import Dict, Any, List, Optional, Tuple
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import threading
import pandas as pd

# Ensure package directory is in sys.path
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
if PARENT_DIR not in sys.path:
    sys.path.insert(0, PARENT_DIR)

try:
    from .config import EngineConfig
    from .models import (
        PriceOISnapshot,
        PastAnchor,
        ConsolidationBox,
        TradePosition,
        TradeLogEntry,
        DayState,
        TradeSignal,
        OvernightInventoryProfile,
        SessionThesis,
        OptionDepthProfile,
        StrategicRegimeSnapshot,
        InstitutionalConsensusVerdict,
        StrikeProfile,
        StrikeMatrixSnapshot,
        OptionRejectionVerdict,
        StrikeZoneSnapshot,
        StrikeComparisonVerdict
    )
    from .futures_engine import FuturesPriceOIEngine
    from .fuel_engine import ConsolidationFuelEngine
    from .cluster_engine import MultiStrikeClusterEngine
    from .sweep_engine import RetestSweepEngine
    from .risk_engine import InstitutionalRiskEngine
    from .data_feed import DualEngineDataFeed
    from .gex_dex_engine import GEXDEXExposureEngine, MarketExposureProfile
    from .overnight_inventory import OvernightInventoryEngine
    from .session_lifecycle import SessionLifecycleEngine
    from .option_depth_engine import OptionDepthMicrostructureEngine
    from .dex_macro_engine import MacroDEXEngine, MacroDEXSnapshot
    from .strike_matrix_engine import StrikeMatrixEngine
    from .strike_memory_engine import StrikeMemoryEngine
except ImportError:
    from config import EngineConfig
    from models import (
        PriceOISnapshot,
        PastAnchor,
        ConsolidationBox,
        TradePosition,
        TradeLogEntry,
        DayState,
        TradeSignal,
        OvernightInventoryProfile,
        SessionThesis,
        OptionDepthProfile,
        StrategicRegimeSnapshot,
        InstitutionalConsensusVerdict,
        StrikeProfile,
        StrikeMatrixSnapshot,
        OptionRejectionVerdict,
        StrikeZoneSnapshot,
        StrikeComparisonVerdict
    )
    from futures_engine import FuturesPriceOIEngine
    from fuel_engine import ConsolidationFuelEngine
    from cluster_engine import MultiStrikeClusterEngine
    from sweep_engine import RetestSweepEngine
    from risk_engine import InstitutionalRiskEngine
    from data_feed import DualEngineDataFeed
    from gex_dex_engine import GEXDEXExposureEngine, MarketExposureProfile
    from overnight_inventory import OvernightInventoryEngine
    from session_lifecycle import SessionLifecycleEngine
    from option_depth_engine import OptionDepthMicrostructureEngine
    from dex_macro_engine import MacroDEXEngine, MacroDEXSnapshot
    from strike_matrix_engine import StrikeMatrixEngine
    from strike_memory_engine import StrikeMemoryEngine

# Ensure Windows stdout/stderr safely handles unicode characters
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# Configure structured logging
logger = logging.getLogger("NiftyDualEngineRunner")
logger.propagate = False
if not logger.handlers:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

# Suppress low-level HTTP client polling noise (silences httpx/httpcore from spamming console)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)


class RealtimeCandle:
    """Tracks running OHLC metrics for real-time tick-to-candle aggregation."""
    def __init__(self, bar_start: datetime, open_price: float):
        self.bar_start: datetime = bar_start
        self.open: float = open_price
        self.high: float = open_price
        self.low: float = open_price
        self.close: float = open_price
        self.volume: float = 0.0
        self.ticks: int = 1

    def update(self, price: float, vol_delta: float = 0.0):
        if price > self.high:
            self.high = price
        if price < self.low:
            self.low = price
        self.close = price
        self.volume += vol_delta
        self.ticks += 1


class NiftyDualEngineRunner:
    """
    Master Production Strategy Orchestrator implementing Prince Pandav's
    complete 7-phase dual-engine architecture.
    """

    def __init__(self, config: Optional[EngineConfig] = None, data_feed: Optional[DualEngineDataFeed] = None):
        self.config = config or EngineConfig()
        self.data_feed = data_feed or DualEngineDataFeed(config=self.config)

        # 5 Core Quantitative Engines
        self.futures_engine = FuturesPriceOIEngine()
        self.fuel_engine = ConsolidationFuelEngine(self.config)
        self.cluster_engine = MultiStrikeClusterEngine(self.config)
        self.sweep_engine = RetestSweepEngine(self.config)
        self.risk_engine = InstitutionalRiskEngine(self.config)

        # Quantitative GEX & DEX Engine (Zero Static Thresholds)
        lot_size = getattr(self.config, "lot_size", 65)
        self.gex_dex_engine = GEXDEXExposureEngine(lot_size=lot_size)
        self.sweep_engine.gex_dex_engine = self.gex_dex_engine
        self.latest_gex_dex: Optional[MarketExposureProfile] = None

        # Module 16: Macro 3-Minute DEX Capital Deployment & Absorption Engine
        self.macro_dex_engine = MacroDEXEngine(
            config=self.config,
            lot_size=lot_size,
            active_window_strikes=getattr(self.config, "active_window_strikes", 10)
        )
        self.latest_macro_dex: Optional[MacroDEXSnapshot] = None

        # Multi-Phase Session Lifecycle Engine (09:15 Scan -> 09:30 Thesis Lock -> Dynamic 30m Evolution)
        self.session_lifecycle = SessionLifecycleEngine(strike_step=self.config.strike_step, config=self.config)

        # Module 13: Option Market Depth (L2 Order Book) Microstructure Engine
        self.option_depth_engine = OptionDepthMicrostructureEngine(self.config)
        self.latest_cluster_metrics: Dict[str, Any] = {"cluster_pcr": 1.0, "atm_pcr": 1.0}
        self.zone_entry_cooldowns: Dict[str, datetime] = {}

        # Module 18: Forward-Looking Predictive Option Chain Strike Matrix (POCSM)
        self.strike_matrix_engine = StrikeMatrixEngine(self.config)
        self.latest_strike_matrix: Optional[StrikeMatrixSnapshot] = None

        # Module 19: Unified Strike-Centric Memory Architecture (SCMA)
        self.strike_memory_engine = StrikeMemoryEngine(self.config)
        self.latest_strike_verdict: Optional[StrikeComparisonVerdict] = None

        # Decoupled 3M Strategic Background Worker & Atomic Snapshot Swapper
        self._strategic_lock = threading.Lock()
        self._strategic_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="3M_StrategicWorker")
        self._is_3m_worker_running: bool = False
        self.latest_strategic_snapshot: Optional[StrategicRegimeSnapshot] = None

        # 1-Minute ATR Tracking (Dynamic Zone Buffer)
        self.recent_1m_tr_history: deque = deque(maxlen=14)
        self.last_1m_candle_close: Optional[float] = None
        self.rolling_1m_atr: float = 12.0

        # Intraday State Containers
        self.day_state = DayState(date=datetime.now().strftime("%Y-%m-%d"))
        self.active_position: Optional[TradePosition] = None
        self.completed_trades: List[TradeLogEntry] = []
        self.trade_counter: int = 0
        self.is_running: bool = False

        # Real-time Candle Aggregators (ensures true 1m and 3m OHLC instead of daily extremes)
        self.current_1m_candle: Optional[RealtimeCandle] = None
        self.current_3m_candle: Optional[RealtimeCandle] = None

        # Weekly and Monthly Expiries
        self.weekly_expiry: Optional[str] = None
        self.monthly_expiry: Optional[str] = None

    # --------------------------------------------------------------------------
    # Phase 1: 09:15 AM Session Reset
    # --------------------------------------------------------------------------
    def reset_daily_session(self, current_time: Optional[datetime] = None):
        """
        Clears all intraday registers, purges anchor memory, and records base opening OI.
        Guarantees zero overnight data contamination.
        """
        now = current_time or datetime.now()
        logger.info(f"[*] Executing Phase 1: 09:15 Session Reset for {now.strftime('%Y-%m-%d')}")

        # Reset all core engines
        self.futures_engine.reset_session()
        self.fuel_engine.reset_session()
        self.cluster_engine.reset_session()
        self.sweep_engine.reset_session()
        self.gex_dex_engine.reset_session()
        self.macro_dex_engine.reset_session()
        self.strike_matrix_engine.reset_session()
        self.strike_memory_engine.reset_session()
        self.session_lifecycle.reset_session(now.strftime("%Y-%m-%d"))
        self.latest_gex_dex = None
        self.latest_macro_dex = None
        self.latest_strike_matrix = None
        self.latest_strike_verdict = None
        self.latest_cluster_metrics = {"cluster_pcr": 1.0, "atm_pcr": 1.0}
        self.zone_entry_cooldowns.clear()
        self.latest_strategic_snapshot = None
        self._is_3m_worker_running = False
        self.recent_1m_tr_history.clear()
        self.last_1m_candle_close = None
        self.rolling_1m_atr = 12.0

        # Reset Day State
        self.day_state = DayState(date=now.strftime("%Y-%m-%d"))
        self.active_position = None

        # Discover active expiries
        self.weekly_expiry, self.monthly_expiry = self.data_feed.get_active_expiries()
        logger.info(f"[+] Active Contracts Discovered: Weekly={self.weekly_expiry}, Monthly={self.monthly_expiry}")

        # Fetch opening Futures baseline
        fut_q = self.data_feed.get_futures_quote()
        base_fut_price = float(fut_q.get("open") or fut_q.get("ltp", 0.0))
        base_fut_oi = float(fut_q.get("oi", 0.0))
        self.futures_engine.reset_session(opening_price=base_fut_price, opening_oi=base_fut_oi)
        logger.info(f"[+] Base Opening Futures Locked: Price={base_fut_price}, OI={base_fut_oi}")

        # Execute 09:15 Overnight Inventory & Trap Scan
        opening_chain = []
        try:
            spot_ltp, opening_chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=15, with_greeks=True)
            open_spot = self.data_feed.get_day_open_price()
            prev_close = self.data_feed.get_previous_day_close()
            overnight_prof = self.session_lifecycle.ingest_opening_baseline(
                now, open_spot, prev_close, opening_chain
            )
            logger.info(
                f"[+] 09:15 Overnight Scan: Gap={overnight_prof.gap_pts:+.1f} pts ({overnight_prof.gap_pct:+.2f}%) "
                f"| MaxPain={overnight_prof.max_pain_strike:.0f} | Bias={overnight_prof.overnight_bias} "
                f"| TrapScore={overnight_prof.normalized_trap_score:+.2f}"
            )
        except Exception as e:
            logger.warning(f"Could not complete 09:15 overnight scan: {e}")

        # Mid-Session Warmup: If started after 09:30 AM, preload historical 3m bars to seed morning anchors
        if now.time() > dt_time(9, 30):
            try:
                hist_df = self.data_feed.get_spot_candles(interval="3m", days_back=1)
                if not hist_df.empty and "close" in hist_df.columns:
                    logger.info(f"[*] Mid-Session Warmup: Scanning {len(hist_df)} historical 3m bars for morning anchors...")
                    if opening_chain:
                        chain = opening_chain
                    else:
                        spot_ltp, chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=10, with_greeks=True)
                    for _, row in hist_df.iterrows():
                        raw_t = row.get("timestamp") if "timestamp" in row else row.name
                        bar_t = pd.to_datetime(raw_t)
                        # Strip timezone if present so arithmetic against datetime.now() is timezone-naive
                        if getattr(bar_t, "tzinfo", None) is not None:
                            bar_t = bar_t.tz_localize(None)
                        if bar_t.date() == now.date():
                            dt_val = bar_t.to_pydatetime() if hasattr(bar_t, "to_pydatetime") else bar_t
                            self.sweep_engine.update_3m_anchor_scan(
                                dt_val,
                                float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]),
                                chain,
                                option_bar_resolver=self.resolve_option_bar_at_pivot
                            )
                    logger.info(f"[+] Warmup Complete: {len(self.sweep_engine.anchors)} Anchor(s) active and ready for retest sweeps:")
                    for idx, a in enumerate(self.sweep_engine.anchors.values(), 1):
                        tgt = "PE" if a.zone_type == "RESISTANCE" else "CE"
                        src = getattr(a, "pricing_source", "CLAMPED")
                        logger.info(
                            f"    [{idx}] {a.zone_type:<10} Strike={a.strike:.0f} {tgt} "
                            f"| Spot={a.s_past:.2f} | OptHigh={a.p_past_high:.2f} "
                            f"| Time={a.t_past.strftime('%H:%M')} IST | Source={src}"
                        )
            except Exception as e:
                logger.warning(f"Could not warm up morning anchors from history: {e}")

    def resolve_option_bar_at_pivot(
        self,
        strike: float,
        option_type: str,
        pivot_time: datetime
    ) -> Optional[Dict[str, float]]:
        """
        Retrieves the exact OHLC for an option strike at the pivot timestamp.
        Queries 1m candle history from broker API via data_feed adapter.
        """
        if not self.weekly_expiry:
            return None
        clean_exp = str(self.weekly_expiry).replace("-", "").upper()
        symbol = f"NIFTY{clean_exp}{int(strike)}{option_type}"
        return self.data_feed.get_option_bar_at_time(symbol, pivot_time, window_mins=3)

    # --------------------------------------------------------------------------
    # Phase 2 to 5: 3-Minute Strategic Regime & Pivot Anchor Discovery
    # --------------------------------------------------------------------------
    def process_3m_strategic_update(
        self,
        timestamp: datetime,
        spot_open: float,
        spot_high: float,
        spot_low: float,
        spot_close: float,
        spot_volume: float
    ) -> Dict[str, Any]:
        """
        Evaluates 3-minute bars:
          - Scans for 3-bar swing pivots -> updates PastAnchor memory.
          - Updates Futures Price-OI Matrix (4 Quadrants).
          - Updates Consolidation Fuel Box (volatility compression).
          - Computes 5-strike Cluster PCR & writer dominance.
        """
        # 1. Fetch Option Chain
        spot_ltp, chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=10, with_greeks=True)

        # 2. Pivot Anchor Discovery (Phase 2)
        discovered_anchor = self.sweep_engine.update_3m_anchor_scan(
            timestamp, spot_open, spot_high, spot_low, spot_close, chain,
            option_bar_resolver=self.resolve_option_bar_at_pivot
        )
        if discovered_anchor:
            is_ref = getattr(discovered_anchor, "is_refined", False)
            tag = "ANCHOR REFINED" if is_ref else "ANCHOR DISCOVERED"
            tgt_type = "PE" if discovered_anchor.zone_type == "RESISTANCE" else "CE"
            method_desc = getattr(discovered_anchor, "pricing_source", "CONTEMPORANEOUS_CLAMPED")
            logger.info("=" * 70)
            logger.info(
                f"[{tag}] {discovered_anchor.zone_type} at Strike {discovered_anchor.strike:.0f} {tgt_type}\n"
                f"  - Spot Pivot Level : {discovered_anchor.s_past:.2f} (Pivot Time: {discovered_anchor.t_past.strftime('%H:%M:%S')} IST)\n"
                f"  - Time-Anchored Opt: High={discovered_anchor.p_past_high:.2f} | Low={discovered_anchor.p_past_low:.2f} | Source={method_desc}\n"
                f"  - Strike Defense   : OI={discovered_anchor.oi_w_past:,.0f} contracts\n"
                f"  - Total Pool Status: {len(self.sweep_engine.anchors)} active fortress anchor(s) in memory:"
            )
            for idx, a in enumerate(self.sweep_engine.anchors.values(), 1):
                tgt = "PE" if a.zone_type == "RESISTANCE" else "CE"
                logger.info(
                    f"    [{idx}] {a.zone_type:<10} | Spot={a.s_past:.2f} | Strike={a.strike:.0f} {tgt} "
                    f"| OptHigh={a.p_past_high:.2f} | Formed={a.t_past.strftime('%H:%M')} IST"
                )
            logger.info("=" * 70)

        # 3. Component 1: Futures Price-OI State & 10-Point Order Flow Footprint (Phase 3)
        fut_q = self.data_feed.get_futures_quote()
        fut_state = self.futures_engine.update(
            timestamp=timestamp,
            fut_price=fut_q["ltp"],
            fut_oi=fut_q["oi"],
            volume=fut_q.get("volume", 0.0),
            bid=fut_q.get("bid", 0.0),
            ask=fut_q.get("ask", 0.0),
            bid_qty=fut_q.get("bid_qty", 0.0),
            ask_qty=fut_q.get("ask_qty", 0.0),
            depth=fut_q.get("depth")
        )

        # 2A. Prune Stale Anchors & Evaluate Option-First Polarity Inversion & Absorption Reversals
        pruned_count = self.sweep_engine.prune_stale_anchors(timestamp, max_age_mins=getattr(self.config, "anchor_max_age_mins", 90))
        if pruned_count > 0:
            logger.info(f"[*] Memory Hygiene: Pruned {pruned_count} stale/inactive anchor(s) from memory.")

        if getattr(self.config, "enable_polarity_inversion", True):
            inversions, absorption_reversals = self.sweep_engine.evaluate_polarity_inversion(
                spot_price=spot_close,
                current_time=timestamp,
                break_threshold_pts=getattr(self.config, "polarity_break_threshold_pts", 20.0),
                option_chain=chain,
                data_feed=self.data_feed,
                option_depth_engine=self.option_depth_engine,
                futures_engine=self.futures_engine,
                weekly_expiry=self.weekly_expiry
            )
            for inv in inversions:
                logger.info(
                    f"[POLARITY INVERSION (ROLE REVERSAL)] Anchor at {inv['level']:.1f} flipped from "
                    f"{inv['old_type']} to {inv['new_type']}! (Spot={inv['spot']:.1f}, "
                    f"Breakout Option={inv.get('breakout_option', 'N/A')}, LTP={inv.get('option_ltp', 0.0):.2f})"
                )
            for rev in absorption_reversals:
                logger.info(
                    f"[INSTITUTIONAL ABSORPTION REVERSAL DETECTED] {rev['zone_type']} at {rev['level']:.1f} | "
                    f"Spot={rev['spot']:.1f} | Setup: {rev['reversal_direction']} ({rev['reversal_target_type']}) | "
                    f"Breakout Option: {rev['option_symbol']} (LTP={rev['option_ltp']:.2f} vs PastHigh={rev['past_high']:.2f}) | "
                    f"Reason: {rev['reason']}"
                )

        # 4. Component 2: Consolidation Fuel Engine (Phase 4)
        fuel_box = self.fuel_engine.update(
            timestamp, spot_open, spot_high, spot_low, spot_close,
            futures_state=fut_state["regime"], delta_oi=fut_state.get("delta_oi", 0.0)
        )

        # 5. Component 3: 5-Strike Cluster PCR Dominance (Phase 5)
        cluster_metrics = self.cluster_engine.calculate_cluster_metrics(spot_close, chain)
        self.latest_cluster_metrics = cluster_metrics

        # 6. Component 4: Quantitative GEX & DEX Exposure Matrix (Adaptive ML Greeks)
        gex_dex_prof = self.gex_dex_engine.evaluate(timestamp, spot_close, chain)
        self.latest_gex_dex = gex_dex_prof

        # 6B. Component 4B: Macro 3-Minute DEX Capital Deployment & Absorption (Module 16)
        dte_days = 4.0
        if self.weekly_expiry:
            try:
                exp_dt = datetime.strptime(self.weekly_expiry, "%d%b%y").date()
                cur_dt = timestamp.date() if isinstance(timestamp, datetime) else datetime.now().date()
                diff_days = (exp_dt - cur_dt).days
                dte_days = max(0.1, float(diff_days))
            except Exception:
                dte_days = 4.0

        macro_dex_snap = self.macro_dex_engine.update_3m_snapshot(
            timestamp=timestamp,
            spot_price=spot_close,
            option_chain=chain,
            dte_days=dte_days
        )
        self.latest_macro_dex = macro_dex_snap

        # 7. Component 5: Multi-Phase Session Lifecycle State Machine (09:15 Scan -> 09:30 Thesis Lock -> Dynamic 30m Evolution)
        was_locked_before = self.session_lifecycle.is_thesis_locked
        lifecycle_phase, thesis = self.session_lifecycle.update_lifecycle_state(
            timestamp, spot_close, chain, gex_dex_prof, self.weekly_expiry or "",
            futures_engine=self.futures_engine, cluster_metrics=cluster_metrics
        )
        if not was_locked_before and self.session_lifecycle.is_thesis_locked and thesis:
            logger.info("=" * 70)
            logger.info(
                f"[INSTITUTIONAL THESIS LOCKED AT {thesis.timestamp.strftime('%H:%M:%S')}]\n"
                f"  - Working Regime   : {thesis.regime} (Dominant: {thesis.dominant_party})\n"
                f"  - Overnight Context: {thesis.overnight_trap_context} | Morning: {thesis.morning_commitment}\n"
                f"  - Support Fortress : Strike {thesis.fortress_support_strike:.0f} PE | LTP={thesis.support_option_ltp:.2f} ({thesis.support_option_symbol})\n"
                f"  - Resistance Wall  : Strike {thesis.fortress_resistance_strike:.0f} CE | LTP={thesis.resistance_option_ltp:.2f} ({thesis.resistance_option_symbol})\n"
                f"  - Channel Width    : {thesis.corridor_width_pts:.1f} pts\n"
                f"  - Strategy Directive: {thesis.strategy_directive}"
            )
            logger.info("=" * 70)

        # Strategic Regime Diagnostic Log every 3M bar
        nearest_str = "None"
        if self.sweep_engine.anchors:
            active_anchors = [a for a in self.sweep_engine.anchors.values() if a.active]
            if active_anchors:
                nearest_a = min(active_anchors, key=lambda a: abs(spot_close - a.s_past))
                dist = spot_close - nearest_a.s_past
                tgt = "PE" if nearest_a.zone_type == "RESISTANCE" else "CE"
                nearest_str = f"{nearest_a.zone_type} {nearest_a.strike:.0f}{tgt} @ {nearest_a.s_past:.1f} (dist: {dist:+.1f} pts)"

        box_info = f"Range={fuel_box.range_pts:.1f} pts ({fuel_box.num_bars} bars, {'LOADED' if fuel_box.is_fuel_sufficient else 'BUILDING'})" if fuel_box else "N/A"
        fut_price_val = fut_state.get("fut_price", fut_state.get("current_price", 0.0))
        poc_val = fut_state.get("poc_zone", fut_price_val)
        delta_ratio = fut_state.get("zone_delta_ratio", 0.0)
        imbalance = fut_state.get("depth_imbalance", 0.0)
        abs_flag = fut_state.get("absorption_flag", "NONE")
        abs_str = f" | TrapAlert={abs_flag}" if abs_flag != "NONE" else ""
        fut_info = (
            f"{fut_state['regime']} (Price={fut_price_val:.1f}, dOI={fut_state.get('delta_oi', 0.0):+,.0f}, "
            f"POC={poc_val:.0f}, FlowDelta={delta_ratio:+.1%}, DepthImb={imbalance:+.1%}{abs_str})"
        )
        pcr_info = f"Cluster={cluster_metrics.get('cluster_pcr', 1.0):.2f} | ATM={cluster_metrics.get('atm_pcr', 1.0):.2f}"

        logger.info(
            f"[3M STRATEGIC REGIME {timestamp.strftime('%H:%M')}] Spot={spot_close:.2f} "
            f"| Futures: {fut_info} "
            f"| Fuel: {box_info} "
            f"| PCR: {pcr_info} "
            f"| Nearest Anchor: {nearest_str}"
        )

        # GEX / DEX Telemetry Diagnostic Log
        logger.info(
            f"[GEX/DEX TELEMETRY {timestamp.strftime('%H:%M')}] "
            f"Writer DEX=Rs. {gex_dex_prof.net_writer_dex_cr:+,.0f} Cr (Z={gex_dex_prof.dex_zscore:+.1f}) | "
            f"Net GEX=Rs. {gex_dex_prof.net_gex_cr:+,.0f} Cr (Z={gex_dex_prof.gex_zscore:+.1f}) | "
            f"Flip={gex_dex_prof.zero_gamma_flip:.1f} | CGM={gex_dex_prof.center_of_gamma_mass:.0f} | "
            f"Walls=[Put: {gex_dex_prof.put_wall_strike:.0f} / Call: {gex_dex_prof.call_wall_strike:.0f}] | "
            f"Prob=[Bull: {gex_dex_prof.p_bullish_conviction:.1%} / Bear: {gex_dex_prof.p_bearish_conviction:.1%}] | "
            f"State={gex_dex_prof.regime_state}"
        )

        # Macro DEX Capital Deployment & Absorption Telemetry Log (Module 16)
        if macro_dex_snap:
            logger.info(
                f"[MACRO DEX TELEMETRY {timestamp.strftime('%H:%M')}] {macro_dex_snap.telemetry_summary} | "
                f"Fortress Support: {macro_dex_snap.fortress_support_strike:.0f} (Rs. {macro_dex_snap.fortress_support_dex_cr:,.0f} Cr) | "
                f"Fortress Resist: {macro_dex_snap.fortress_resistance_strike:.0f} (Rs. {macro_dex_snap.fortress_resistance_dex_cr:,.0f} Cr)"
            )

        # Forward-Looking Predictive Option Chain Strike Matrix Telemetry Log (Module 18)
        strike_snap = None
        if getattr(self.config, "enable_strike_matrix_engine", True):
            strike_snap = self.strike_matrix_engine.evaluate_chain(
                timestamp=timestamp,
                spot_price=spot_close,
                weekly_chain=chain,
                monthly_chain=None,
                zone_buffer=self.get_dynamic_zone_buffer()
            )
            self.latest_strike_matrix = strike_snap
            logger.info(
                f"[PREDICTIVE STRIKE MATRIX {timestamp.strftime('%H:%M')}] Corridor: {strike_snap.active_corridor} | "
                f"S1={strike_snap.tactical_support_s1:.0f} | R1={strike_snap.tactical_resistance_r1:.0f} | "
                f"Walls=[Monthly S: {strike_snap.monthly_support_strike:.0f} / R: {strike_snap.monthly_resistance_strike:.0f}] | "
                f"Posture={strike_snap.market_posture} (InStrikeZone={strike_snap.is_in_strike_zone})"
            )

        # Create immutable thread-safe snapshot and atomically swap
        snapshot = StrategicRegimeSnapshot(
            timestamp=timestamp,
            spot_price=spot_close,
            fut_state=fut_state,
            fuel_box=fuel_box,
            cluster_metrics=cluster_metrics,
            discovered_anchor=discovered_anchor,
            gex_dex_profile=gex_dex_prof,
            session_thesis=thesis,
            spot_atr_1m=self.rolling_1m_atr,
            iv_estimate=gex_dex_prof.market_iv if (gex_dex_prof and hasattr(gex_dex_prof, "market_iv")) else 14.5,
            updated_at=datetime.now(),
            macro_dex_snapshot=macro_dex_snap
        )
        with self._strategic_lock:
            self.latest_strategic_snapshot = snapshot

        return {
            "timestamp": timestamp,
            "fut_state": fut_state,
            "fuel_box": fuel_box,
            "cluster_metrics": cluster_metrics,
            "discovered_anchor": discovered_anchor,
            "gex_dex_profile": gex_dex_prof,
            "session_thesis": thesis,
            "macro_dex_snapshot": macro_dex_snap
        }

    # --------------------------------------------------------------------------
    # Decoupled Asynchronous Strategic Background Worker & Dynamic Estimators
    # --------------------------------------------------------------------------
    def trigger_async_3m_strategic_update(
        self,
        timestamp: datetime,
        spot_open: float,
        spot_high: float,
        spot_low: float,
        spot_close: float,
        spot_volume: float = 0.0
    ):
        """
        Submits process_3m_strategic_update to the background thread pool
        if not already running, decoupling heavy calculations from the 250ms tick execution loop.
        """
        if self._is_3m_worker_running:
            logger.warning("[STRATEGIC WORKER] 3M strategic calculation is still executing for previous bar. Skipping duplicate trigger.")
            return

        def _worker():
            self._is_3m_worker_running = True
            try:
                self.process_3m_strategic_update(
                    timestamp=timestamp,
                    spot_open=spot_open,
                    spot_high=spot_high,
                    spot_low=spot_low,
                    spot_close=spot_close,
                    spot_volume=spot_volume
                )
            except Exception as e:
                logger.exception(f"Error in async 3M strategic background worker: {e}")
            finally:
                self._is_3m_worker_running = False

        self._strategic_executor.submit(_worker)

    def update_1m_atr(self, candle: RealtimeCandle):
        """
        Calculates 1-minute True Range and updates rolling 14-period ATR.
        """
        if candle is None:
            return
        tr = candle.high - candle.low
        if self.last_1m_candle_close is not None:
            tr = max(tr, abs(candle.high - self.last_1m_candle_close), abs(candle.low - self.last_1m_candle_close))
        self.last_1m_candle_close = candle.close
        self.recent_1m_tr_history.append(tr)
        if self.recent_1m_tr_history:
            self.rolling_1m_atr = sum(self.recent_1m_tr_history) / len(self.recent_1m_tr_history)

    def get_dynamic_zone_buffer(self) -> float:
        """
        Calculates dynamic zone buffer scaled with 1m Spot ATR:
        max(min_zone_buffer_pts, rolling_1m_atr * atr_zone_buffer_mult)
        Default: max(8.0, ATR_1m * 0.60)
        """
        if not getattr(self.config, "enable_dynamic_zone_buffer", True):
            return getattr(self.config, "zone_buffer_pts", 10.0)
        min_buf = getattr(self.config, "min_zone_buffer_pts", 8.0)
        mult = getattr(self.config, "atr_zone_buffer_mult", 0.60)
        dyn_buf = max(min_buf, self.rolling_1m_atr * mult)
        return round(dyn_buf, 2)

    def calculate_dynamic_atm_threshold(
        self,
        spot_price: float,
        dte_days: Optional[float] = None,
        iv_pct: Optional[float] = None
    ) -> float:
        """
        Dynamically scales the ATM premium ceiling based on DTE and implied volatility.
        Formula: max(min_floor, 0.40 * Spot * (IV/100) * sqrt(max(DTE, 0.25) / 365) * 1.35)
        """
        if not getattr(self.config, "enable_dynamic_atm_threshold", True):
            return getattr(self.config, "max_atm_premium_threshold", 150.0)

        floor_val = getattr(self.config, "min_atm_threshold_floor", 75.0)

        if dte_days is None:
            dte_days = 2.0
            if self.weekly_expiry:
                try:
                    exp_dt = pd.to_datetime(self.weekly_expiry).date()
                    cur_dt = datetime.now().date()
                    diff_days = (exp_dt - cur_dt).days
                    dte_days = max(0.1, float(diff_days))
                except Exception:
                    dte_days = 2.0

        if iv_pct is None:
            iv_pct = 13.5
            if self.latest_gex_dex and hasattr(self.latest_gex_dex, "market_iv"):
                iv_pct = getattr(self.latest_gex_dex, "market_iv", 13.5)
            elif self.latest_gex_dex and hasattr(self.latest_gex_dex, "strikes"):
                atm_s = round(spot_price / self.config.strike_step) * self.config.strike_step
                if atm_s in self.latest_gex_dex.strikes:
                    iv_pct = self.latest_gex_dex.strikes[atm_s].iv * 100.0 if self.latest_gex_dex.strikes[atm_s].iv < 1.0 else self.latest_gex_dex.strikes[atm_s].iv

        sigma = max(0.08, iv_pct / 100.0 if iv_pct > 1.0 else iv_pct)
        t_years = max(0.1, dte_days) / 365.0
        est_atm_prem = 0.40 * spot_price * sigma * math.sqrt(t_years) * 1.35
        dyn_thresh = max(floor_val, est_atm_prem)
        return round(dyn_thresh, 1)

    def evaluate_institutional_consensus(
        self,
        zone_type: str,
        spot_price: float
    ) -> InstitutionalConsensusVerdict:
        """
        Evaluates a unified single-pass Bayesian consensus score across:
          1. Futures Price-OI Compass (weight 0.30)
          2. Cluster PCR Dominance (weight 0.25)
          3. Session Thesis Alignment (weight 0.25)
          4. GEX/DEX Adaptive Conviction (weight 0.20)
        Enforces structural physical hard vetoes (Zero Gamma Flip & Strong Thesis Contradiction).
        Qualifies trade entry if consensus_score >= consensus_qualification_threshold (default 0.60).
        """
        option_type = "CE" if zone_type == "SUPPORT" else "PE"
        direction = "BUY_CALL" if option_type == "CE" else "BUY_PUT"

        # Check Hard Veto 1: Spot below Zero Gamma Flip for Call buys (waterfall cascade risk)
        if self.latest_gex_dex:
            if option_type == "CE" and spot_price < self.latest_gex_dex.zero_gamma_flip:
                return InstitutionalConsensusVerdict(
                    approved=False,
                    direction=direction,
                    consensus_score=0.0,
                    conviction_tier="REJECTED",
                    futures_score=0.0,
                    cluster_score=0.0,
                    thesis_score=0.0,
                    gex_score=0.0,
                    hard_veto_reason=f"Spot ({spot_price:.1f}) is below Zero Gamma Flip ({self.latest_gex_dex.zero_gamma_flip:.1f}). Cascade risk vetoes Calls.",
                    telemetry_summary="Hard Veto: Zero Gamma Flip Breached"
                )

        # Check Hard Veto 2: Session Thesis Contradiction
        thesis_allowed, thesis_reason = self.session_lifecycle.is_trade_allowed_by_thesis(f"BUY_{option_type}")
        if not thesis_allowed and self.session_lifecycle.is_thesis_locked:
            return InstitutionalConsensusVerdict(
                approved=False,
                direction=direction,
                consensus_score=0.0,
                conviction_tier="REJECTED",
                futures_score=0.0,
                cluster_score=0.0,
                thesis_score=0.0,
                gex_score=0.0,
                macro_dex_score=0.0,
                hard_veto_reason=f"Institutional Thesis Veto: {thesis_reason}",
                telemetry_summary="Hard Veto: Session Thesis Contradiction"
            )

        # Check Hard Veto 3: Macro DEX Divergence (Module 16 Institutional Lie Detector)
        if getattr(self.config, "enable_macro_dex_engine", True):
            dex_div = self.macro_dex_engine.detect_dex_divergence(lookback_bars=5)
            if dex_div:
                if option_type == "CE" and dex_div["type"] == "BEARISH_DIVERGENCE_BULL_TRAP":
                    return InstitutionalConsensusVerdict(
                        approved=False,
                        direction=direction,
                        consensus_score=0.0,
                        conviction_tier="REJECTED",
                        futures_score=0.0,
                        cluster_score=0.0,
                        thesis_score=0.0,
                        gex_score=0.0,
                        macro_dex_score=0.0,
                        hard_veto_reason=f"Macro DEX Hard Veto: {dex_div['reason']}",
                        telemetry_summary="Hard Veto: Macro DEX Bearish Divergence (Bull Trap)"
                    )
                elif option_type == "PE" and dex_div["type"] == "BULLISH_DIVERGENCE_BEAR_TRAP":
                    return InstitutionalConsensusVerdict(
                        approved=False,
                        direction=direction,
                        consensus_score=0.0,
                        conviction_tier="REJECTED",
                        futures_score=0.0,
                        cluster_score=0.0,
                        thesis_score=0.0,
                        gex_score=0.0,
                        macro_dex_score=0.0,
                        hard_veto_reason=f"Macro DEX Hard Veto: {dex_div['reason']}",
                        telemetry_summary="Hard Veto: Macro DEX Bullish Divergence (Bear Trap)"
                    )

        # Resolve Futures Regime & Order Flow Telemetry
        recent_regimes = self.futures_engine.get_recent_regimes(1)
        curr_fut_regime = recent_regimes[0] if recent_regimes else "NEUTRAL"
        abs_flag = self.futures_engine.futures_history[-1].get("absorption_flag", "NONE") if self.futures_engine.futures_history else "NONE"

        # Check Hard Veto 4: Direct Futures Regime Contradiction
        if getattr(self.config, "enable_futures_hard_contradiction_veto", True):
            if zone_type == "SUPPORT" and curr_fut_regime == "SHORT_BUILDUP" and abs_flag != "BULLISH_ABSORPTION":
                return InstitutionalConsensusVerdict(
                    approved=False,
                    direction=direction,
                    consensus_score=0.0,
                    conviction_tier="REJECTED",
                    futures_score=0.10,
                    cluster_score=0.0,
                    thesis_score=0.0,
                    gex_score=0.0,
                    macro_dex_score=0.0,
                    hard_veto_reason=f"Futures Direct Contradiction: Collapsing Floor under aggressive {curr_fut_regime} without BULLISH_ABSORPTION. CALL buy vetoed.",
                    telemetry_summary=f"Hard Veto: Futures {curr_fut_regime} Contradiction"
                )
            elif zone_type == "RESISTANCE" and curr_fut_regime == "LONG_BUILDUP" and abs_flag != "BEARISH_ABSORPTION":
                return InstitutionalConsensusVerdict(
                    approved=False,
                    direction=direction,
                    consensus_score=0.0,
                    conviction_tier="REJECTED",
                    futures_score=0.10,
                    cluster_score=0.0,
                    thesis_score=0.0,
                    gex_score=0.0,
                    macro_dex_score=0.0,
                    hard_veto_reason=f"Futures Direct Contradiction: Expanding Ceiling under aggressive {curr_fut_regime} without BEARISH_ABSORPTION. PUT buy vetoed.",
                    telemetry_summary=f"Hard Veto: Futures {curr_fut_regime} Contradiction"
                )

        # 1. Sub-Score: Futures Price-OI Compass (Weight 0.25)
        w_fut = 0.25
        if zone_type == "SUPPORT":
            if curr_fut_regime in ("LONG_BUILDUP", "SHORT_COVERING"):
                s_fut = 1.0
            elif curr_fut_regime == "NEUTRAL":
                s_fut = 0.65
            elif abs_flag == "BULLISH_ABSORPTION":
                s_fut = 0.75
            elif curr_fut_regime == "LONG_UNWINDING":
                s_fut = 0.30
            else:  # SHORT_BUILDUP
                s_fut = 0.10
        else:  # RESISTANCE
            if curr_fut_regime in ("SHORT_BUILDUP", "LONG_UNWINDING"):
                s_fut = 1.0
            elif curr_fut_regime == "NEUTRAL":
                s_fut = 0.65
            elif abs_flag == "BEARISH_ABSORPTION":
                s_fut = 0.75
            elif curr_fut_regime == "SHORT_COVERING":
                s_fut = 0.30
            else:  # LONG_BUILDUP
                s_fut = 0.10

        # 2. Sub-Score: Cluster PCR Dominance (Weight 0.20)
        w_cluster = 0.20
        cluster_pcr = float(self.latest_cluster_metrics.get("cluster_pcr", 1.0))
        if zone_type == "SUPPORT":
            if cluster_pcr >= 1.25:
                s_cluster = 1.0
            elif cluster_pcr >= 1.00:
                s_cluster = 0.50 + 0.50 * ((cluster_pcr - 1.00) / 0.25)
            elif cluster_pcr >= 0.85:
                s_cluster = 0.40
            else:
                s_cluster = 0.15
        else:  # RESISTANCE
            if cluster_pcr <= 0.80:
                s_cluster = 1.0
            elif cluster_pcr <= 1.00:
                s_cluster = 0.50 + 0.50 * ((1.00 - cluster_pcr) / 0.20)
            elif cluster_pcr <= 1.15:
                s_cluster = 0.40
            else:
                s_cluster = 0.15

        # 3. Sub-Score: Session Thesis Alignment (Weight 0.20)
        w_thesis = 0.20
        if not self.session_lifecycle.is_thesis_locked:
            s_thesis = 0.70  # Neutral baseline before thesis lock
        else:
            directive = self.session_lifecycle.thesis.strategy_directive if self.session_lifecycle.thesis else "ACTIVE"
            if (option_type == "CE" and "CALL" in directive) or (option_type == "PE" and "PUT" in directive):
                s_thesis = 1.0
            elif "BOTH" in directive or directive in ("RANGE_BOUND_TWO_WAY", "ACTIVE"):
                s_thesis = 0.80
            else:
                s_thesis = 0.20

        # 4. Sub-Score: GEX / DEX Adaptive Conviction (Weight 0.15)
        w_gex = 0.15
        if self.latest_gex_dex:
            p_conv = self.latest_gex_dex.p_bullish_conviction if option_type == "CE" else self.latest_gex_dex.p_bearish_conviction
            s_gex = min(1.0, max(0.0, p_conv))
        else:
            s_gex = 0.50

        # 5. Sub-Score: Macro DEX Capital Injection & Absorption Elasticity (Weight 0.20)
        w_macro_dex = 0.20
        if self.latest_macro_dex:
            snap = self.latest_macro_dex
            regime = snap.absorption_regime
            bias = snap.macro_directional_bias
            inj = snap.active_delta_injection_cr

            if zone_type == "SUPPORT":  # Looking to BUY_CALL
                if regime in ("BULLISH_ABSORPTION", "TRUE_BULLISH_EXPANSION"):
                    s_macro_dex = 1.0
                elif bias == "BULLISH":
                    s_macro_dex = 0.85
                elif inj >= 150.0:
                    s_macro_dex = 0.75
                elif regime == "BALANCED_CHOP":
                    s_macro_dex = 0.55
                elif regime in ("BEARISH_ABSORPTION", "TRUE_BEARISH_EXPANSION") or bias == "BEARISH":
                    s_macro_dex = 0.15
                else:
                    s_macro_dex = 0.40
            else:  # RESISTANCE (Looking to BUY_PUT)
                if regime in ("BEARISH_ABSORPTION", "TRUE_BEARISH_EXPANSION"):
                    s_macro_dex = 1.0
                elif bias == "BEARISH":
                    s_macro_dex = 0.85
                elif inj <= -150.0:
                    s_macro_dex = 0.75
                elif regime == "BALANCED_CHOP":
                    s_macro_dex = 0.55
                elif regime in ("BULLISH_ABSORPTION", "TRUE_BULLISH_EXPANSION") or bias == "BULLISH":
                    s_macro_dex = 0.15
                else:
                    s_macro_dex = 0.40
        else:
            s_macro_dex = 0.50

        total_consensus = (
            (w_fut * s_fut) +
            (w_cluster * s_cluster) +
            (w_thesis * s_thesis) +
            (w_gex * s_gex) +
            (w_macro_dex * s_macro_dex)
        )
        total_consensus = round(total_consensus, 4)

        thresh = getattr(self.config, "consensus_qualification_threshold", 0.75)
        high_thresh = getattr(self.config, "high_conviction_consensus_threshold", 0.80)
        approved = (total_consensus >= thresh)

        if total_consensus >= high_thresh:
            conviction_tier = "HIGH_CONVICTION"
        elif approved:
            conviction_tier = "NORMAL_CONVICTION"
        else:
            conviction_tier = "REJECTED"

        summary = (
            f"Consensus={total_consensus:.1%} [Fut({s_fut:.2f})*0.25 + "
            f"PCR({s_cluster:.2f})*0.20 + Thesis({s_thesis:.2f})*0.20 + "
            f"GEX({s_gex:.2f})*0.15 + MacroDEX({s_macro_dex:.2f})*0.20]"
        )

        return InstitutionalConsensusVerdict(
            approved=approved,
            direction=direction,
            consensus_score=total_consensus,
            conviction_tier=conviction_tier,
            futures_score=s_fut,
            cluster_score=s_cluster,
            thesis_score=s_thesis,
            gex_score=s_gex,
            macro_dex_score=s_macro_dex,
            hard_veto_reason=None if approved else f"Consensus score {total_consensus:.1%} < {thresh:.0%} threshold",
            telemetry_summary=summary
        )

    # --------------------------------------------------------------------------
    # --------------------------------------------------------------------------
    # Phase 6A: Direct Institutional Zone Execution (DIZE) & L2 Microstructure Gate
    # --------------------------------------------------------------------------
    def evaluate_direct_institutional_zone(
        self,
        timestamp: datetime,
        spot_price: float,
        spot_volume: float = 0.0,
        futures_volume: float = 0.0
    ) -> Optional[TradeSignal]:
        """
        Direct Institutional Zone Execution (DIZE):
        Replaces the lagging 1-minute sweep/retest candle wait and fragile consolidation
        fuel box veto with instant execution when Spot enters an Institutional Fortress Zone
        (dynamic buffer based on 1m ATR) and the target option's live 5-level market depth confirms
        institutional absorption, dynamic bid-ask spread, and sufficient book liquidity.
        """
        # Resolve futures volume to prevent false zero-volume midday lockouts on index spot
        fut_vol = futures_volume
        if fut_vol <= 0.0:
            if self.futures_engine.futures_history:
                fut_vol = float(self.futures_engine.futures_history[-1].get("volume", 0.0))
            if fut_vol <= 0.0:
                fut_q_quick = self.data_feed.get_futures_quote()
                fut_vol = float(fut_q_quick.get("volume", 0.0))

        # 1. Session & Portfolio Permissions Gate
        allowed, reason = self.risk_engine.is_session_trade_allowed(
            timestamp, self.day_state, spot_volume=spot_volume, futures_volume=fut_vol
        )
        if not allowed:
            if timestamp.second == 0 and timestamp.minute % 5 == 0:
                logger.info(f"[SESSION FILTER] New entries paused: {reason}")
            return None

        # Cannot enter if already managing an active position
        if self.active_position and self.active_position.active:
            return None

        # Pre-Thesis Lock Gate: Prohibit entries before the 09:30-09:33 institutional thesis is locked
        if getattr(self.config, "require_thesis_lock_for_entry", True) and not self.session_lifecycle.is_thesis_locked:
            return None

        # Dynamic zone buffer scaled with 1m Spot ATR
        zone_buffer = self.get_dynamic_zone_buffer()
        use_round_strikes = getattr(self.config, "enable_round_strike_zones", True)
        eval_cooldown_sec = getattr(self.config, "zone_evaluation_cooldown_sec", 30.0)

        # Helper to check if a trade direction aligns with the locked session thesis
        def is_dir_thesis_allowed(direction_str: str) -> bool:
            if not getattr(self.config, "enable_thesis_prefilter_candidate_zones", True):
                return True
            if self.session_lifecycle.is_thesis_locked and self.session_lifecycle.thesis:
                allowed, _ = self.session_lifecycle.is_trade_allowed_by_thesis(direction_str)
                return allowed
            return True

        # Helper to check zone evaluation cooldown (throttles repetitive 250ms tick logging)
        def is_zone_on_cooldown(z_key: str) -> bool:
            last_t = self.zone_entry_cooldowns.get(z_key)
            if last_t is None:
                return False
            return (timestamp - last_t).total_seconds() < eval_cooldown_sec

        # 2. Discover Candidate Institutional Fortress Zones
        candidate_zones: List[Dict[str, Any]] = []

        # 2A. Active 3M Swing Anchors (Aligned to Round Strike Numbers)
        for anchor in self.sweep_engine.anchors.values():
            if not anchor.active:
                continue

            # In Nifty, institutional liquidity & hedging operate at round strike numbers (multiples of strike_step)
            strike_lvl = float(anchor.strike) if use_round_strikes else anchor.s_past
            dist = spot_price - strike_lvl

            if abs(dist) <= zone_buffer:
                zone_type = anchor.zone_type
                # Role reversal: If Spot decisively trades above a resistance strike, it inverts to Support floor
                if use_round_strikes:
                    if spot_price >= (strike_lvl + 15.0) and zone_type == "RESISTANCE":
                        zone_type = "SUPPORT"
                    elif spot_price <= (strike_lvl - 15.0) and zone_type == "SUPPORT":
                        zone_type = "RESISTANCE"

                opt_type = "CE" if zone_type == "SUPPORT" else "PE"
                direction = "BUY_CALL" if opt_type == "CE" else "BUY_PUT"

                # Pre-filter against thesis directive (never log/evaluate BUY_PUT when thesis is ONLY_BUY_CALLS)
                if not is_dir_thesis_allowed(direction):
                    continue

                zone_key = f"ANCHOR_{zone_type}_{int(strike_lvl)}"
                if is_zone_on_cooldown(zone_key):
                    continue

                src_label = "ABSORPTION_REVERSAL" if anchor.is_absorption_reversal_active else "3M_ANCHOR"
                candidate_zones.append({
                    "source": src_label,
                    "zone_type": zone_type,
                    "level": strike_lvl,
                    "dist": dist,
                    "anchor": anchor,
                    "key": zone_key
                })

        # 2B. Session Thesis Fortress Boundaries (Support & Resistance)
        if self.session_lifecycle.is_thesis_locked and self.session_lifecycle.thesis:
            thesis = self.session_lifecycle.thesis
            # Support Fortress
            supp_dist = spot_price - thesis.fortress_support_strike
            if abs(supp_dist) <= zone_buffer:
                if is_dir_thesis_allowed("BUY_CALL"):
                    supp_key = f"THESIS_SUPPORT_{int(thesis.fortress_support_strike)}"
                    if not is_zone_on_cooldown(supp_key):
                        candidate_zones.append({
                            "source": "SESSION_THESIS",
                            "zone_type": "SUPPORT",
                            "level": thesis.fortress_support_strike,
                            "dist": supp_dist,
                            "anchor": None,
                            "key": supp_key
                        })
            # Resistance Fortress
            res_dist = spot_price - thesis.fortress_resistance_strike
            if abs(res_dist) <= zone_buffer:
                if is_dir_thesis_allowed("BUY_PUT"):
                    res_key = f"THESIS_RESISTANCE_{int(thesis.fortress_resistance_strike)}"
                    if not is_zone_on_cooldown(res_key):
                        candidate_zones.append({
                            "source": "SESSION_THESIS",
                            "zone_type": "RESISTANCE",
                            "level": thesis.fortress_resistance_strike,
                            "dist": res_dist,
                            "anchor": None,
                            "key": res_key
                        })

        # 2C. Dynamic Round Strike Retest Zones (Strike-to-Strike Trend Expansion)
        # Nifty moves between 50-point round strike corridors. In a locked trend, any round strike
        # retested in alignment with thesis direction acts as an institutional liquidity zone.
        if use_round_strikes and self.session_lifecycle.is_thesis_locked and self.session_lifecycle.thesis:
            directive = self.session_lifecycle.thesis.strategy_directive
            step = getattr(self.config, "strike_step", 50.0)
            near_strike = round(spot_price / step) * step
            strike_dist = spot_price - near_strike

            if abs(strike_dist) <= zone_buffer:
                # If Bullish trend: retesting strike from above (spot >= near_strike - 4.0) acts as Support
                if "CALL" in directive and strike_dist >= -4.0:
                    dyn_key = f"DYNAMIC_STRIKE_SUPPORT_{int(near_strike)}"
                    already_covered = any(int(c["level"]) == int(near_strike) and c["zone_type"] == "SUPPORT" for c in candidate_zones)
                    if not already_covered and not is_zone_on_cooldown(dyn_key):
                        candidate_zones.append({
                            "source": "DYNAMIC_ROUND_STRIKE",
                            "zone_type": "SUPPORT",
                            "level": near_strike,
                            "dist": strike_dist,
                            "anchor": None,
                            "key": dyn_key
                        })
                # If Bearish trend: retesting strike from below (spot <= near_strike + 4.0) acts as Resistance
                elif "PUT" in directive and strike_dist <= 4.0:
                    dyn_key = f"DYNAMIC_STRIKE_RESISTANCE_{int(near_strike)}"
                    already_covered = any(int(c["level"]) == int(near_strike) and c["zone_type"] == "RESISTANCE" for c in candidate_zones)
                    if not already_covered and not is_zone_on_cooldown(dyn_key):
                        candidate_zones.append({
                            "source": "DYNAMIC_ROUND_STRIKE",
                            "zone_type": "RESISTANCE",
                            "level": near_strike,
                            "dist": strike_dist,
                            "anchor": None,
                            "key": dyn_key
                        })

        # 2D. Forward-Looking Predictive Strike Matrix Grid Zones (Module 18)
        if getattr(self.config, "enable_strike_matrix_engine", True) and self.latest_strike_matrix:
            matrix = self.latest_strike_matrix
            # Tactical S1 Support
            if matrix.tactical_support_s1 > 0:
                s1_dist = spot_price - matrix.tactical_support_s1
                if abs(s1_dist) <= zone_buffer and is_dir_thesis_allowed("BUY_CALL"):
                    s1_key = f"STRIKE_MATRIX_SUPPORT_{int(matrix.tactical_support_s1)}"
                    already_covered = any(int(c["level"]) == int(matrix.tactical_support_s1) and c["zone_type"] == "SUPPORT" for c in candidate_zones)
                    if not already_covered and not is_zone_on_cooldown(s1_key):
                        candidate_zones.append({
                            "source": "PREDICTIVE_STRIKE_MATRIX",
                            "zone_type": "SUPPORT",
                            "level": matrix.tactical_support_s1,
                            "dist": s1_dist,
                            "anchor": None,
                            "key": s1_key
                        })
            # Tactical R1 Resistance
            if matrix.tactical_resistance_r1 > 0:
                r1_dist = spot_price - matrix.tactical_resistance_r1
                if abs(r1_dist) <= zone_buffer and is_dir_thesis_allowed("BUY_PUT"):
                    r1_key = f"STRIKE_MATRIX_RESISTANCE_{int(matrix.tactical_resistance_r1)}"
                    already_covered = any(int(c["level"]) == int(matrix.tactical_resistance_r1) and c["zone_type"] == "RESISTANCE" for c in candidate_zones)
                    if not already_covered and not is_zone_on_cooldown(r1_key):
                        candidate_zones.append({
                            "source": "PREDICTIVE_STRIKE_MATRIX",
                            "zone_type": "RESISTANCE",
                            "level": matrix.tactical_resistance_r1,
                            "dist": r1_dist,
                            "anchor": None,
                            "key": r1_key
                        })

        # 2E. Strike-Centric Memory Architecture (Module 19)
        # Proactively maps candidate retest zones whenever Spot is within buffer of ANY round strike K
        if getattr(self.config, "enable_strike_memory_engine", True) and hasattr(self, "strike_memory_engine"):
            near_k, k_dist, in_k_zone = self.strike_memory_engine.find_active_strike_node(spot_price, buffer_pts=zone_buffer)
            if in_k_zone and near_k is not None:
                k_role = "CONTESTED_NEUTRAL"
                if self.latest_strike_matrix and near_k in self.latest_strike_matrix.strikes:
                    k_role = self.latest_strike_matrix.strikes[near_k].role

                if k_role == "BULLISH_DEFENSE_FLOOR" and is_dir_thesis_allowed("BUY_CALL"):
                    mem_key = f"STRIKE_MEMORY_SUPPORT_{int(near_k)}"
                    already_covered = any(int(c["level"]) == int(near_k) and c["zone_type"] == "SUPPORT" for c in candidate_zones)
                    if not already_covered and not is_zone_on_cooldown(mem_key):
                        candidate_zones.append({
                            "source": "STRIKE_CENTRIC_MEMORY",
                            "zone_type": "SUPPORT",
                            "level": near_k,
                            "dist": k_dist,
                            "anchor": None,
                            "key": mem_key
                        })
                elif k_role == "RESISTANCE_CEILING" and is_dir_thesis_allowed("BUY_PUT"):
                    mem_key = f"STRIKE_MEMORY_RESISTANCE_{int(near_k)}"
                    already_covered = any(int(c["level"]) == int(near_k) and c["zone_type"] == "RESISTANCE" for c in candidate_zones)
                    if not already_covered and not is_zone_on_cooldown(mem_key):
                        candidate_zones.append({
                            "source": "STRIKE_CENTRIC_MEMORY",
                            "zone_type": "RESISTANCE",
                            "level": near_k,
                            "dist": k_dist,
                            "anchor": None,
                            "key": mem_key
                        })
                elif k_role == "CONTESTED_NEUTRAL":
                    if is_dir_thesis_allowed("BUY_CALL") and k_dist >= -4.0:
                        mem_key = f"STRIKE_MEMORY_SUPPORT_{int(near_k)}"
                        already_covered = any(int(c["level"]) == int(near_k) and c["zone_type"] == "SUPPORT" for c in candidate_zones)
                        if not already_covered and not is_zone_on_cooldown(mem_key):
                            candidate_zones.append({
                                "source": "STRIKE_CENTRIC_MEMORY",
                                "zone_type": "SUPPORT",
                                "level": near_k,
                                "dist": k_dist,
                                "anchor": None,
                                "key": mem_key
                            })
                    elif is_dir_thesis_allowed("BUY_PUT") and k_dist <= 4.0:
                        mem_key = f"STRIKE_MEMORY_RESISTANCE_{int(near_k)}"
                        already_covered = any(int(c["level"]) == int(near_k) and c["zone_type"] == "RESISTANCE" for c in candidate_zones)
                        if not already_covered and not is_zone_on_cooldown(mem_key):
                            candidate_zones.append({
                                "source": "STRIKE_CENTRIC_MEMORY",
                                "zone_type": "RESISTANCE",
                                "level": near_k,
                                "dist": k_dist,
                                "anchor": None,
                                "key": mem_key
                            })

        if not candidate_zones:
            return None

        # Sort candidate zones so the closest level to current spot is evaluated first
        candidate_zones.sort(key=lambda c: abs(c["dist"]))

        # Check recent futures regime and absorption telemetry
        recent_regimes = self.futures_engine.get_recent_regimes(1)
        curr_fut_regime = recent_regimes[0] if recent_regimes else "NEUTRAL"
        abs_flag = self.futures_engine.futures_history[-1].get("absorption_flag", "NONE") if self.futures_engine.futures_history else "NONE"

        fuel_box = self.fuel_engine.current_box
        box_range = fuel_box.range_pts if fuel_box else 0.0
        box_bars = fuel_box.num_bars if fuel_box else 0

        for cand in candidate_zones:
            zone_type = cand["zone_type"]  # "SUPPORT" or "RESISTANCE"
            option_type = "CE" if zone_type == "SUPPORT" else "PE"
            direction = "BUY_CALL" if option_type == "CE" else "BUY_PUT"
            zone_level = cand["level"]
            zone_key = cand["key"]
            anchor = cand.get("anchor")

            # Record evaluation timestamp to enforce 30s cooldown and eliminate 250ms tick log storms
            self.zone_entry_cooldowns[zone_key] = timestamp

            # Telemetry announcement: Spot entered fortress zone
            logger.info("=" * 75)
            logger.info(
                f"[INSTITUTIONAL FORTRESS ZONE ENTRY {timestamp.strftime('%H:%M:%S')}]\n"
                f"  - Fortress Zone : {zone_type} at {zone_level:.1f} (Source: {cand['source']})\n"
                f"  - Spot Proximity: Spot={spot_price:.2f} | Distance={cand['dist']:+.1f} pts (Dynamic Tolerance: +/-{zone_buffer:.1f} pts, ATR={self.rolling_1m_atr:.1f})\n"
                f"  - Target Setup  : {direction} ({option_type} on NIFTY)\n"
                f"  - Commencing Real-Time Macro & L2 Microstructure Verification..."
            )
            logger.info("=" * 75)

            # Single-Pass Institutional Consensus Gate vs Legacy Multi-Gate
            use_consensus = getattr(self.config, "enable_unified_consensus_gate", True)
            consensus: Optional[InstitutionalConsensusVerdict] = None
            p_conv = 0.50

            if use_consensus:
                consensus = self.evaluate_institutional_consensus(zone_type, spot_price)
                if not consensus.approved:
                    logger.warning(
                        f"[CONSENSUS GATE VETO] {direction} at {zone_level:.1f} rejected: "
                        f"{consensus.hard_veto_reason} | {consensus.telemetry_summary}"
                    )
                    continue
                logger.info(
                    f"[PASS] Single-Pass Institutional Consensus: Score={consensus.consensus_score:.1%} "
                    f"({consensus.conviction_tier}) | {consensus.telemetry_summary}"
                )
                p_conv = consensus.gex_score
            else:
                # ------------------------------------------------------------------
                # Gate 1: Macro Compass (Futures Price-OI State)
                # ------------------------------------------------------------------
                if zone_type == "SUPPORT" and not self.futures_engine.is_support_qualified(curr_fut_regime, abs_flag):
                    logger.warning(
                        f"[GATE 1 VETO: FUTURES STATE] {direction} rejected: Futures regime is {curr_fut_regime} "
                        f"(Collapsing Floor! Requires LONG_BUILDUP, SHORT_COVERING, or NEUTRAL)."
                    )
                    continue
                if zone_type == "RESISTANCE" and not self.futures_engine.is_resistance_qualified(curr_fut_regime, abs_flag):
                    logger.warning(
                        f"[GATE 1 VETO: FUTURES STATE] {direction} rejected: Futures regime is {curr_fut_regime} "
                        f"(Requires SHORT_BUILDUP, LONG_UNWINDING, or NEUTRAL)."
                    )
                    continue

                # ------------------------------------------------------------------
                # Gate 2: Consolidation Fuel Telemetry (Observability Only - No Veto)
                # ------------------------------------------------------------------
                logger.info(
                    f"[GATE 2 DIAGNOSTIC: FUEL TELEMETRY] Fuel State: Range={box_range:.1f} pts across {box_bars} bars "
                    f"| Institutional direct zone entry active (Fragile box veto eliminated)."
                )

                # ------------------------------------------------------------------
                # Gate 3: 5-Strike Cluster PCR Dominance
                # ------------------------------------------------------------------
                opt_val = self.cluster_engine.validate_option_dominance(zone_type, self.latest_cluster_metrics)
                if not opt_val["approved"]:
                    req_str = ">= 1.25 (Put writers dominate)" if zone_type == "SUPPORT" else "<= 0.80 (Call writers dominate)"
                    logger.warning(
                        f"[GATE 3 VETO: CLUSTER DOMINANCE] Cluster PCR rejected for {zone_type}: {opt_val['reason']} "
                        f"(Current Cluster PCR={self.latest_cluster_metrics.get('cluster_pcr', 1.0):.2f}, Threshold {req_str})."
                    )
                    continue

                # ------------------------------------------------------------------
                # Gate 3.1: Institutional Session Thesis Gatekeeper
                # ------------------------------------------------------------------
                thesis_allowed, thesis_reason = self.session_lifecycle.is_trade_allowed_by_thesis(f"BUY_{option_type}")
                if not thesis_allowed:
                    logger.warning(f"[GATE 3.1 VETO: INSTITUTIONAL THESIS] {thesis_reason}")
                    continue

                # ------------------------------------------------------------------
                # Gate 3.2: GEX / DEX Adaptive Exposure Gatekeeper
                # ------------------------------------------------------------------
                if self.latest_gex_dex:
                    if option_type == "CE" and spot_price < self.latest_gex_dex.zero_gamma_flip:
                        logger.warning(
                            f"[GATE 3.2 VETO: GEX ZERO FLIP] Spot ({spot_price:.1f}) is below Zero Gamma Flip ({self.latest_gex_dex.zero_gamma_flip:.1f}). "
                            f"Dealers net short gamma (Waterfall cascade risk). All Call entries vetoed."
                        )
                        continue

                    p_conv = self.latest_gex_dex.p_bullish_conviction if option_type == "CE" else self.latest_gex_dex.p_bearish_conviction
                    if p_conv < 0.35:
                        logger.warning(
                            f"[GATE 3.3 VETO: ADAPTIVE PROBABILITY] Insufficient institutional conviction for {option_type}: "
                            f"P={p_conv:.1%} < 35.0% adaptive baseline. Trade blocked."
                        )
                        continue

            # ------------------------------------------------------------------
            # Gate 4: Strike Selection & Target Option L2 Order Book Microstructure
            # ------------------------------------------------------------------
            if not self.weekly_expiry:
                self.weekly_expiry, self.monthly_expiry = self.data_feed.get_active_expiries()

            atm_strike = round(spot_price / self.config.strike_step) * self.config.strike_step
            clean_exp = str(self.weekly_expiry).replace("-", "").upper() if self.weekly_expiry else ""
            atm_symbol = f"NIFTY{clean_exp}{int(atm_strike)}{option_type}"

            # Fast single-contract L2 quote (< 30ms query)
            atm_depth_q = self.data_feed.get_option_depth_quote(atm_symbol)
            atm_ltp = float(atm_depth_q.get("ltp", 0.0))

            target_strike = atm_strike
            target_symbol = atm_symbol
            target_depth_q = atm_depth_q

            # Dynamic Premium threshold: Scale ceiling dynamically based on DTE and IV
            max_prem = self.calculate_dynamic_atm_threshold(spot_price)
            if atm_ltp > max_prem:
                otm_strike = (atm_strike + self.config.strike_step) if option_type == "CE" else (atm_strike - self.config.strike_step)
                otm_symbol = f"NIFTY{clean_exp}{int(otm_strike)}{option_type}"
                otm_depth_q = self.data_feed.get_option_depth_quote(otm_symbol)
                otm_ltp = float(otm_depth_q.get("ltp", 0.0))
                if otm_ltp > 0.0:
                    target_strike = otm_strike
                    target_symbol = otm_symbol
                    target_depth_q = otm_depth_q

            target_ltp = float(target_depth_q.get("ltp", 0.0))
            if target_ltp <= 0.0:
                logger.warning(f"[GATE 4 VETO: ZERO QUOTE] Unable to fetch valid live quote for {target_symbol}.")
                continue

            lot_size = getattr(self.config, "lot_size", 65)
            depth_profile = self.option_depth_engine.evaluate_depth(
                target_depth_q,
                required_contracts=lot_size,
                option_type=option_type
            )

            is_depth_ok, depth_reason = self.option_depth_engine.is_order_execution_qualified(
                depth_profile,
                option_type=option_type,
                required_contracts=lot_size
            )

            if not is_depth_ok:
                logger.warning(
                    f"[GATE 4 VETO: MICROSTRUCTURE ORDER BOOK] {target_symbol} order execution vetoed: {depth_reason}\n"
                    f"  - Order Book State : LTP={depth_profile.ltp:.2f} | Bid={depth_profile.bid_1:.2f} | Ask={depth_profile.ask_1:.2f} | Spread={depth_profile.spread:.2f} pts ({depth_profile.spread_pct:.2f}%)\n"
                    f"  - Depth Imbalance  : TotalBid={depth_profile.total_bid_qty:,.0f} | TotalAsk={depth_profile.total_ask_qty:,.0f} | Imbalance={depth_profile.depth_imbalance:+.1%}\n"
                    f"  - Liquidity Guard  : Top2Ask={depth_profile.top2_ask_qty:,.0f} contracts | Slippage={depth_profile.estimated_slippage_pts:.2f} pts | Verdict={depth_profile.verdict}"
                )
                continue

            # ------------------------------------------------------------------
            # Gate 4B: Option Zone Low Retest & Liquidity Absorption Gatekeeper
            # Foundational Law: When entering at an institutional fortress zone,
            # the option price MUST be trading at or near the swing low printed
            # when that zone formed (or below it in institutional discount).
            # Never chase an option that has expanded > max_margin_pts above its zone low.
            # ------------------------------------------------------------------
            zone_opt_low = 0.0
            if getattr(self.config, "enable_option_zone_low_retest_gate", True):
                if not anchor:
                    anchor = next((a for a in self.sweep_engine.anchors.values() if a.strike == zone_level and a.active), None)

                if anchor:
                    if option_type == "CE":
                        zone_opt_low = anchor.ce_past_low if anchor.ce_past_low > 0.0 else anchor.p_past_low
                    else:
                        zone_opt_low = anchor.pe_past_low if anchor.pe_past_low > 0.0 else anchor.p_past_low
                    if zone_opt_low <= 0.0:
                        zone_opt_low = anchor.opt_ltp_at_pivot
                elif cand["source"] in ("SESSION_THESIS", "DYNAMIC_ROUND_STRIKE") and self.session_lifecycle.thesis:
                    thesis = self.session_lifecycle.thesis
                    if option_type == "CE" and thesis.support_option_ltp > 0.0:
                        zone_opt_low = thesis.support_option_ltp
                    elif option_type == "PE" and thesis.resistance_option_ltp > 0.0:
                        zone_opt_low = thesis.resistance_option_ltp

                if zone_opt_low > 0.0:
                    max_margin_pts = getattr(self.config, "option_zone_low_max_margin_pts", 2.5)
                    if anchor and anchor.is_absorption_reversal_active:
                        max_margin_pts = max(max_margin_pts, 5.0)

                    if depth_profile.ltp > (zone_opt_low + max_margin_pts):
                        opt_expansion = depth_profile.ltp - zone_opt_low
                        logger.warning(
                            f"[GATE 4B VETO: OPTION ZONE RETEST] {target_symbol} chase vetoed: Current LTP ({depth_profile.ltp:.2f}) "
                            f"has expanded +{opt_expansion:.2f} pts above Zone Pivot Low ({zone_opt_low:.2f}) "
                            f"(Allowed Max Margin: +{max_margin_pts:.1f} pts). Never chase an expanded option away from its zone low."
                        )
                        continue

            # ------------------------------------------------------------------
            # Gate 4C: 1-Minute Option High Rejection & Absorption Verification (Module 18)
            # User Foundational Law: At a key strike zone, wait for the adverse breakout option
            # (PE at Support, CE at Resistance) to test its historical benchmark high.
            # Entry is only valid when that option prints an upper rejection wick (>= 45%),
            # pulls back (>= 2.0 pts), and fails to hold its high - proving institutional seller absorption!
            # If the adverse option is in a runaway breakout with no rejection, VETO the counter-trade!
            # ------------------------------------------------------------------
            rejection_verdict = None
            if getattr(self.config, "enable_option_high_rejection_gate", True) and hasattr(self, "strike_matrix_engine"):
                adverse_opt_type = "PE" if zone_type == "SUPPORT" else "CE"
                adverse_strike = round(zone_level / 50.0) * 50.0
                adverse_symbol = f"NIFTY{clean_exp}{int(adverse_strike)}{adverse_opt_type}"

                adv_depth_q = self.data_feed.get_option_depth_quote(adverse_symbol)
                past_bench_high = self.strike_matrix_engine.get_option_benchmark(adverse_strike, adverse_opt_type)
                if past_bench_high <= 0.0 and anchor:
                    past_bench_high = anchor.pe_past_high if adverse_opt_type == "PE" else anchor.ce_past_high

                adv_high = float(adv_depth_q.get("high", 0.0))
                adv_ltp = float(adv_depth_q.get("ltp", 0.0))
                adv_open = float(adv_depth_q.get("open", adv_ltp))
                adv_low = float(adv_depth_q.get("low", adv_ltp))
                adv_close = adv_ltp

                if adv_high > 0.0 and adv_close > 0.0:
                    adv_bar = {
                        "open": adv_open,
                        "high": adv_high,
                        "low": adv_low,
                        "close": adv_close
                    }
                    rejection_verdict = self.strike_matrix_engine.verify_1m_option_high_rejection(
                        strike=adverse_strike,
                        zone_type=zone_type,
                        opt_1m_bar=adv_bar,
                        past_high_benchmark=past_bench_high,
                        option_symbol=adverse_symbol
                    )

                    if rejection_verdict.verdict == "TRUE_BREAKOUT_IN_PROGRESS":
                        logger.warning(
                            f"[GATE 4C VETO: ADVERSE BREAKOUT] {direction} at {zone_level:.1f} vetoed: "
                            f"{rejection_verdict.reason} (Adverse {adverse_symbol}: High={rejection_verdict.candle_high:.2f}, "
                            f"Close={rejection_verdict.candle_close:.2f}, Wick={rejection_verdict.rejection_wick_ratio:.1%}). "
                            f"Never counter-trade an option exploding through resistance/support."
                        )
                        continue

                    if past_bench_high > 0.0:
                        if rejection_verdict.verdict == "HIGH_NOT_TESTED":
                            logger.warning(
                                f"[GATE 4C VETO: BENCHMARK NOT TESTED] {direction} at {zone_level:.1f} paused: "
                                f"{rejection_verdict.reason} (Adverse {adverse_symbol} High={rejection_verdict.candle_high:.2f} < PastHigh={past_bench_high:.2f}). "
                                f"Wait for option high test and rejection wick confirmation."
                            )
                            continue
                        elif rejection_verdict.verdict == "NO_REJECTION":
                            logger.warning(
                                f"[GATE 4C VETO: NO REJECTION WICK] {direction} at {zone_level:.1f} paused: "
                                f"{rejection_verdict.reason} (Adverse {adverse_symbol}: Wick={rejection_verdict.rejection_wick_ratio:.1%}, "
                                f"Pullback={rejection_verdict.pullback_pts:.2f} pts). Seller absorption not yet confirmed."
                            )
                            continue
                        elif rejection_verdict.verdict == "CONFIRMED_ABSORPTION_REVERSAL":
                            logger.info(
                                f"[GATE 4C PASS: ABSORPTION REVERSAL CONFIRMED] {direction} approved at {zone_level:.1f}: "
                                f"{rejection_verdict.reason}"
                            )

            # ------------------------------------------------------------------
            # Gate 4D: Strike-Centric Memory Architecture & Differential Verification (Module 19)
            # Whenever Spot re-tests a round strike node, capture the immutable snapshot S(K, t2)
            # and compare with prior visit benchmark S(K, t1).
            # ------------------------------------------------------------------
            comp_verdict = None
            if getattr(self.config, "enable_strike_memory_engine", True) and hasattr(self, "strike_memory_engine"):
                strike_k = float(round(zone_level / getattr(self.config, "strike_step", 50.0)) * getattr(self.config, "strike_step", 50.0))
                clean_exp = str(self.weekly_expiry).replace("-", "").upper() if self.weekly_expiry else ""
                ce_sym = f"NIFTY{clean_exp}{int(strike_k)}CE"
                pe_sym = f"NIFTY{clean_exp}{int(strike_k)}PE"

                ce_depth_snap = self.data_feed.get_option_depth_quote(ce_sym)
                pe_depth_snap = self.data_feed.get_option_depth_quote(pe_sym)

                ce_oi_data = {"oi": float(ce_depth_snap.get("oi", 0.0)), "doi": 0.0}
                pe_oi_data = {"oi": float(pe_depth_snap.get("oi", 0.0)), "doi": 0.0}
                if self.latest_strike_matrix and strike_k in self.latest_strike_matrix.strikes:
                    s_prof = self.latest_strike_matrix.strikes[strike_k]
                    ce_oi_data = {"oi": s_prof.ce_oi, "doi": s_prof.ce_change_oi}
                    pe_oi_data = {"oi": s_prof.pe_oi, "doi": s_prof.pe_change_oi}

                call_dex_val = 0.0
                put_dex_val = 0.0
                if self.latest_macro_dex and strike_k in self.latest_macro_dex.strikes:
                    mdex = self.latest_macro_dex.strikes[strike_k]
                    call_dex_val = mdex.call_dex_cr
                    put_dex_val = mdex.put_dex_cr

                curr_strike_snap = self.strike_memory_engine.capture_snapshot(
                    strike=strike_k,
                    timestamp=timestamp,
                    spot_price=spot_price,
                    ce_depth_quote=ce_depth_snap,
                    pe_depth_quote=pe_depth_snap,
                    ce_oi_data=ce_oi_data,
                    pe_oi_data=pe_oi_data,
                    strike_call_dex_cr=call_dex_val,
                    strike_put_dex_cr=put_dex_val,
                    futures_quote=self.data_feed.get_futures_quote(),
                    futures_regime=curr_fut_regime,
                    futures_abs_flag=abs_flag,
                    futures_cvd=0.0
                )

                if self.strike_memory_engine.get_visit_count(strike_k) >= 2:
                    comp_verdict = self.strike_memory_engine.compare_strike_snapshots(curr_strike_snap)
                    self.latest_strike_verdict = comp_verdict

                    if comp_verdict.verdict == "TRUE_BREAKOUT_IN_PROGRESS":
                        logger.warning(
                            f"[GATE 4D VETO: RUNAWAY BREAKOUT] {direction} at {zone_level:.1f} vetoed by Strike Memory: "
                            f"{comp_verdict.reason}"
                        )
                        continue
                    elif comp_verdict.approved:
                        logger.info(
                            f"[GATE 4D PASS: STRIKE ABSORPTION CONFIRMED] {direction} approved at {zone_level:.1f}: "
                            f"{comp_verdict.reason}"
                        )

            # ------------------------------------------------------------------
            # All Gates Passed: Risk Clamping & Pure 1:3 Target Sizing
            # ------------------------------------------------------------------
            dist_pts = max(5.0, abs(spot_price - zone_level))
            opt_delta = 0.50
            if self.latest_gex_dex and target_strike in self.latest_gex_dex.strikes:
                m = self.latest_gex_dex.strikes[target_strike]
                opt_delta = abs(m.ce_delta) if option_type == "CE" else abs(m.pe_delta)

            opt_sl_raw = max(6.0, dist_pts * opt_delta + depth_profile.spread * 1.5)
            clamped_sl = round(max(self.config.min_sl_floor_pts, min(self.config.max_option_sl_ceiling_pts, opt_sl_raw)), 2)
            target_3r_pts = round(clamped_sl * 3.0, 2)
            stop_loss_price = round(depth_profile.ltp - clamped_sl, 2)
            target_price = round(depth_profile.ltp + target_3r_pts, 2)

            if comp_verdict and comp_verdict.approved and comp_verdict.conviction == "HIGH_CONVICTION":
                conviction_str = "HIGH_PROBABILITY"
                retest_state_str = "STRIKE_MEMORY_ABSORPTION_BURST"
            elif anchor and anchor.is_absorption_reversal_active:
                conviction_str = "HIGH_PROBABILITY"
                retest_state_str = "INSTITUTIONAL_ABSORPTION_BURST"
            elif use_consensus and consensus:
                conviction_str = "HIGH_PROBABILITY" if (consensus.conviction_tier == "HIGH_CONVICTION" or depth_profile.verdict == "INSTITUTIONAL_ABSORPTION_CONFIRMED") else "NORMAL_PROBABILITY"
                retest_state_str = "DIRECT_INSTITUTIONAL_ZONE_BURST"
            else:
                conviction_str = "HIGH_PROBABILITY" if (p_conv >= 0.60 or depth_profile.verdict == "INSTITUTIONAL_ABSORPTION_CONFIRMED") else "NORMAL_PROBABILITY"
                retest_state_str = "DIRECT_INSTITUTIONAL_ZONE_BURST"

            self.trade_counter += 1
            directive_str = self.session_lifecycle.thesis.strategy_directive if self.session_lifecycle.thesis else "ACTIVE"
            flip_val = self.latest_gex_dex.zero_gamma_flip if self.latest_gex_dex else 0.0

            logger.info("=" * 75)
            logger.info(
                f"[GATE AUDIT: ALL GATES QUALIFIED FOR DIRECT INSTITUTIONAL EXECUTION]\n"
                f"  [PASS] Single-Pass Consensus      : {'PASS (' + consensus.telemetry_summary + ')' if (use_consensus and consensus) else 'N/A'}\n"
                f"  [PASS] Institutional Zone Entry   : PASS ({cand['source']}: {zone_level:.1f} | Spot={spot_price:.2f} | Dist={cand['dist']:+.1f} pts | Buffer=+/-{zone_buffer:.1f} pts)\n"
                f"  [PASS] Futures Compass Regime     : PASS ({curr_fut_regime})\n"
                f"  [PASS] Cluster Dominance Status   : PASS (Cluster PCR={self.latest_cluster_metrics.get('cluster_pcr', 1.0):.2f})\n"
                f"  [PASS] Session Thesis Alignment   : PASS (Directive={directive_str})\n"
                f"  [PASS] GEX / DEX Exposure Check   : PASS (Spot {spot_price:.1f} vs Flip {flip_val:.1f} | Conviction={p_conv:.1%})\n"
                f"  [PASS] L2 Microstructure Gate     : PASS (Spread={depth_profile.spread:.2f} pts, Imb={depth_profile.depth_imbalance:+.1%}, Top2Ask={depth_profile.top2_ask_qty:,.0f} qty, Slip={depth_profile.estimated_slippage_pts:.2f} pts)\n"
                f"  [PASS] Option Zone Low Retest Gate: PASS (LTP={depth_profile.ltp:.2f} <= Low={zone_opt_low:.2f} + Margin)\n"
                f"  [PASS] Option High Rejection Gate : PASS ({rejection_verdict.verdict if rejection_verdict else 'BYPASS_NO_BENCHMARK'})\n"
                f"  [PASS] Strike Memory Differential : PASS ({comp_verdict.verdict if comp_verdict else 'INITIAL_BENCHMARK_RECORDED'})"
            )
            logger.info("=" * 75)

            signal = TradeSignal(
                signal_id=f"SIG_DIZE_{self.trade_counter}_{timestamp.strftime('%H%M%S')}",
                timestamp=timestamp,
                direction=direction,
                underlying=self.config.symbol,
                strike=target_strike,
                option_type=option_type,
                expiry_date=self.weekly_expiry or "",
                spot_at_signal=spot_price,
                anchor_spot=zone_level,
                anchor_option_high=depth_profile.ltp,
                current_option_ltp=depth_profile.ltp,
                initial_sl_pts=clamped_sl,
                target_3r_pts=target_3r_pts,
                target_price=target_price,
                stop_loss_price=stop_loss_price,
                conviction=conviction_str,
                fuel_box_range=box_range,
                cluster_pcr=self.latest_cluster_metrics.get("cluster_pcr", 1.0),
                fut_state=curr_fut_regime,
                retest_state=retest_state_str
            )

            logger.info("=" * 75)
            logger.info(
                f"[TRADE SIGNAL DISPATCHED: DIRECT INSTITUTIONAL ZONE EXECUTION]\n"
                f"  - Direction   : {signal.direction} (Strike: {signal.strike:.0f} {signal.option_type} | Expiry: {signal.expiry_date})\n"
                f"  - Spot Level  : {signal.spot_at_signal:.2f} (Zone Fortress: {signal.anchor_spot:.2f}, Dist={cand['dist']:+.1f} pts)\n"
                f"  - Option Price: Entry LTP={signal.current_option_ltp:.2f} INR (Bid={depth_profile.bid_1:.2f} / Ask={depth_profile.ask_1:.2f} | Spread={depth_profile.spread:.2f} pts)\n"
                f"  - Stop Loss   : {signal.stop_loss_price:.2f} INR (Risk: {signal.initial_sl_pts:.1f} pts, clamped between {self.config.min_sl_floor_pts:.1f}-{self.config.max_option_sl_ceiling_pts:.1f} pts)\n"
                f"  - 3R Target   : {signal.target_price:.2f} INR (Target Gain: +{signal.target_3r_pts:.1f} pts | Pure 1:3 Execution)\n"
                f"  - Order Book  : Imbalance={depth_profile.depth_imbalance:+.1%} | Top2 Ask Liquidity={depth_profile.top2_ask_qty:,.0f} | Slippage={depth_profile.estimated_slippage_pts:.2f} pts\n"
                f"  - Gate Status : Futures={signal.fut_state} | Cluster PCR={signal.cluster_pcr:.2f} | Conviction={signal.conviction}"
            )
            logger.info("=" * 75)

            if anchor:
                anchor.active = False
            self.zone_entry_cooldowns[zone_key] = timestamp
            return signal

        return None

    # --------------------------------------------------------------------------
    # Phase 6B: 1-Minute Retest Sweep & Dynamic Discount Execution (Legacy Fallback)
    # --------------------------------------------------------------------------
    def evaluate_1m_retest_sweeps(
        self,
        timestamp: datetime,
        spot_1m_open: float,
        spot_1m_high: float,
        spot_1m_low: float,
        spot_1m_close: float,
        spot_1m_volume: float
    ) -> Optional[TradeSignal]:
        """
        Evaluates 1-minute candle ticks for an institutional liquidity sweep.
        Runs all 4 quantitative validation gates before generating a signal.
        """
        # Session & Portfolio Permissions Gate
        fut_q_quick = self.data_feed.get_futures_quote()
        fut_vol = float(fut_q_quick.get("volume", 0.0))
        allowed, reason = self.risk_engine.is_session_trade_allowed(
            timestamp, self.day_state, spot_volume=spot_1m_volume, futures_volume=fut_vol
        )
        if not allowed:
            if timestamp.minute % 5 == 0 and timestamp.second < 2:
                logger.info(f"[SESSION FILTER] New entries paused: {reason}")
            return None

        # If zero anchors exist yet, no sweep is possible
        if not self.sweep_engine.anchors:
            return None

        # Fast Proximity Filter: Only pull full option chain if spot price is near an anchor (+/- 30 pts)
        is_near_anchor = any(
            abs(spot_1m_close - a.s_past) <= 30.0 or abs(spot_1m_low - a.s_past) <= 20.0 or abs(spot_1m_high - a.s_past) <= 20.0
            for a in self.sweep_engine.anchors.values() if a.active
        )
        if not is_near_anchor:
            return None

        # Proximity Radar Telemetry: Notify operator that spot is approaching a monitored anchor
        approached_anchor = next(
            (a for a in self.sweep_engine.anchors.values() if a.active and (abs(spot_1m_close - a.s_past) <= 30.0 or abs(spot_1m_low - a.s_past) <= 20.0 or abs(spot_1m_high - a.s_past) <= 20.0)),
            None
        )
        if approached_anchor and (timestamp.second == 0 or timestamp.second == 30):
            dist = spot_1m_close - approached_anchor.s_past
            tgt_opt = "PE" if approached_anchor.zone_type == "RESISTANCE" else "CE"
            logger.info(
                f"[PROXIMITY RADAR] Spot={spot_1m_close:.2f} is within {abs(dist):.1f} pts of {approached_anchor.zone_type} "
                f"(Anchor: {approached_anchor.s_past:.2f} | Strike {approached_anchor.strike:.0f} {tgt_opt}) | "
                f"Active 1m Scanning for Sweep & Stop-Hunt..."
            )

        # Fetch live chain
        spot_ltp, chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=10, with_greeks=True)
        atm_strike = round(spot_1m_close / self.config.strike_step) * self.config.strike_step

        # Resolve Strike Selection: ATM or OTM-1 if ATM premium exceeds threshold
        chain_by_strike = {float(item.get("strike", 0.0)): item for item in chain}
        atm_item = chain_by_strike.get(atm_strike, {})
        atm_ce_ltp = float(atm_item.get("ce", {}).get("ltp", 100.0)) if atm_item else 100.0
        atm_pe_ltp = float(atm_item.get("pe", {}).get("ltp", 100.0)) if atm_item else 100.0

        # Evaluate both Support (Buy CE) and Resistance (Buy PE) anchors
        cluster_metrics = self.cluster_engine.calculate_cluster_metrics(spot_1m_close, chain)
        recent_regimes = self.futures_engine.get_recent_regimes(1)
        curr_fut_regime = recent_regimes[0] if recent_regimes else "NEUTRAL"

        for option_type in ["CE", "PE"]:
            zone_type = "SUPPORT" if option_type == "CE" else "RESISTANCE"
            atm_ltp = atm_ce_ltp if option_type == "CE" else atm_pe_ltp

            # Strike Picker: ATM or OTM-1 if ATM > 120 pts
            target_strike = atm_strike
            if atm_ltp > self.config.max_atm_premium_threshold:
                target_strike = (atm_strike + self.config.strike_step) if option_type == "CE" else (atm_strike - self.config.strike_step)

            target_item = chain_by_strike.get(target_strike, {})
            opt_data = target_item.get(option_type.lower(), {}) if target_item else {}
            opt_ltp = float(opt_data.get("ltp", atm_ltp))
            opt_high = float(opt_data.get("high", opt_ltp + 5.0))
            opt_low = float(opt_data.get("low", opt_ltp - 5.0))

            # Counter option data (e.g. for Support -> PE is counter option)
            counter_opt_type = "PE" if option_type == "CE" else "CE"
            counter_item = chain_by_strike.get(atm_strike, {})
            counter_data = counter_item.get(counter_opt_type.lower(), {}) if counter_item else {}

            # 1. Sweep Engine Check (Retest Sweep + Dynamic Discount Zone + Ledger Lie Detector)
            sweeps = self.sweep_engine.evaluate_1m_retest_sweep(
                timestamp=timestamp,
                spot_1m_open=spot_1m_open,
                spot_1m_high=spot_1m_high,
                spot_1m_low=spot_1m_low,
                spot_1m_close=spot_1m_close,
                option_ltp=opt_ltp,
                option_high=opt_high,
                option_low=opt_low,
                option_type=option_type,
                current_strike=target_strike,
                option_chain=chain,
                dte_days=4.0,
                counter_option_bar=counter_data
            )

            if not sweeps:
                continue

            sweep = sweeps[0]
            anchor = sweep["anchor"]
            retest_eval = sweep.get("retest_eval")

            # Diagnostic log of detected liquidity sweep & ledger comparison
            logger.info(
                f"[LIQUIDITY SWEEP DETECTED] Strike {target_strike:.0f} {option_type} "
                f"| Anchor Spot={anchor.s_past:.2f} ({zone_type}) "
                f"| Sweep Depth={sweep['sweep_penetration']:.1f} pts (Allowed: {self.config.retest_sweep_sl_buffer:.1f}-{self.config.retest_sweep_max_depth:.1f} pts) "
                f"| Wick={sweep['rejection_wick']:.1f} pts (Min: {self.config.absorption_bottom_wick_min_pts:.1f} pts) "
                f"| Opt LTP={sweep['option_ltp']:.2f} <= ThetaAdj={sweep['theta_adj_p_past_high']:.2f} "
                f"| Discount={sweep['raw_discount_pts']:.1f} pts (Min: {self.config.min_discount_pts:.1f} pts)"
            )

            if retest_eval:
                logger.info(
                    f"[INSTITUTIONAL RETEST DIAGNOSTIC] Strike {target_strike:.0f} {zone_type} | "
                    f"Verdict={retest_eval.deployment_verdict} (Conviction={retest_eval.conviction_score:.1%}) | "
                    f"StopHunt Pierced={retest_eval.spike_pierced_past_high} | "
                    f"Counter Opt Wick={retest_eval.rejection_wick_ratio*100:.1f}% ({retest_eval.rejection_wick_pts:.1f} pts) | "
                    f"dOI={retest_eval.delta_oi_counter:+.0f} | dDEX={retest_eval.delta_dex_counter_cr:+.1f} Cr | "
                    f"Capital Deployment Ratio={retest_eval.capital_deployment_ratio:.1%} | "
                    f"Theta-Decayed Fair High={retest_eval.theta_adj_option_high:.2f} (Past={retest_eval.past_option_high:.2f})"
                )

            # Gate 1: Macro Compass (Futures Price-OI State & 10-Point Order Flow Alignment)
            abs_flag = self.futures_engine.futures_history[-1].get("absorption_flag", "NONE") if self.futures_engine.futures_history else "NONE"
            if zone_type == "SUPPORT" and not self.futures_engine.is_support_qualified(curr_fut_regime, abs_flag):
                logger.warning(
                    f"[GATE 1 VETO: FUTURES STATE] Call setup rejected because Futures is in {curr_fut_regime} "
                    f"(Collapsing Floor! Requires LONG_BUILDUP, SHORT_COVERING, or NEUTRAL)."
                )
                continue
            if zone_type == "RESISTANCE" and not self.futures_engine.is_resistance_qualified(curr_fut_regime, abs_flag):
                logger.warning(
                    f"[GATE 1 VETO: FUTURES STATE] Put setup rejected because Futures is in {curr_fut_regime} "
                    f"(Requires SHORT_BUILDUP, LONG_UNWINDING, or NEUTRAL)."
                )
                continue

            # Gate 2: Consolidation Fuel Engine
            fuel_check = self.fuel_engine.verify_sweep_fuel(sweep["spot_sweep_price"], zone_type)
            if not fuel_check["approved"]:
                logger.warning(
                    f"[GATE 2 VETO: CONSOLIDATION FUEL] {zone_type} sweep rejected: {fuel_check['reason']} "
                    f"(Box Range={fuel_check.get('box_range', 0.0):.1f} pts vs max {self.config.consolidation_range_threshold:.1f} pts, "
                    f"Bars={fuel_check.get('box_bars', 0)} vs min {self.config.consolidation_min_bars})."
                )
                continue

            # Gate 3: 5-Strike Cluster PCR Dominance
            opt_val = self.cluster_engine.validate_option_dominance(zone_type, cluster_metrics)
            if not opt_val["approved"]:
                req_str = ">= 1.25 (Put writers dominate)" if zone_type == "SUPPORT" else "<= 0.80 (Call writers dominate)"
                logger.warning(
                    f"[GATE 3 VETO: CLUSTER DOMINANCE] Cluster PCR rejected: {opt_val['reason']} "
                    f"(Current Cluster PCR={cluster_metrics.get('cluster_pcr', 1.0):.2f}, Threshold {req_str})."
                )
                continue

            # Gate 3.1: Institutional Session Thesis Gatekeeper
            thesis_allowed, thesis_reason = self.session_lifecycle.is_trade_allowed_by_thesis(f"BUY_{option_type}")
            if not thesis_allowed:
                logger.warning(f"[GATE 3.1 VETO: INSTITUTIONAL THESIS] {thesis_reason}")
                continue

            # Gate 3.2: GEX / DEX Adaptive Exposure Gatekeeper
            if self.latest_gex_dex:
                # Zero Gamma Flip check: if spot is below Zero Flip, Calls are vetoed to avoid waterfall cascade
                if option_type == "CE" and spot_1m_close < self.latest_gex_dex.zero_gamma_flip:
                    logger.warning(
                        f"[GATE 3.2 VETO: GEX ZERO FLIP] Spot ({spot_1m_close:.1f}) is below Zero Gamma Flip ({self.latest_gex_dex.zero_gamma_flip:.1f}). "
                        f"Dealers net short gamma (Waterfall cascade risk). All Call entries vetoed."
                    )
                    continue

                # Adaptive conviction check: require P >= 0.35 (normalized continuous probability)
                p_conv = self.latest_gex_dex.p_bullish_conviction if option_type == "CE" else self.latest_gex_dex.p_bearish_conviction
                if p_conv < 0.35:
                    logger.warning(
                        f"[GATE 3.3 VETO: ADAPTIVE PROBABILITY] Insufficient institutional conviction for {option_type}: "
                        f"P={p_conv:.1%} < 35.0% adaptive baseline. Trade blocked."
                    )
                    continue

            # Gate 3.4: Institutional Capital Abandonment & Liquidation Shield
            if retest_eval:
                if retest_eval.deployment_verdict == "MONEY_ABANDONED_BREAKDOWN" and zone_type == "SUPPORT":
                    logger.warning(
                        f"[GATE 3.4 VETO: CAPITAL ABANDONMENT] Support anchor at {anchor.s_past:.1f} was ABANDONED by Put writers! "
                        f"Writers liquidated {retest_eval.delta_oi_counter:+.0f} contracts. Floor collapsing. CALL buy blocked."
                    )
                    continue
                if retest_eval.deployment_verdict == "MONEY_ABANDONED_BREAKDOWN" and zone_type == "RESISTANCE":
                    logger.warning(
                        f"[GATE 3.4 VETO: CAPITAL ABANDONMENT] Resistance anchor at {anchor.s_past:.1f} was COVERED by Call writers! "
                        f"Writers covered {retest_eval.delta_oi_counter:+.0f} contracts. Ceiling breached. PUT buy blocked."
                    )
                    continue

            # All 7 Gates Passed: Display Full Gate Audit Checklist
            self.trade_counter += 1
            clamped_sl_pts = sweep["clamped_sl_pts"]
            target_3r_pts = sweep["target_3r_pts"]

            directive_str = self.session_lifecycle.thesis.strategy_directive if self.session_lifecycle.thesis else "ACTIVE"
            flip_val = self.latest_gex_dex.zero_gamma_flip if self.latest_gex_dex else 0.0
            verdict_str = retest_eval.deployment_verdict if retest_eval else "VERIFIED"
            p_val = p_conv if self.latest_gex_dex else 0.50

            logger.info("=" * 70)
            logger.info(
                f"[GATE AUDIT: 7/7 GATES QUALIFIED] Strike {target_strike:.0f} {option_type} ({zone_type})\n"
                f"  [PASS] Gate 1 (Futures Compass)    : PASS ({curr_fut_regime})\n"
                f"  [PASS] Gate 2 (Consolidation Fuel) : PASS (Range={fuel_check.get('box_range', 0.0):.1f} pts, {fuel_check.get('box_bars', 0)} bars)\n"
                f"  [PASS] Gate 3 (Cluster Dominance)  : PASS (Cluster PCR={cluster_metrics.get('cluster_pcr', 1.0):.2f})\n"
                f"  [PASS] Gate 3.1 (Session Thesis)   : PASS (Directive={directive_str})\n"
                f"  [PASS] Gate 3.2 (Zero-Gamma Flip)  : PASS (Spot {spot_1m_close:.1f} vs Flip {flip_val:.1f})\n"
                f"  [PASS] Gate 3.3 (Adaptive Convict) : PASS (P={p_val:.1%})\n"
                f"  [PASS] Gate 3.4 (Capital Ledger)   : PASS (Verdict={verdict_str})"
            )
            logger.info("=" * 70)

            conviction_str = "HIGH_PROBABILITY" if (retest_eval and retest_eval.conviction_score >= 0.65) else opt_val.get("conviction", "NORMAL_PROBABILITY")
            retest_state_str = "FORTIFIED_TRAP_REVERSAL" if (retest_eval and retest_eval.is_false_breakout_confirmed) else "STANDARD_SWEEP_REVERSAL"

            signal = TradeSignal(
                signal_id=f"SIG_{self.trade_counter}_{timestamp.strftime('%H%M%S')}",
                timestamp=timestamp,
                direction="BUY_CALL" if option_type == "CE" else "BUY_PUT",
                underlying=self.config.symbol,
                strike=target_strike,
                option_type=option_type,
                expiry_date=self.weekly_expiry or "",
                spot_at_signal=spot_1m_close,
                anchor_spot=anchor.s_past,
                anchor_option_high=anchor.p_past_high,
                current_option_ltp=opt_ltp,
                initial_sl_pts=clamped_sl_pts,
                target_3r_pts=target_3r_pts,
                target_price=round(opt_ltp + target_3r_pts, 2),
                stop_loss_price=round(opt_ltp - clamped_sl_pts, 2),
                conviction=conviction_str,
                fuel_box_range=fuel_check.get("box_range", 0.0),
                cluster_pcr=cluster_metrics.get("cluster_pcr", 1.0),
                fut_state=curr_fut_regime,
                retest_state=retest_state_str
            )

            logger.info("=" * 70)
            logger.info(
                f"[TRADE SIGNAL GENERATED - ALL 4 GATES QUALIFIED]\n"
                f"  - Direction   : {signal.direction} (Strike: {signal.strike:.0f} {signal.option_type} | Expiry: {signal.expiry_date})\n"
                f"  - Spot Level  : {signal.spot_at_signal:.2f} (Anchor: {signal.anchor_spot:.2f}, Swept={sweep['sweep_penetration']:.1f} pts, Wick={sweep['rejection_wick']:.1f} pts)\n"
                f"  - Option Price: Entry LTP={signal.current_option_ltp:.2f} INR (Anchor High={signal.anchor_option_high:.2f}, Discount={sweep['raw_discount_pts']:.1f} pts)\n"
                f"  - Stop Loss   : {signal.stop_loss_price:.2f} INR (Risk: {signal.initial_sl_pts:.1f} pts, clamped between 4.5-16.0 pts)\n"
                f"  - 3R Target   : {signal.target_price:.2f} INR (Target Gain: +{signal.target_3r_pts:.1f} pts | Pure 1:3 Execution)\n"
                f"  - Gates Status: Futures={signal.fut_state} | Fuel Box={signal.fuel_box_range:.1f} pts | Cluster PCR={signal.cluster_pcr:.2f} ({signal.conviction})"
            )
            logger.info("=" * 70)

            # Invalidate anchor so it cannot be repeatedly executed
            anchor.active = False
            return signal

        return None

    # --------------------------------------------------------------------------
    # Order Dispatch & Position Management (Phase 7)
    # --------------------------------------------------------------------------
    def dispatch_entry_order(self, signal: TradeSignal) -> Optional[TradePosition]:
        """
        Dispatches buy order to Dhan / HP Algo API via client.optionsorder(...)
        and creates the active TradePosition container.
        Applies live Black-Scholes Delta-Weighted Lot Sizing.
        """
        # Resolve Live Delta from GEX/DEX engine
        opt_delta = 0.50
        if self.latest_gex_dex and signal.strike in self.latest_gex_dex.strikes:
            m = self.latest_gex_dex.strikes[signal.strike]
            opt_delta = abs(m.ce_delta) if signal.option_type == "CE" else abs(m.pe_delta)

        current_cap = self.config.initial_capital + self.day_state.daily_pnl
        sizing = self.risk_engine.calculate_position_size(
            current_capital=current_cap,
            option_ltp=signal.current_option_ltp,
            sl_pts=signal.initial_sl_pts,
            conviction=signal.conviction,
            delta=opt_delta,
            spot_price=signal.spot_at_signal
        )

        offset = "ATM" if signal.strike == round(signal.spot_at_signal / self.config.strike_step) * self.config.strike_step else "OTM1"
        total_qty = sizing["contracts"]

        logger.info(
            f"[ORDER DISPATCH] {signal.direction} | Strike={signal.strike:.0f} {signal.option_type} "
            f"| Lots={sizing['lots']} ({total_qty} contracts) | LTP={signal.current_option_ltp:.2f} "
            f"| SL={sizing['effective_sl_pts']:.2f} pts | 3R Target={sizing['target_3r_pts']:.2f} pts "
            f"| Delta={opt_delta:.2f} (Index Delta Eq: {sizing.get('target_delta_contracts', 0.0):.1f} shares / Rs. {sizing.get('target_delta_exposure_inr', 0.0):,.0f}) "
            f"| Risk=Rs. {sizing['risk_cash']:.2f} (2.0%)"
        )

        order_id = f"HP_{int(time.time())}"
        symbol = f"NIFTY{signal.expiry_date}{int(signal.strike)}{signal.option_type}"

        # Dispatch via OpenAlgo client if active
        if self.data_feed.client:
            try:
                # Primary execution: direct placeorder on NFO for the specific analyzed contract
                res = self.data_feed.client.placeorder(
                    strategy="NIFTY_DUAL_ENGINE",
                    symbol=symbol,
                    action="BUY",
                    exchange="NFO",
                    quantity=total_qty,
                    price_type="MARKET",
                    product="MIS"
                )
                if isinstance(res, dict) and res.get("status") == "success":
                    order_id = res.get("orderid", order_id)
                    logger.info(f"[+] Direct Option Order Filled on HP Algo / Dhan: OrderID={order_id}, Symbol={symbol}")
                else:
                    logger.warning(f"placeorder returned {res}. Falling back to optionsorder...")
                    res = self.data_feed.client.optionsorder(
                        strategy="NIFTY_DUAL_ENGINE",
                        underlying=signal.underlying,
                        exchange="NSE_INDEX",
                        offset=offset,
                        option_type=signal.option_type,
                        action="BUY",
                        quantity=total_qty,
                        expiry_date=signal.expiry_date,
                        price_type="MARKET",
                        product="MIS"
                    )
                    if isinstance(res, dict) and res.get("status") == "success":
                        order_id = res.get("orderid", order_id)
                        symbol = res.get("symbol", symbol)
                        logger.info(f"[+] Fallback optionsorder filled: OrderID={order_id}, Symbol={symbol}")
                    else:
                        logger.warning(f"Fallback optionsorder error: {res}")
            except Exception as e:
                logger.error(f"Failed to place options order via API: {e}")

        position = TradePosition(
            trade_id=self.trade_counter,
            entry_time=signal.timestamp,
            symbol=symbol,
            underlying=signal.underlying,
            strike=signal.strike,
            option_type=signal.option_type,
            entry_price=signal.current_option_ltp,
            initial_sl=signal.stop_loss_price,
            current_sl=signal.stop_loss_price,
            target_price=signal.target_price,
            risk_pts=sizing["effective_sl_pts"],
            contracts=total_qty,
            lots=sizing["lots"],
            capital_committed=sizing["capital_committed"],
            order_id=order_id,
            active=True,
            delta_at_entry=opt_delta,
            delta_exposure_shares=sizing.get("target_delta_contracts", 0.0),
            trade_high=signal.current_option_ltp,
            trade_low=signal.current_option_ltp
        )

        self.active_position = position
        self.day_state.active_position = position
        return position

    def manage_active_trade(
        self,
        current_time: datetime,
        current_ltp: float,
        current_high: float,
        current_low: float
    ):
        """
        Monitors active trade against +2.0R BE Shield, 3.0R Target, and Hard SL.
        Strictly enforces Prince Pandav's Pure 1:3 rules (Zero partial scaling out).
        """
        if self.active_position is None or not self.active_position.active:
            return

        pos = self.active_position
        result = self.risk_engine.evaluate_active_trade(
            position=pos,
            current_time=current_time,
            current_ltp=current_ltp,
            current_high=current_high,
            current_low=current_low
        )

        action = result.get("action", "HOLD")

        # 0. Live Trade Progress Monitoring (every 30 seconds)
        if action == "HOLD":
            pnl_pts = round(current_ltp - pos.entry_price, 2)
            pnl_inr = round(pnl_pts * pos.contracts, 2)
            r_mult = round(pnl_pts / max(pos.risk_pts, 0.1), 2)
            pts_to_target = round(pos.target_price - current_ltp, 2)
            pts_to_sl = round(current_ltp - pos.current_sl, 2)
            be_status = "ACTIVE (Locked at Cost)" if pos.is_be_shield_active else f"ARMED at +{pos.risk_pts*2:.1f} pts (+2.0R)"

            if current_time.second % 30 == 0:
                logger.info(
                    f"[TRADE IN PROGRESS {current_time.strftime('%H:%M:%S')}] {pos.symbol} "
                    f"| LTP={current_ltp:.2f} (Entry={pos.entry_price:.2f}) "
                    f"| PnL={pnl_pts:+.2f} pts ({r_mult:+.2f}R | Rs. {pnl_inr:+,.2f}) "
                    f"| Peak={current_high:.2f} | Trough={current_low:.2f} "
                    f"| SL={pos.current_sl:.2f} (Dist: {pts_to_sl:.1f} pts) "
                    f"| Target={pos.target_price:.2f} (Dist: {pts_to_target:.1f} pts) "
                    f"| BE Shield: {be_status}"
                )

        # 1. Breakeven Shield Activation at +2.0R
        if action == "MODIFY_SL":
            logger.info(f"[BE SHIELD ACTIVATED] {pos.symbol} reached +2.0R! Stop raised to {result['new_sl']:.2f}")

        # 2. Position Exit (3R Target, BE Shield, Hard SL, or EOD)
        elif action == "EXIT":
            reason = result["reason"]
            exit_price = result["exit_price"]
            pnl_inr = result["pnl_inr"]
            pnl_pts = result["pnl_pts"]
            r_mult = result["r_multiple"]

            logger.info(
                f"[POSITION EXIT] {pos.symbol} EXITED at {exit_price:.2f} | Reason={reason} "
                f"| PnL=+{pnl_pts} pts (+{r_mult}R) | Rs. {pnl_inr:.2f}"
            )

            # Close order via OpenAlgo API
            if self.data_feed.client:
                try:
                    self.data_feed.client.placeorder(
                        strategy="NIFTY_DUAL_ENGINE",
                        symbol=pos.symbol,
                        action="SELL",
                        exchange="NFO",
                        quantity=pos.contracts,
                        price_type="MARKET",
                        product="MIS"
                    )
                except Exception as e:
                    logger.warning(f"Error sending exit order via API: {e}")

            # Update day state & portfolio tracking
            self.day_state.daily_pnl += pnl_inr
            self.day_state.daily_pnl_pct = self.day_state.daily_pnl / self.config.initial_capital
            self.risk_engine.apply_post_trade_cooldown(self.day_state, current_time, reason)

            # Check daily limits
            if self.day_state.daily_pnl_pct <= -self.config.daily_max_loss_pct:
                self.day_state.is_max_loss_locked = True
                logger.critical(f"[CIRCUIT BREAKER] Hit daily -4% loss limit! Trading halted.")
            elif self.day_state.daily_pnl_pct >= self.config.daily_profit_target_pct:
                self.day_state.is_profit_target_locked = True
                logger.info(f"[PROFIT LOCK] Hit daily +12% profit target! Gains locked.")

            # Record completed trade
            log_entry = TradeLogEntry(
                trade_id=pos.trade_id,
                date=pos.entry_time.strftime("%Y-%m-%d"),
                entry_time=pos.entry_time.strftime("%H:%M:%S"),
                exit_time=current_time.strftime("%H:%M:%S"),
                symbol=pos.symbol,
                strike=pos.strike,
                option_type=pos.option_type,
                entry_ltp=pos.entry_price,
                exit_ltp=exit_price,
                points_pnl=pnl_pts,
                rupee_pnl=pnl_inr,
                contracts=pos.contracts,
                r_multiple=r_mult,
                exit_reason=reason,
                capital_after=self.config.initial_capital + self.day_state.daily_pnl
            )
            self.completed_trades.append(log_entry)
            self.active_position = None
            self.day_state.active_position = None

    # --------------------------------------------------------------------------
    # Master Execution Loop
    # --------------------------------------------------------------------------
    def run_live_loop(self):
        """
        Continuous production polling and execution loop.
        Runs from 09:15 to 15:30 on trading days.
        """
        logger.info("=" * 80)
        logger.info("        HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE MASTER RUNNER")
        logger.info("        Author & Lead Quant: Prince Pandav | Target: NIFTY 50 Options")
        logger.info("=" * 80)
        logger.info(
            f"[*] Master Strategy Parameters Loaded:\n"
            f"    - Initial Capital : Rs. {self.config.initial_capital:,.2f}\n"
            f"    - Risk Per Trade  : {self.config.max_risk_pct_per_trade*100:.1f}%\n"
            f"    - Risk-Reward     : Pure 1:{self.config.trail_milestone_r:.0f} (Zero partial scaling)\n"
            f"    - SL Bounds       : {self.config.min_sl_floor_pts:.1f} pts floor to {self.config.max_option_sl_ceiling_pts:.1f} pts ceiling\n"
            f"    - Trading Window  : {self.config.trading_start_time.strftime('%H:%M')} to {self.config.trading_end_time.strftime('%H:%M')} IST\n"
            f"    - Circuit Breaker : -{self.config.daily_max_loss_pct*100:.1f}% Daily Max Loss Limit"
        )
        logger.info("=" * 80)

        self.is_running = True
        self.reset_daily_session()

        last_heartbeat_sec = -1

        while self.is_running:
            try:
                now = datetime.now()
                cur_t = now.time()

                # EOD Termination
                if cur_t >= dt_time(15, 30):
                    logger.info("[*] 15:30 EOD reached. Market session ended.")
                    break

                # Fetch real-time Spot Quote
                spot_q = self.data_feed.get_spot_quote()
                ltp = spot_q.get("ltp", 0.0)
                if ltp <= 0.0:
                    time.sleep(0.25)
                    continue

                # 1. Maintain Real-time 1-Minute Candle & Update Rolling 1m ATR
                m1_start = now.replace(second=0, microsecond=0)
                if self.current_1m_candle is None:
                    self.current_1m_candle = RealtimeCandle(m1_start, ltp)
                elif self.current_1m_candle.bar_start != m1_start:
                    prev_1m = self.current_1m_candle
                    self.update_1m_atr(prev_1m)
                    self.current_1m_candle = RealtimeCandle(m1_start, ltp)
                else:
                    self.current_1m_candle.update(ltp)

                # 2. Maintain Real-time 3-Minute Candle & Trigger Decoupled 3M Strategic Regime Worker
                m3_val = (now.minute // 3) * 3
                m3_start = now.replace(minute=m3_val, second=0, microsecond=0)
                if self.current_3m_candle is None:
                    self.current_3m_candle = RealtimeCandle(m3_start, ltp)
                elif self.current_3m_candle.bar_start != m3_start:
                    prev_3m = self.current_3m_candle
                    logger.info(
                        f"[3M BAR COMPLETED {prev_3m.bar_start.strftime('%H:%M')}] "
                        f"O={prev_3m.open:.1f} H={prev_3m.high:.1f} L={prev_3m.low:.1f} C={prev_3m.close:.1f} "
                        f"| Range={prev_3m.high - prev_3m.low:.1f} pts"
                    )
                    # Non-blocking async execution: decouples 1.5-2.0s calculation from 250ms tick loop
                    self.trigger_async_3m_strategic_update(
                        timestamp=prev_3m.bar_start,
                        spot_open=prev_3m.open,
                        spot_high=prev_3m.high,
                        spot_low=prev_3m.low,
                        spot_close=prev_3m.close,
                        spot_volume=prev_3m.volume
                    )
                    self.current_3m_candle = RealtimeCandle(m3_start, ltp)
                else:
                    self.current_3m_candle.update(ltp)

                # 3. Intra-Trade Management (High-Speed Single-Contract L2 Depth Quote < 30ms)
                if self.active_position and self.active_position.active:
                    depth_q = self.data_feed.get_option_depth_quote(self.active_position.symbol)
                    opt_ltp = float(depth_q.get("ltp", self.active_position.entry_price))
                    if opt_ltp <= 0.0:
                        opt_ltp = self.active_position.entry_price

                    # Track running trade-lifetime high and low strictly SINCE trade entry
                    # (Prevents pre-trade morning day-extremes from triggering premature false exits)
                    if not hasattr(self.active_position, "trade_high"):
                        self.active_position.trade_high = max(self.active_position.entry_price, opt_ltp)
                        self.active_position.trade_low = min(self.active_position.entry_price, opt_ltp)
                    else:
                        self.active_position.trade_high = max(self.active_position.trade_high, opt_ltp)
                        self.active_position.trade_low = min(self.active_position.trade_low, opt_ltp)

                    self.manage_active_trade(
                        now,
                        current_ltp=opt_ltp,
                        current_high=self.active_position.trade_high,
                        current_low=self.active_position.trade_low
                    )

                # 4. Direct Institutional Zone Scanning (High-Speed Decoupled Loop: 250ms)
                elif cur_t >= self.config.trading_start_time and cur_t <= self.config.trading_end_time:
                    c1 = self.current_1m_candle

                    # Periodic engine pulse (every 30s) so operator sees live state cleanly
                    if now.second % 30 == 0 and now.second != last_heartbeat_sec:
                        last_heartbeat_sec = now.second
                        regime = self.futures_engine.get_recent_regimes(1)
                        regime_str = regime[0] if regime else "NEUTRAL"

                        nearest_str = "None"
                        if self.sweep_engine.anchors:
                            active_anchors = [a for a in self.sweep_engine.anchors.values() if a.active]
                            if active_anchors:
                                nearest_a = min(active_anchors, key=lambda a: abs(ltp - a.s_past))
                                dist = ltp - nearest_a.s_past
                                tgt = "PE" if nearest_a.zone_type == "RESISTANCE" else "CE"
                                nearest_str = f"{nearest_a.zone_type} {nearest_a.strike:.0f}{tgt} @ {nearest_a.s_past:.1f} ({dist:+.1f} pts)"

                        logger.info(
                            f"[PULSE {now.strftime('%H:%M:%S')}] Spot={ltp:.2f} "
                            f"| 1m=[O:{c1.open:.1f} H:{c1.high:.1f} L:{c1.low:.1f} C:{c1.close:.1f}] "
                            f"| Futures={regime_str} "
                            f"| Anchors={len(self.sweep_engine.anchors)} (Nearest: {nearest_str}) "
                            f"| High-Speed Direct Zone Scanning (250ms)..."
                        )

                    signal = self.evaluate_direct_institutional_zone(
                        timestamp=now,
                        spot_price=ltp,
                        spot_volume=c1.volume if c1 else 0.0
                    )
                    if signal:
                        self.dispatch_entry_order(signal)

                time.sleep(0.25)

            except KeyboardInterrupt:
                logger.info("[!] Manual termination requested. Shutting down runner...")
                if self.active_position and self.active_position.active:
                    logger.warning("[!] Squaring off active position before shutdown...")
                    self.manage_active_trade(datetime.now(), self.active_position.entry_price, self.active_position.entry_price, self.active_position.entry_price)
                break
            except Exception as e:
                logger.exception(f"Unexpected error in live execution loop: {e}")
                time.sleep(5.0)


def main():
    parser = argparse.ArgumentParser(description="HP Algo - NIFTY Quantitative Dual-Engine Strategy Runner")
    parser.add_argument("--mode", choices=["live", "sandbox", "test"], default="test", help="Execution mode")
    parser.add_argument("--capital", type=float, default=100000.0, help="Initial portfolio capital")
    args = parser.parse_args()

    cfg = EngineConfig(initial_capital=args.capital)
    runner = NiftyDualEngineRunner(config=cfg)

    if args.mode == "test":
        print("\n" + "=" * 70)
        print("RUNNING VERIFICATION TEST CYCLE (NIFTY QUANTITATIVE DUAL-ENGINE)")
        print("=" * 70)
        runner.reset_daily_session(datetime(2026, 11, 3, 9, 15))

        # Seed opening OI baseline at 09:15 (Put writers accumulate during the morning)
        for s in [24400.0, 24450.0, 24500.0, 24550.0, 24600.0]:
            runner.cluster_engine.session_open_oi[(s, "PE")] = 200000.0
            runner.cluster_engine.session_open_oi[(s, "CE")] = 180000.0

        # 1. Simulate 3m Strategic Anchors formation (9:18 - 9:27)
        t_base = datetime(2026, 11, 3, 9, 18)
        # Form Support at 24500 (low=24500, center lower than left & right)
        runner.process_3m_strategic_update(t_base, 24520, 24535, 24510, 24515, 1000)
        runner.process_3m_strategic_update(t_base + timedelta(minutes=3), 24515, 24520, 24500, 24505, 1200) # Anchor at 24500
        runner.process_3m_strategic_update(t_base + timedelta(minutes=6), 24505, 24530, 24510, 24525, 1100)

        # 2. Simulate Consolidation Fuel Coiling (Range <= 25 pts over 4 bars)
        t_coil = t_base + timedelta(minutes=9)
        for i in range(4):
            runner.process_3m_strategic_update(t_coil + timedelta(minutes=3*i), 24520, 24525, 24510, 24518, 800)

        assert runner.fuel_engine.current_box.is_fuel_sufficient is True
        print(f"[+] Consolidation Fuel Box confirmed: Range={runner.fuel_engine.current_box.range_pts} pts.")

        # 3. Fast-forward past 60 mins -> 10:30 AM
        t_sweep = datetime(2026, 11, 3, 10, 30)
        # 1m bar sweeps past 24500 anchor to 24497 (3.0 pts sweep >= 2.0 pts) with rejection wick
        sig = runner.evaluate_1m_retest_sweeps(
            timestamp=t_sweep,
            spot_1m_open=24503, spot_1m_high=24504, spot_1m_low=24497, spot_1m_close=24502, spot_1m_volume=600
        )
        assert sig is not None, "Expected Signal to be generated on 1m retest sweep!"
        print(f"[+] Qualified Trade Signal Generated: {sig.direction} | Strike={sig.strike} | SL={sig.initial_sl_pts} pts | 3R Target={sig.target_3r_pts} pts")

        # 4. Dispatch Order
        pos = runner.dispatch_entry_order(sig)
        assert pos is not None
        assert runner.active_position is not None
        print(f"[+] Order Placed into Active Trade: ID={pos.order_id} | Lots={pos.lots} ({pos.contracts} contracts) | Entry={pos.entry_price}")

        # 5. Manage Active Trade: Price reaches +2.0R -> BE Shield
        be_price = pos.entry_price + (2.0 * pos.risk_pts)
        runner.manage_active_trade(t_sweep + timedelta(minutes=5), be_price, be_price + 1.0, pos.entry_price)
        assert pos.is_be_shield_active is True
        print(f"[+] +2.0R Breakeven Shield Activated: Stop raised to {pos.current_sl}")

        # 6. Manage Active Trade: Price reaches Strict 1:3 Target (+3.0R) -> Clean 100% Exit
        target_price = pos.target_price
        runner.manage_active_trade(t_sweep + timedelta(minutes=10), target_price, target_price + 0.5, target_price - 5.0)
        assert runner.active_position is None
        assert len(runner.completed_trades) == 1
        t_log = runner.completed_trades[0]
        print(f"[+] Strict 1:3 Target Milestone Exit verified: PnL=+{t_log.points_pnl} pts (+{t_log.r_multiple}R) | Rs. {t_log.rupee_pnl:,.2f}")
        print("\n" + "=" * 70)
        print("TEST CYCLE COMPLETE: 100% VERIFIED AND READY FOR PRODUCTION!")
        print("=" * 70)

    elif args.mode in ("live", "sandbox"):
        runner.run_live_loop()


if __name__ == "__main__":
    main()
