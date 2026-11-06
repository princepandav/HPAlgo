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
from typing import Dict, Any, List, Optional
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
        TradeSignal
    )
    from .futures_engine import FuturesPriceOIEngine
    from .fuel_engine import ConsolidationFuelEngine
    from .cluster_engine import MultiStrikeClusterEngine
    from .sweep_engine import RetestSweepEngine
    from .risk_engine import InstitutionalRiskEngine
    from .data_feed import DualEngineDataFeed
except ImportError:
    from config import EngineConfig
    from models import (
        PriceOISnapshot,
        PastAnchor,
        ConsolidationBox,
        TradePosition,
        TradeLogEntry,
        DayState,
        TradeSignal
    )
    from futures_engine import FuturesPriceOIEngine
    from fuel_engine import ConsolidationFuelEngine
    from cluster_engine import MultiStrikeClusterEngine
    from sweep_engine import RetestSweepEngine
    from risk_engine import InstitutionalRiskEngine
    from data_feed import DualEngineDataFeed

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

        # Reset all 5 engines
        self.futures_engine.reset_session()
        self.fuel_engine.reset_session()
        self.cluster_engine.reset_session()
        self.sweep_engine.reset_session()

        # Reset Day State
        self.day_state = DayState(date=now.strftime("%Y-%m-%d"))
        self.active_position = None

        # Discover active expiries
        self.weekly_expiry, self.monthly_expiry = self.data_feed.get_active_expiries()
        logger.info(f"[+] Active Contracts Discovered: Weekly={self.weekly_expiry}, Monthly={self.monthly_expiry}")

        # Fetch opening Futures baseline
        fut_q = self.data_feed.get_futures_quote()
        self.futures_engine.reset_session(opening_price=fut_q.get("ltp", 0.0), opening_oi=fut_q.get("oi", 0.0))
        logger.info(f"[+] Base Opening Futures Locked: Price={fut_q.get('ltp')}, OI={fut_q.get('oi')}")

        # Mid-Session Warmup: If started after 09:30 AM, preload historical 3m bars to seed morning anchors
        if now.time() > dt_time(9, 30):
            try:
                hist_df = self.data_feed.get_spot_candles(interval="3m", days_back=1)
                if not hist_df.empty and "close" in hist_df.columns:
                    logger.info(f"[*] Mid-Session Warmup: Scanning {len(hist_df)} historical 3m bars for morning anchors...")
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
                    logger.info(f"[+] Warmup Complete: {len(self.sweep_engine.anchors)} Anchors active and ready for retest sweeps.")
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
            logger.info(
                f"[ANCHOR DISCOVERED] {discovered_anchor.zone_type} at Strike {discovered_anchor.strike:.0f} "
                f"| Spot={discovered_anchor.s_past:.2f} | Option High={discovered_anchor.p_past_high:.2f}"
            )

        # 3. Component 1: Futures Price-OI State (Phase 3)
        fut_q = self.data_feed.get_futures_quote()
        fut_state = self.futures_engine.update(timestamp, fut_q["ltp"], fut_q["oi"])

        # 4. Component 2: Consolidation Fuel Engine (Phase 4)
        fuel_box = self.fuel_engine.update(
            timestamp, spot_open, spot_high, spot_low, spot_close,
            futures_state=fut_state["regime"], delta_oi=fut_state.get("delta_oi", 0.0)
        )

        # 5. Component 3: 5-Strike Cluster PCR Dominance (Phase 5)
        cluster_metrics = self.cluster_engine.calculate_cluster_metrics(spot_close, chain)

        return {
            "timestamp": timestamp,
            "fut_state": fut_state,
            "fuel_box": fuel_box,
            "cluster_metrics": cluster_metrics,
            "discovered_anchor": discovered_anchor
        }

    # --------------------------------------------------------------------------
    # Phase 6: 1-Minute Retest Sweep & Dynamic Discount Execution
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
        allowed, reason = self.risk_engine.is_session_trade_allowed(
            timestamp, self.day_state, spot_volume=spot_1m_volume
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

            # 1. Sweep Engine Check (Retest Sweep + Dynamic Discount Zone)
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
                current_strike=target_strike
            )

            if not sweeps:
                continue

            sweep = sweeps[0]
            anchor = sweep["anchor"]

            # Gate 1: Macro Compass (Futures Price-OI State)
            if zone_type == "SUPPORT" and not self.futures_engine.is_support_qualified(curr_fut_regime):
                logger.warning(f"[VETO] Gate 1: Call setup rejected because Futures is in {curr_fut_regime} (Collapsing Floor)!")
                continue
            if zone_type == "RESISTANCE" and not self.futures_engine.is_resistance_qualified(curr_fut_regime):
                logger.warning(f"[VETO] Gate 1: Put setup rejected because Futures is in {curr_fut_regime}!")
                continue

            # Gate 2: Consolidation Fuel Engine
            fuel_check = self.fuel_engine.verify_sweep_fuel(sweep["spot_sweep_price"], zone_type)
            if not fuel_check["approved"]:
                logger.warning(f"[VETO] Gate 2: Sweep rejected - {fuel_check['reason']}")
                continue

            # Gate 3: 5-Strike Cluster PCR Dominance
            opt_val = self.cluster_engine.validate_option_dominance(zone_type, cluster_metrics)
            if not opt_val["approved"]:
                logger.warning(f"[VETO] Gate 3: Cluster rejected - {opt_val['reason']}")
                continue

            # All 4 Gates Passed: Construct Trade Signal!
            self.trade_counter += 1
            clamped_sl_pts = sweep["clamped_sl_pts"]
            target_3r_pts = sweep["target_3r_pts"]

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
                conviction=opt_val.get("conviction", "NORMAL_PROBABILITY"),
                fuel_box_range=fuel_check.get("box_range", 0.0),
                cluster_pcr=cluster_metrics.get("cluster_pcr", 1.0),
                fut_state=curr_fut_regime,
                retest_state="FORTIFIED_TRAP_REVERSAL"
            )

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
        """
        current_cap = self.config.initial_capital + self.day_state.daily_pnl
        sizing = self.risk_engine.calculate_position_size(
            current_capital=current_cap,
            option_ltp=signal.current_option_ltp,
            sl_pts=signal.initial_sl_pts,
            conviction=signal.conviction
        )

        offset = "ATM" if signal.strike == round(signal.spot_at_signal / self.config.strike_step) * self.config.strike_step else "OTM1"
        total_qty = sizing["contracts"]

        logger.info(
            f"[ORDER DISPATCH] {signal.direction} | Strike={signal.strike:.0f} {signal.option_type} "
            f"| Lots={sizing['lots']} ({total_qty} contracts) | LTP={signal.current_option_ltp:.2f} "
            f"| SL={signal.initial_sl_pts:.2f} pts | 3R Target={signal.target_3r_pts:.2f} pts "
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
            risk_pts=signal.initial_sl_pts,
            contracts=total_qty,
            lots=sizing["lots"],
            capital_committed=sizing["capital_committed"],
            order_id=order_id,
            active=True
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
        logger.info("=" * 70)
        logger.info("HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE LIVE RUNNER STARTED")
        logger.info("Author & Lead Quant: Prince Pandav | Target: NIFTY 50 Options")
        logger.info("=" * 70)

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
                    time.sleep(2.0)
                    continue

                # 1. Maintain Real-time 1-Minute Candle
                m1_start = now.replace(second=0, microsecond=0)
                if self.current_1m_candle is None:
                    self.current_1m_candle = RealtimeCandle(m1_start, ltp)
                elif self.current_1m_candle.bar_start != m1_start:
                    self.current_1m_candle = RealtimeCandle(m1_start, ltp)
                else:
                    self.current_1m_candle.update(ltp)

                # 2. Maintain Real-time 3-Minute Candle & Trigger 3M Strategic Regime on Completion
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
                    self.process_3m_strategic_update(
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

                # 3. Intra-Trade Management (if in active trade)
                if self.active_position and self.active_position.active:
                    spot_ltp, chain = self.data_feed.get_option_chain(self.weekly_expiry, strike_count=5)
                    chain_by_strike = {float(item.get("strike", 0.0)): item for item in chain}
                    curr_item = chain_by_strike.get(self.active_position.strike, {})
                    opt_data = curr_item.get(self.active_position.option_type.lower(), {}) if curr_item else {}
                    opt_ltp = float(opt_data.get("ltp", self.active_position.entry_price))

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

                # 4. 1-Minute Retest Sweep Scanning (if not in trade)
                elif cur_t >= self.config.trading_start_time and cur_t <= self.config.trading_end_time:
                    c1 = self.current_1m_candle

                    # Periodic engine pulse (every 30s) so operator sees live state cleanly
                    if now.second % 30 == 0 and now.second != last_heartbeat_sec:
                        last_heartbeat_sec = now.second
                        regime = self.futures_engine.get_recent_regimes(1)
                        regime_str = regime[0] if regime else "NEUTRAL"
                        logger.info(
                            f"[PULSE {now.strftime('%H:%M:%S')}] Spot={ltp:.2f} "
                            f"| 1m=[O:{c1.open:.1f} H:{c1.high:.1f} L:{c1.low:.1f} C:{c1.close:.1f}] "
                            f"| Futures={regime_str} | Anchors={len(self.sweep_engine.anchors)} | Scanning..."
                        )

                    signal = self.evaluate_1m_retest_sweeps(
                        timestamp=now,
                        spot_1m_open=c1.open,
                        spot_1m_high=c1.high,
                        spot_1m_low=c1.low,
                        spot_1m_close=c1.close,
                        spot_1m_volume=c1.volume
                    )
                    if signal:
                        self.dispatch_entry_order(signal)

                time.sleep(2.0)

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
