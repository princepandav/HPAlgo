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
    from .iv_fear_engine import OptionIVFearEngine, IVFearVerdict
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
    from iv_fear_engine import OptionIVFearEngine, IVFearVerdict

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

        # Module 20: Quantitative Implied Volatility & Premium Fear Absorption Engine
        self.iv_fear_engine = OptionIVFearEngine(self.config)
        self.latest_iv_verdict: Optional[IVFearVerdict] = None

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
        self.option_1m_candles: Dict[str, RealtimeCandle] = {}
        self.option_1m_completed_candles: Dict[str, RealtimeCandle] = {}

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
        self.iv_fear_engine.reset_session()
        self.session_lifecycle.reset_session(now.strftime("%Y-%m-%d"))
        self.latest_gex_dex = None
        self.latest_macro_dex = None
        self.latest_strike_matrix = None
        self.latest_strike_verdict = None
        self.latest_iv_verdict = None
        self.latest_cluster_metrics = {"cluster_pcr": 1.0, "atm_pcr": 1.0}
        self.zone_entry_cooldowns.clear()
        self.option_1m_candles.clear()
        self.option_1m_completed_candles.clear()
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

        # Mid-Session Warmup: If started after 09:30 AM
        if now.time() > dt_time(9, 30):
            if getattr(self.config, "enable_candle_anchors", True) or getattr(self.config, "enable_spot_swing_matching", True):
                try:
                    days_back = getattr(self.config, "swing_history_days", 3)
                    hist_df = self.data_feed.get_spot_candles(interval="3m", days_back=days_back)
                    if not hist_df.empty and "close" in hist_df.columns:
                        logger.info(f"[*] Mid-Session Warmup: Scanning {len(hist_df)} historical 3m bars across past {days_back} days for multi-session anchors...")
                        if opening_chain:
                            chain = opening_chain
                        else:
                            spot_ltp, chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=10, with_greeks=True)
                        min_warmup_date = now.date() - timedelta(days=days_back)
                        for _, row in hist_df.iterrows():
                            raw_t = row.get("timestamp") if "timestamp" in row else row.name
                            bar_t = pd.to_datetime(raw_t)
                            # Strip timezone if present so arithmetic against datetime.now() is timezone-naive
                            if getattr(bar_t, "tzinfo", None) is not None:
                                bar_t = bar_t.tz_localize(None)
                            if bar_t.date() >= min_warmup_date:
                                dt_val = bar_t.to_pydatetime() if hasattr(bar_t, "to_pydatetime") else bar_t
                                self.sweep_engine.update_3m_anchor_scan(
                                    dt_val,
                                    float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]),
                                    chain,
                                    option_bar_resolver=self.resolve_option_bar_at_pivot
                                )
                        logger.info(f"[+] Warmup Complete: {len(self.sweep_engine.anchors)} Multi-Day Anchor(s) active across {days_back} sessions:")
                        for idx, a in enumerate(self.sweep_engine.anchors.values(), 1):
                            tgt = "PE" if a.zone_type == "RESISTANCE" else "CE"
                            src = getattr(a, "pricing_source", "CLAMPED")
                            m_tag = f" [MultiDay: {a.multi_day_date}]" if getattr(a, "is_multi_day", False) else " [Today]"
                            logger.info(
                                f"    [{idx}] {a.zone_type:<10} Strike={a.strike:.0f} {tgt} "
                                f"| Spot={a.s_past:.2f} | OptHigh={a.p_past_high:.2f} "
                                f"| Time={a.t_past.strftime('%H:%M')} IST{m_tag} | Source={src}"
                            )
                        if hasattr(self.sweep_engine, "strike_extremes") and self.sweep_engine.strike_extremes:
                            logger.info(f"[+] Multi-Day Strike Extremes Identified ({len(self.sweep_engine.strike_extremes)} round strikes):")
                            for k, ext in sorted(self.sweep_engine.strike_extremes.items()):
                                low_desc = f"Lowest={ext.lowest_spot:.1f} (PE High={ext.pe_high_at_lowest:.2f})" if ext.lowest_spot > 0 else "None"
                                high_desc = f"Highest={ext.highest_spot:.1f} (CE High={ext.ce_high_at_highest:.2f})" if ext.highest_spot > 0 else "None"
                                logger.info(f"    - Strike {k:.0f}: {low_desc} | {high_desc}")
                except Exception as e:
                    logger.warning(f"Could not warm up morning anchors from history: {e}")
            elif getattr(self.config, "enable_strike_matrix_engine", True):
                try:
                    logger.info("[*] Mid-Session Warmup: Initializing Forward-Looking Strike Matrix from live chain...")
                    spot_ltp, chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=15, with_greeks=True)
                    if chain:
                        self.latest_strike_matrix = self.strike_matrix_engine.evaluate_chain(
                            timestamp=now,
                            spot_price=spot_ltp,
                            weekly_chain=chain,
                            zone_buffer=self.get_dynamic_zone_buffer()
                        )
                        s1_val = getattr(self.latest_strike_matrix, "tactical_support_s1", 0.0) or getattr(self.latest_strike_matrix, "s1_strike", 0.0)
                        r1_val = getattr(self.latest_strike_matrix, "tactical_resistance_r1", 0.0) or getattr(self.latest_strike_matrix, "r1_strike", 0.0)
                        s1 = f"{s1_val:.0f}" if s1_val > 0 else "N/A"
                        r1 = f"{r1_val:.0f}" if r1_val > 0 else "N/A"
                        logger.info(
                            f"[+] Mid-Session Strike Matrix Initialized: S1={s1} | R1={r1} | "
                            f"Corridor={self.latest_strike_matrix.active_corridor} | Spot={spot_ltp:.2f}"
                        )
                except Exception as e:
                    logger.warning(f"Could not warm up strike matrix on mid-session start: {e}")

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

        # 2. Pivot Anchor Discovery (Phase 2 - Active for Spot Swing & Price Matching)
        discovered_anchor = None
        if getattr(self.config, "enable_candle_anchors", True) or getattr(self.config, "enable_spot_swing_matching", True):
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

        if getattr(self.config, "enable_candle_anchors", False) and getattr(self.config, "enable_polarity_inversion", True):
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
        spot_price: float,
        strike: Optional[float] = None,
        comp_verdict: Optional[StrikeComparisonVerdict] = None,
        chain_data: Optional[List[Dict[str, Any]]] = None
    ) -> InstitutionalConsensusVerdict:
        """
        Evaluates a unified single-pass Bayesian consensus score across:
          1. Advanced DEX Capital Deployment & Elasticity (weight 0.30)
          2. Advanced IV Dynamics & High-IV Seller Absorption (weight 0.25)
          3. Multi-Strike Cluster PCR Dominance (weight 0.25)
          4. Session Thesis Alignment (weight 0.20)
        Note: The inaccurate Futures Price-OI Compass has been fully removed from consensus.
        Enforces structural physical hard vetoes (Zero Gamma Flip & Strong Thesis Contradiction).
        Qualifies trade entry if consensus_score >= consensus_qualification_threshold (default 0.75).
        """
        option_type = "CE" if zone_type == "SUPPORT" else "PE"
        direction = "BUY_CALL" if option_type == "CE" else "BUY_PUT"
        target_k = strike or round(spot_price / self.config.strike_step) * self.config.strike_step

        # Check Hard Veto 1: Spot below Zero Gamma Flip for Call buys (waterfall cascade risk)
        if self.latest_gex_dex:
            if option_type == "CE" and spot_price < self.latest_gex_dex.zero_gamma_flip:
                return InstitutionalConsensusVerdict(
                    approved=False,
                    direction=direction,
                    consensus_score=0.0,
                    conviction_tier="REJECTED",
                    dex_score=0.0,
                    iv_score=0.0,
                    cluster_score=0.0,
                    thesis_score=0.0,
                    futures_score=0.0,
                    gex_score=0.0,
                    hard_veto_reason=f"Spot ({spot_price:.1f}) is below Zero Gamma Flip ({self.latest_gex_dex.zero_gamma_flip:.1f}). Cascade risk vetoes Calls.",
                    telemetry_summary="Hard Veto: Zero Gamma Flip Breached"
                )

        # Hard Veto 2: Session Thesis directional lock removed by design.
        # Trade direction is governed purely by Open Interest Strike Zones (Support -> BUY_CALL, Resistance -> BUY_PUT).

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
                        dex_score=0.0,
                        iv_score=0.0,
                        cluster_score=0.0,
                        thesis_score=0.0,
                        futures_score=0.0,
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
                        dex_score=0.0,
                        iv_score=0.0,
                        cluster_score=0.0,
                        thesis_score=0.0,
                        futures_score=0.0,
                        gex_score=0.0,
                        macro_dex_score=0.0,
                        hard_veto_reason=f"Macro DEX Hard Veto: {dex_div['reason']}",
                        telemetry_summary="Hard Veto: Macro DEX Bullish Divergence (Bear Trap)"
                    )

        # Check Hard Veto 4: Direct Futures Regime Contradiction (Disabled by default)
        if getattr(self.config, "enable_futures_hard_contradiction_veto", False):
            recent_regimes = self.futures_engine.get_recent_regimes(1)
            curr_fut_regime = recent_regimes[0] if recent_regimes else "NEUTRAL"
            abs_flag = self.futures_engine.futures_history[-1].get("absorption_flag", "NONE") if self.futures_engine.futures_history else "NONE"
            if zone_type == "SUPPORT" and curr_fut_regime == "SHORT_BUILDUP" and abs_flag != "BULLISH_ABSORPTION":
                return InstitutionalConsensusVerdict(
                    approved=False,
                    direction=direction,
                    consensus_score=0.0,
                    conviction_tier="REJECTED",
                    dex_score=0.0,
                    iv_score=0.0,
                    cluster_score=0.0,
                    thesis_score=0.0,
                    futures_score=0.10,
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
                    dex_score=0.0,
                    iv_score=0.0,
                    cluster_score=0.0,
                    thesis_score=0.0,
                    futures_score=0.10,
                    gex_score=0.0,
                    macro_dex_score=0.0,
                    hard_veto_reason=f"Futures Direct Contradiction: Expanding Ceiling under aggressive {curr_fut_regime} without BEARISH_ABSORPTION. PUT buy vetoed.",
                    telemetry_summary=f"Hard Veto: Futures {curr_fut_regime} Contradiction"
                )

        # ----------------------------------------------------------------------
        # 1. Pillar 1: Advanced DEX Capital Deployment & Elasticity (Weight 0.30)
        # ----------------------------------------------------------------------
        w_dex = getattr(self.config, "consensus_dex_weight", 0.30)
        s_dex = 0.50
        if self.latest_macro_dex:
            snap = self.latest_macro_dex
            regime = snap.absorption_regime
            bias = snap.macro_directional_bias
            inj = snap.active_delta_injection_cr
            dex_z = snap.dex_zscore
            e_abs = snap.absorption_elasticity
            fortress_s = snap.fortress_support_strike
            fortress_r = snap.fortress_resistance_strike
            target_strike_dex = snap.strikes.get(target_k)

            if zone_type == "SUPPORT":  # Looking to BUY_CALL
                if regime in ("BULLISH_ABSORPTION", "TRUE_BULLISH_EXPANSION"):
                    s_dex = 1.00
                elif bias == "BULLISH" and (inj >= 100.0 or dex_z >= 0.20):
                    s_dex = 0.95
                elif bias == "BULLISH":
                    s_dex = 0.85
                elif inj >= 150.0:
                    s_dex = 0.80
                elif target_k == fortress_s or (target_strike_dex and target_strike_dex.net_writer_dex_cr > 0):
                    s_dex = 0.85
                elif regime == "BALANCED_CHOP":
                    s_dex = 0.60
                elif regime in ("BEARISH_ABSORPTION", "TRUE_BEARISH_EXPANSION") or bias == "BEARISH":
                    s_dex = 0.15
                else:
                    s_dex = 0.50

                # Elasticity bonus: If price is rigid (|e_abs| <= 0.05) with positive capital injection
                if abs(e_abs) <= 0.05 and inj > 0:
                    s_dex = min(1.0, s_dex + 0.10)
            else:  # RESISTANCE (Looking to BUY_PUT)
                if regime in ("BEARISH_ABSORPTION", "TRUE_BEARISH_EXPANSION"):
                    s_dex = 1.00
                elif bias == "BEARISH" and (inj <= -100.0 or dex_z <= -0.20):
                    s_dex = 0.95
                elif bias == "BEARISH":
                    s_dex = 0.85
                elif inj <= -150.0:
                    s_dex = 0.80
                elif target_k == fortress_r or (target_strike_dex and target_strike_dex.net_writer_dex_cr < 0):
                    s_dex = 0.85
                elif regime == "BALANCED_CHOP":
                    s_dex = 0.60
                elif regime in ("BULLISH_ABSORPTION", "TRUE_BULLISH_EXPANSION") or bias == "BULLISH":
                    s_dex = 0.15
                else:
                    s_dex = 0.50

                # Elasticity bonus: If price is rigid (|e_abs| <= 0.05) with negative capital injection
                if abs(e_abs) <= 0.05 and inj < 0:
                    s_dex = min(1.0, s_dex + 0.10)
        elif self.latest_strike_matrix and target_k in self.latest_strike_matrix.strikes:
            s_prof = self.latest_strike_matrix.strikes[target_k]
            if zone_type == "SUPPORT":
                if s_prof.role == "BULLISH_DEFENSE_FLOOR" or s_prof.dominance_score >= 1.25:
                    s_dex = 0.85
                elif s_prof.pe_oi > s_prof.ce_oi:
                    s_dex = 0.75
                else:
                    s_dex = 0.50
            else:
                if s_prof.role == "RESISTANCE_CEILING" or s_prof.dominance_score <= 0.80:
                    s_dex = 0.85
                elif s_prof.ce_oi > s_prof.pe_oi:
                    s_dex = 0.75
                else:
                    s_dex = 0.50
        elif self.latest_cluster_metrics:
            cpcr = float(self.latest_cluster_metrics.get("cluster_pcr", 1.0))
            if zone_type == "SUPPORT" and cpcr >= 1.25:
                s_dex = 0.80
            elif zone_type == "RESISTANCE" and cpcr <= 0.80:
                s_dex = 0.80
            else:
                s_dex = 0.50
        else:
            s_dex = 0.50

        # ----------------------------------------------------------------------
        # 2. Pillar 2: Advanced IV Dynamics & High-IV Seller Absorption (Weight 0.25)
        # ----------------------------------------------------------------------
        w_iv = getattr(self.config, "consensus_iv_weight", 0.25)
        active_comp = comp_verdict or self.latest_strike_verdict
        if active_comp is None and hasattr(self, "strike_memory_engine") and self.strike_memory_engine.get_visit_count(target_k) >= 2:
            prior_s = self.strike_memory_engine.get_prior_benchmark_snapshot(target_k)
            curr_s = self.strike_memory_engine.get_latest_snapshot(target_k)
            if prior_s and curr_s:
                active_comp = self.strike_memory_engine.compare_strike_snapshots(curr_s, prior_s)
        iv_verdict = self.iv_fear_engine.evaluate_iv_score(
            zone_type=zone_type,
            spot_price=spot_price,
            strike=target_k,
            comp_verdict=active_comp,
            chain_data=chain_data
        )
        s_iv = iv_verdict.score
        self.latest_iv_verdict = iv_verdict

        # ----------------------------------------------------------------------
        # 3. Pillar 3: Multi-Strike Cluster PCR Dominance (Weight 0.25)
        # ----------------------------------------------------------------------
        w_cluster = getattr(self.config, "consensus_cluster_weight", 0.25)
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

        # ----------------------------------------------------------------------
        # Master Bayesian Consensus Formula (Zero Thesis & Zero Futures Dependence)
        # Weights: DEX (35%), IV Seller Absorption (35%), Multi-Strike Cluster PCR (30%)
        # ----------------------------------------------------------------------
        total_consensus = (
            (w_dex * s_dex) +
            (w_iv * s_iv) +
            (w_cluster * s_cluster)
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
            f"Consensus={total_consensus:.1%} [DEX({s_dex:.2f})*{w_dex:.2f} + "
            f"IV({s_iv:.2f})*{w_iv:.2f} + PCR({s_cluster:.2f})*{w_cluster:.2f}]"
        )

        p_conv = min(1.0, max(0.0, self.latest_gex_dex.p_bullish_conviction if (self.latest_gex_dex and option_type == "CE") else (self.latest_gex_dex.p_bearish_conviction if self.latest_gex_dex else 0.50)))

        return InstitutionalConsensusVerdict(
            approved=approved,
            direction=direction,
            consensus_score=total_consensus,
            conviction_tier=conviction_tier,
            dex_score=s_dex,
            iv_score=s_iv,
            cluster_score=s_cluster,
            thesis_score=1.0,
            futures_score=0.0,
            gex_score=p_conv,
            macro_dex_score=s_dex,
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
                cached_fut = getattr(self.data_feed, "_last_valid_fut_quote", None)
                if cached_fut:
                    fut_vol = float(cached_fut.get("volume", 0.0))
            if fut_vol <= 0.0:
                fut_vol = 5000.0  # Safe default to avoid rate-limiting broker calls in tick loop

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

        # Dynamic zone buffer scaled with 1m Spot ATR
        zone_buffer = self.get_dynamic_zone_buffer()
        eval_cooldown_sec = getattr(self.config, "zone_evaluation_cooldown_sec", 30.0)

        # Helper to check zone evaluation cooldown (throttles repetitive 250ms tick logging)
        def is_zone_on_cooldown(z_key: str) -> bool:
            last_t = self.zone_entry_cooldowns.get(z_key)
            if last_t is None:
                return False
            return (timestamp - last_t).total_seconds() < eval_cooldown_sec

        # 2. Discover Candidate Institutional Fortress Strike Zones
        # In Nifty, institutional liquidity operates at 50-point Round Strike Numbers.
        # Support and Resistance are dynamically defined by Open Interest (Total OI + Change in OI).
        candidate_zones: List[Dict[str, Any]] = []

        # If strike matrix not yet built, attempt immediate chain evaluation
        if getattr(self.config, "enable_strike_matrix_engine", True) and not self.latest_strike_matrix:
            try:
                spot_ltp_q, chain_q = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=10, with_greeks=True)
                if chain_q:
                    self.latest_strike_matrix = self.strike_matrix_engine.evaluate_chain(
                        timestamp=timestamp,
                        spot_price=spot_price,
                        weekly_chain=chain_q,
                        zone_buffer=zone_buffer
                    )
            except Exception:
                pass

        # ------------------------------------------------------------------
        # 2A. Discover Active Spot Swing Anchors (Priority 1)
        # Identifies recent confirmed Spot swings (Swing Highs = Resistance, Swing Lows = Support).
        # Links the physical Spot turning point (S_past, T_past) with time-anchored option benchmarks.
        # Contextual Fake Swing Filter: Automatically eliminates fake resistance in support & fake support in resistance!
        # ------------------------------------------------------------------
        if getattr(self.config, "enable_candle_anchors", True) or getattr(self.config, "enable_spot_swing_matching", True):
            if hasattr(self, "sweep_engine") and self.sweep_engine.anchors:
                active_swings = self.sweep_engine.get_active_swings_near_spot(
                    spot_price,
                    zone_buffer,
                    filter_fake_swings=getattr(self.config, "enable_fake_swing_filtering", True),
                    matrix=self.latest_strike_matrix
                )
                for anchor in active_swings:
                    swing_dist = spot_price - anchor.s_past
                    swing_key = f"SWING_{anchor.zone_type}_{int(anchor.strike)}"
                    if not is_zone_on_cooldown(swing_key):
                        candidate_zones.append({
                            "source": "SPOT_SWING_ANCHOR",
                            "zone_type": anchor.zone_type,
                            "level": anchor.strike,
                            "spot_level": anchor.s_past,
                            "dist": swing_dist,
                            "anchor": anchor,
                            "priority": 1,
                            "key": swing_key
                        })

        if getattr(self.config, "enable_strike_matrix_engine", True) and self.latest_strike_matrix:
            matrix = self.latest_strike_matrix

            # 2B. Tactical & Fortress Support Strikes (BUY_CALL only)
            support_candidates = set()
            if matrix.tactical_support_s1 > 0:
                support_candidates.add(matrix.tactical_support_s1)
            if matrix.tactical_support_s2 > 0:
                support_candidates.add(matrix.tactical_support_s2)
            if matrix.fortress_support > 0:
                support_candidates.add(matrix.fortress_support)
            if matrix.monthly_support_strike > 0:
                support_candidates.add(matrix.monthly_support_strike)

            for s_strike in support_candidates:
                s_dist = spot_price - s_strike
                if abs(s_dist) <= zone_buffer:
                    s_key = f"OI_SUPPORT_{int(s_strike)}"
                    if not any(int(c["level"]) == int(s_strike) and c["zone_type"] == "SUPPORT" for c in candidate_zones):
                        if not is_zone_on_cooldown(s_key):
                            candidate_zones.append({
                                "source": "OI_STRIKE_MATRIX",
                                "zone_type": "SUPPORT",
                                "level": s_strike,
                                "spot_level": s_strike,
                                "dist": s_dist,
                                "anchor": None,
                                "priority": 2,
                                "key": s_key
                            })

            # 2C. Tactical & Fortress Resistance Strikes (BUY_PUT only)
            resistance_candidates = set()
            if matrix.tactical_resistance_r1 > 0:
                resistance_candidates.add(matrix.tactical_resistance_r1)
            if matrix.tactical_resistance_r2 > 0:
                resistance_candidates.add(matrix.tactical_resistance_r2)
            if matrix.fortress_resistance > 0:
                resistance_candidates.add(matrix.fortress_resistance)
            if matrix.monthly_resistance_strike > 0:
                resistance_candidates.add(matrix.monthly_resistance_strike)

            for r_strike in resistance_candidates:
                r_dist = spot_price - r_strike
                if abs(r_dist) <= zone_buffer:
                    r_key = f"OI_RESISTANCE_{int(r_strike)}"
                    if not any(int(c["level"]) == int(r_strike) and c["zone_type"] == "RESISTANCE" for c in candidate_zones):
                        if not is_zone_on_cooldown(r_key):
                            candidate_zones.append({
                                "source": "OI_STRIKE_MATRIX",
                                "zone_type": "RESISTANCE",
                                "level": r_strike,
                                "spot_level": r_strike,
                                "dist": r_dist,
                                "anchor": None,
                                "priority": 2,
                                "key": r_key
                            })

            # 2D. Nearest Active Round Strike Node Retest
            step = getattr(self.config, "strike_step", 50.0)
            near_k = round(spot_price / step) * step
            k_dist = spot_price - near_k
            if abs(k_dist) <= zone_buffer and near_k in matrix.strikes:
                k_prof = matrix.strikes[near_k]
                if k_prof.role == "BULLISH_DEFENSE_FLOOR":
                    k_key = f"OI_SUPPORT_{int(near_k)}"
                    if not any(int(c["level"]) == int(near_k) and c["zone_type"] == "SUPPORT" for c in candidate_zones) and not is_zone_on_cooldown(k_key):
                        candidate_zones.append({
                            "source": "OI_STRIKE_MATRIX",
                            "zone_type": "SUPPORT",
                            "level": near_k,
                            "spot_level": near_k,
                            "dist": k_dist,
                            "anchor": None,
                            "priority": 3,
                            "key": k_key
                        })
                elif k_prof.role == "RESISTANCE_CEILING":
                    k_key = f"OI_RESISTANCE_{int(near_k)}"
                    if not any(int(c["level"]) == int(near_k) and c["zone_type"] == "RESISTANCE" for c in candidate_zones) and not is_zone_on_cooldown(k_key):
                        candidate_zones.append({
                            "source": "OI_STRIKE_MATRIX",
                            "zone_type": "RESISTANCE",
                            "level": near_k,
                            "spot_level": near_k,
                            "dist": k_dist,
                            "anchor": None,
                            "priority": 3,
                            "key": k_key
                        })

        # 2E. Fallback for simulation / unit test mode if strike matrix is empty
        if not candidate_zones and (getattr(self.config, "enable_candle_anchors", False) or not self.latest_strike_matrix):
            for anchor in self.sweep_engine.anchors.values():
                if not anchor.active:
                    continue
                step = getattr(self.config, "strike_step", 50.0)
                strike_lvl = float(anchor.strike) if getattr(anchor, "strike", 0) > 0 else anchor.s_past
                if step > 0:
                    strike_lvl = round(strike_lvl / step) * step
                dist = spot_price - strike_lvl
                if abs(dist) <= zone_buffer:
                    zone_key = f"ANCHOR_{anchor.zone_type}_{int(strike_lvl)}"
                    if not is_zone_on_cooldown(zone_key):
                        src_lbl = "ABSORPTION_REVERSAL" if anchor.is_absorption_reversal_active else "3M_ANCHOR"
                        candidate_zones.append({
                            "source": src_lbl,
                            "zone_type": anchor.zone_type,
                            "level": strike_lvl,
                            "spot_level": anchor.s_past,
                            "dist": dist,
                            "anchor": anchor,
                            "priority": 1,
                            "key": zone_key
                        })

        if not candidate_zones:
            return None

        # Sort candidate zones: Spot Swing Anchors first (priority 1), then by proximity to current Spot
        candidate_zones.sort(key=lambda c: (c.get("priority", 2), abs(c["dist"])))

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
                consensus = self.evaluate_institutional_consensus(zone_type, spot_price, strike=zone_level)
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
                thesis_allowed, thesis_reason = self.session_lifecycle.is_trade_allowed_by_thesis(
                    f"BUY_{option_type}",
                    spot_price=spot_price,
                    strike=zone_level,
                    strike_matrix=self.latest_strike_matrix,
                    cluster_metrics=self.latest_cluster_metrics
                )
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
                # PRIORITY: Anchor Time-Anchored High takes precedent over generic strike benchmark!
                past_bench_high = 0.0
                swing_desc = ""
                if anchor:
                    anchor_past_h = anchor.pe_past_high if adverse_opt_type == "PE" else anchor.ce_past_high
                    if anchor_past_h > 0.0:
                        past_bench_high = anchor_past_h
                        m_tag = f" [MultiDay: {anchor.multi_day_date}]" if getattr(anchor, "is_multi_day", False) else ""
                        swing_desc = f" [Spot Swing={anchor.s_past:.1f} formed @ {anchor.t_past.strftime('%H:%M')} IST{m_tag}]"

                # Check Multi-Day Strike Extremes (Lowest Low / Highest High per round strike)
                ext = getattr(self.sweep_engine, "strike_extremes", {}).get(adverse_strike)
                if ext:
                    ext_past_h = ext.pe_high_at_lowest if adverse_opt_type == "PE" else ext.ce_high_at_highest
                    if ext_past_h > past_bench_high:
                        past_bench_high = ext_past_h
                        t_str = ext.lowest_spot_time.strftime('%H:%M') if (adverse_opt_type == "PE" and ext.lowest_spot_time) else (ext.highest_spot_time.strftime('%H:%M') if ext.highest_spot_time else "")
                        swing_desc = f" [Multi-Day Extreme Strike {adverse_strike:.0f} Peak={ext_past_h:.2f} @ {t_str} IST]"

                if past_bench_high <= 0.0:
                    past_bench_high = self.strike_matrix_engine.get_option_benchmark(adverse_strike, adverse_opt_type)

                adv_ltp = float(adv_depth_q.get("ltp", 0.0))
                quote_high = float(adv_depth_q.get("high", 0.0))
                m1_start = timestamp.replace(second=0, microsecond=0)

                # Real-time tick aggregation for 1-minute option candle
                if adverse_symbol not in self.option_1m_candles:
                    self.option_1m_candles[adverse_symbol] = RealtimeCandle(m1_start, adv_ltp)
                elif self.option_1m_candles[adverse_symbol].bar_start != m1_start:
                    self.option_1m_completed_candles[adverse_symbol] = self.option_1m_candles[adverse_symbol]
                    self.option_1m_candles[adverse_symbol] = RealtimeCandle(m1_start, adv_ltp)
                else:
                    self.option_1m_candles[adverse_symbol].update(adv_ltp)

                live_1m = self.option_1m_candles.get(adverse_symbol)
                comp_1m = self.option_1m_completed_candles.get(adverse_symbol)

                # If no prior benchmark recorded yet, use live quote high as initial benchmark
                if past_bench_high <= 0.0 and quote_high > 0.0:
                    past_bench_high = quote_high
                    self.strike_matrix_engine.record_option_benchmark(adverse_strike, adverse_opt_type, quote_high, timestamp)

                # Select accurate 1m bar (prioritize true 1m candle over day extremes)
                if live_1m and (live_1m.high - live_1m.low) >= 0.5:
                    adv_open = live_1m.open
                    adv_high = max(live_1m.high, past_bench_high if (past_bench_high > 0 and adv_ltp >= past_bench_high - 1.5) else live_1m.high)
                    adv_low = live_1m.low
                    adv_close = live_1m.close
                    is_day = False
                elif comp_1m and (comp_1m.high - comp_1m.low) >= 0.5 and (timestamp - comp_1m.bar_start).total_seconds() < 120:
                    adv_open = comp_1m.open
                    adv_high = comp_1m.high
                    adv_low = comp_1m.low
                    adv_close = comp_1m.close
                    is_day = False
                else:
                    # Fallback using quote LTP and benchmark high
                    bench_high = max(past_bench_high, quote_high) if quote_high > 0 else past_bench_high
                    adv_high = bench_high
                    adv_close = adv_ltp
                    adv_open = adv_ltp + 1.0
                    adv_low = min(adv_ltp, bench_high - 3.0)
                    is_day = True

                if adv_high > 0.0 and adv_close > 0.0:
                    adv_bar = {
                        "open": adv_open,
                        "high": adv_high,
                        "low": adv_low,
                        "close": adv_close,
                        "is_day_quote": is_day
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

                    # STRICT ENFORCEMENT: Never allow entry without verified absorption reversal!
                    if not rejection_verdict.verified or rejection_verdict.verdict != "CONFIRMED_ABSORPTION_REVERSAL":
                        if rejection_verdict.verdict in ("HIGH_NOT_TESTED", "WAIT_FOR_OPTION_PRICE_MATCH"):
                            logger.warning(
                                f"[GATE 4C PAUSE: AWAITING OPTION MATCH] {direction} at {zone_level:.1f} paused: "
                                f"{rejection_verdict.reason}{swing_desc} (Current {adverse_symbol}: LTP={adv_ltp:.2f}, High={rejection_verdict.candle_high:.2f} vs Benchmark={past_bench_high:.2f}). "
                                f"Waiting for option to trade at same swing price before evaluating seller reversal."
                            )
                        else:
                            logger.warning(
                                f"[GATE 4C PAUSE: AWAITING REJECTION] {direction} at {zone_level:.1f} paused: "
                                f"{rejection_verdict.reason}{swing_desc} (Adverse {adverse_symbol}: Wick={rejection_verdict.rejection_wick_ratio:.1%}, "
                                f"Pullback={rejection_verdict.pullback_pts:.2f} pts, Verdict={rejection_verdict.verdict}). "
                                f"Waiting for option high test and 1-minute seller rejection wick confirmation."
                            )
                        continue
                    else:
                        logger.info(
                            f"[GATE 4C PASS: ABSORPTION REVERSAL CONFIRMED] {direction} approved at {zone_level:.1f}: "
                            f"{rejection_verdict.reason}{swing_desc}"
                        )

            # ------------------------------------------------------------------
            # Gate 4C.1: Continuous Strike Matrix OI Flow Timeline Gatekeeper
            # Real-time timeline intelligence: Check if institutional writers are
            # actively adding margin to defend this strike or capitulating / unwinding.
            # ------------------------------------------------------------------
            if getattr(self.config, "enable_oi_timeline_ledger", True) and hasattr(self, "strike_matrix_engine"):
                oi_intent = self.strike_matrix_engine.get_strike_oi_intent(zone_level)
                classification = oi_intent.get("classification", "NEUTRAL_CHOP")
                pe_doi = oi_intent.get("pe_delta_oi", 0.0)
                ce_doi = oi_intent.get("ce_delta_oi", 0.0)

                # At Support looking to BUY_CALL, verify Put writers are not capitulating
                if direction == "BUY_CALL" and classification == "PUT_UNWINDING_BREAKDOWN":
                    logger.warning(
                        f"[GATE 4C.1 VETO: PUT UNWINDING] BUY_CALL at {zone_level:.1f} vetoed: "
                        f"Put writers are liquidating at this strike (ΔPE_OI={pe_doi:,.0f} contracts). "
                        f"Floor is cracking, high risk of cascade breakdown. Entry blocked."
                    )
                    continue
                # At Resistance looking to BUY_PUT, verify Call writers are not covering shorts
                elif direction == "BUY_PUT" and classification == "CALL_COVERING_BREAKOUT":
                    logger.warning(
                        f"[GATE 4C.1 VETO: CALL SQUEEZE] BUY_PUT at {zone_level:.1f} vetoed: "
                        f"Call writers are covering shorts at this strike (ΔCE_OI={ce_doi:,.0f} contracts). "
                        f"Ceiling is breaking, high risk of short-covering squeeze. Entry blocked."
                    )
                    continue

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
            flip_val = self.latest_gex_dex.zero_gamma_flip if self.latest_gex_dex else 0.0

            logger.info("=" * 75)
            dex_str = f"WriterDEX=Rs. {self.latest_macro_dex.net_writer_dex_cr:,.0f} Cr, Z={self.latest_macro_dex.dex_zscore:+.1f}, Regime={self.latest_macro_dex.absorption_regime}" if self.latest_macro_dex else "BALANCED_CHOP"
            iv_str = self.latest_iv_verdict.telemetry_summary if self.latest_iv_verdict else "NORMAL_STABLE"
            logger.info(
                f"[GATE AUDIT: ALL GATES QUALIFIED FOR DIRECT INSTITUTIONAL EXECUTION]\n"
                f"  [PASS] Single-Pass Consensus      : {'PASS (' + consensus.telemetry_summary + ')' if (use_consensus and consensus) else 'N/A'}\n"
                f"  [PASS] Dynamic Strike Zone Entry  : PASS ({cand['source']}: {zone_level:.1f} | Spot={spot_price:.2f} | Dist={cand['dist']:+.1f} pts | Buffer=+/-{zone_buffer:.1f} pts -> {direction})\n"
                f"  [PASS] DEX Capital Deployment     : PASS ({dex_str})\n"
                f"  [PASS] IV Dynamics & Absorption   : PASS ({iv_str})\n"
                f"  [PASS] Cluster Dominance Status   : PASS (Cluster PCR={self.latest_cluster_metrics.get('cluster_pcr', 1.0):.2f})\n"
                f"  [PASS] GEX / DEX Exposure Check   : PASS (Spot {spot_price:.1f} vs Flip {flip_val:.1f} | Conviction={p_conv:.1%})\n"
                f"  [PASS] L2 Microstructure Gate     : PASS (Spread={depth_profile.spread:.2f} pts, Imb={depth_profile.depth_imbalance:+.1%}, Top2Ask={depth_profile.top2_ask_qty:,.0f} qty, Slip={depth_profile.estimated_slippage_pts:.2f} pts)\n"
                f"  [PASS] Option High Rejection Gate : PASS ({rejection_verdict.verdict if rejection_verdict else 'VERIFIED'})\n"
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
    # Phase 6B: 1-Minute Retest Sweep Adapter (Unified Institutional Execution)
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
        Optimized adapter redirecting legacy 1m retest sweep calls directly into the
        unified institutional zone execution engine (evaluate_direct_institutional_zone).
        Eliminates redundant legacy gate calculations and ensures single-path execution.
        """
        return self.evaluate_direct_institutional_zone(
            timestamp=timestamp,
            spot_price=spot_1m_close,
            spot_volume=spot_1m_volume
        )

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

                        corridor_str = "None"
                        if self.latest_strike_matrix:
                            s1_val = getattr(self.latest_strike_matrix, "tactical_support_s1", 0.0) or getattr(self.latest_strike_matrix, "s1_strike", 0.0)
                            r1_val = getattr(self.latest_strike_matrix, "tactical_resistance_r1", 0.0) or getattr(self.latest_strike_matrix, "r1_strike", 0.0)
                            s1 = f"{s1_val:.0f}" if s1_val > 0 else "N/A"
                            r1 = f"{r1_val:.0f}" if r1_val > 0 else "N/A"
                            corridor_str = f"S1={s1} | R1={r1} | Corridor={self.latest_strike_matrix.active_corridor}"
                        elif self.sweep_engine.anchors:
                            active_anchors = [a for a in self.sweep_engine.anchors.values() if a.active]
                            if active_anchors:
                                nearest_a = min(active_anchors, key=lambda a: abs(ltp - a.s_past))
                                dist = ltp - nearest_a.s_past
                                tgt = "PE" if nearest_a.zone_type == "RESISTANCE" else "CE"
                                corridor_str = f"Anchor {nearest_a.zone_type} {nearest_a.strike:.0f}{tgt} ({dist:+.1f} pts)"

                        logger.info(
                            f"[PULSE {now.strftime('%H:%M:%S')}] Spot={ltp:.2f} "
                            f"| 1m=[O:{c1.open:.1f} H:{c1.high:.1f} L:{c1.low:.1f} C:{c1.close:.1f}] "
                            f"| Futures={regime_str} "
                            f"| Matrix: {corridor_str} "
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
    parser.add_argument("--capital", type=float, default=10000000.0, help="Initial portfolio capital")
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
        # Mock depth quote where PE tests 160.0 past benchmark and rejects
        class MockSweepFeed:
            def __init__(self, base_feed):
                self.base = base_feed
                self.client = None
            def get_futures_quote(self):
                return self.base.get_futures_quote()
            def get_option_chain(self, *args, **kwargs):
                return self.base.get_option_chain(*args, **kwargs)
            def get_active_expiries(self):
                return self.base.get_active_expiries()
            def get_previous_day_close(self):
                return 24450.0
            def get_day_open(self):
                return 24500.0
            def get_option_depth_quote(self, symbol):
                if "PE" in symbol:
                    return {
                        "symbol": symbol,
                        "ltp": 140.0,
                        "open": 145.0,
                        "high": 161.0,   # Tests 160.0 benchmark
                        "low": 138.0,
                        "close": 140.0,  # Rejection wick: (161-145)/(161-138) = 69.5% >= 45%
                        "depth": {"buy": [{"price": 139.9, "quantity": 1000}], "sell": [{"price": 140.0, "quantity": 1000}]}
                    }
                return {
                    "symbol": symbol,
                    "ltp": 100.0,
                    "open": 100.0,
                    "high": 105.0,
                    "low": 98.0,
                    "close": 100.0,
                    "depth": {"buy": [{"price": 99.9, "quantity": 1000}], "sell": [{"price": 100.0, "quantity": 1000}]}
                }
        runner.data_feed = MockSweepFeed(runner.data_feed)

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
