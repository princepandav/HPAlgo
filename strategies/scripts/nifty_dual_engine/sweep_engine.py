# -*- coding: utf-8 -*-
"""
HP Algo - Component 4: 1-Minute Retest Sweep & Dynamic Discount Zone Engine
Author & Lead Quant: Prince Pandav
Document Reference: Part 6, NIFTY Quantitative Dual-Engine Master Technical Specification

Governs:
  1. Discovery of 3-minute pivot anchors (Swing Highs and Swing Lows).
  2. 1-Minute Retest Sweep triggers (piercing past anchor by >= 2.0 pts, max depth <= 15.0 pts).
  3. Dynamic Discount Zone validation accounting for 3.0%/hr theta decay.
  4. Minimum 2.0 pt rejection wick on the 1-minute entry candle.
  5. Structural SL calculation clamped between 4.5 pts floor and 16.0 pts ceiling.
"""

from typing import Dict, Any, List, Optional
from datetime import datetime
try:
    from .models import PastAnchor
    from .config import EngineConfig
except ImportError:
    from models import PastAnchor
    from config import EngineConfig


class RetestSweepEngine:
    """Detects liquidity sweeps behind anchors and validates entry inside the Dynamic Discount Zone."""

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        self.anchors: Dict[str, PastAnchor] = {}
        self.spot_3m_history: List[Dict[str, Any]] = []

    def reset_session(self):
        """Purges anchors and 3m history at 09:15 AM."""
        self.anchors.clear()
        self.spot_3m_history.clear()

    # --------------------------------------------------------------------------
    # 1. 3-Minute Swing Pivot Anchor Discovery
    # --------------------------------------------------------------------------
    def update_3m_anchor_scan(
        self,
        timestamp: datetime,
        spot_open: float,
        spot_high: float,
        spot_low: float,
        spot_close: float,
        option_chain: List[Dict[str, Any]]
    ) -> Optional[PastAnchor]:
        """
        Scans 3-minute bars for 3-bar swing pivots (High > Left & Right, or Low < Left & Right).
        Records Spot pivot, Option peak, and timestamp.
        """
        bar = {
            "timestamp": timestamp,
            "open": spot_open,
            "high": spot_high,
            "low": spot_low,
            "close": spot_close
        }
        self.spot_3m_history.append(bar)

        # Requires at least 3 bars to evaluate a confirmed pivot at bar i-1
        if len(self.spot_3m_history) < 3:
            return None

        left = self.spot_3m_history[-3]
        center = self.spot_3m_history[-2]
        right = self.spot_3m_history[-1]

        pivot_strike = round(center["close"] / self.config.strike_step) * self.config.strike_step
        anchor_key = f"{center['timestamp'].strftime('%H:%M')}_{pivot_strike}"

        # Resolve option premium high/low for this strike from option chain
        ce_high = 0.0
        ce_low = 0.0
        ce_oi = 0.0
        pe_high = 0.0
        pe_low = 0.0
        pe_oi = 0.0

        for item in option_chain:
            if float(item.get("strike", 0.0)) == pivot_strike:
                ce_data = item.get("ce", {}) or {}
                pe_data = item.get("pe", {}) or {}
                ce_high = float(ce_data.get("high", ce_data.get("ltp", 0.0)))
                ce_low = float(ce_data.get("low", ce_data.get("ltp", 0.0)))
                ce_oi = float(ce_data.get("oi", 0.0))
                pe_high = float(pe_data.get("high", pe_data.get("ltp", 0.0)))
                pe_low = float(pe_data.get("low", pe_data.get("ltp", 0.0)))
                pe_oi = float(pe_data.get("oi", 0.0))
                break

        # Swing High -> Resistance Anchor (Fortress for Puts)
        if center["high"] > left["high"] and center["high"] > right["high"]:
            anchor = PastAnchor(
                strike=pivot_strike,
                zone_type="RESISTANCE",
                tier="TIER_1_FORTRESS",
                s_past=center["high"],
                p_past_high=pe_high if pe_high > 0 else 100.0,
                p_past_low=pe_low,
                t_past=center["timestamp"],
                oi_w_past=pe_oi,
                active=True
            )
            self.anchors[anchor_key] = anchor
            return anchor

        # Swing Low -> Support Anchor (Fortress for Calls)
        elif center["low"] < left["low"] and center["low"] < right["low"]:
            anchor = PastAnchor(
                strike=pivot_strike,
                zone_type="SUPPORT",
                tier="TIER_1_FORTRESS",
                s_past=center["low"],
                p_past_high=ce_high if ce_high > 0 else 100.0,
                p_past_low=ce_low,
                t_past=center["timestamp"],
                oi_w_past=ce_oi,
                active=True
            )
            self.anchors[anchor_key] = anchor
            return anchor

        return None

    # --------------------------------------------------------------------------
    # 2. 1-Minute Retest Sweep & Dynamic Discount Evaluation
    # --------------------------------------------------------------------------
    def evaluate_1m_retest_sweep(
        self,
        timestamp: datetime,
        spot_1m_open: float,
        spot_1m_high: float,
        spot_1m_low: float,
        spot_1m_close: float,
        option_ltp: float,
        option_high: float,
        option_low: float,
        option_type: str,
        current_strike: float
    ) -> List[Dict[str, Any]]:
        """
        Evaluates 1-minute candle ticks for an institutional liquidity sweep past past anchors.
        """
        qualified_sweeps = []

        for anchor_key, anchor in list(self.anchors.items()):
            if not anchor.active:
                continue

            elapsed_mins = (timestamp - anchor.t_past).total_seconds() / 60.0
            if elapsed_mins < self.config.min_anchor_elapsed_mins:
                continue

            zone_type = anchor.zone_type
            is_support = (zone_type == "SUPPORT")

            # Check matching direction: SUPPORT retest -> BUY CALL; RESISTANCE retest -> BUY PUT
            if is_support and option_type != "CE":
                continue
            if not is_support and option_type != "PE":
                continue

            # Sweep Penetration Check
            # For Support: Spot pierces below s_past by >= 2.0 pts
            # For Resistance: Spot pierces above s_past by >= 2.0 pts
            sweep_buffer = self.config.retest_sweep_sl_buffer  # 2.0 pts
            max_depth = self.config.retest_sweep_max_depth     # 15.0 pts

            if is_support:
                sweep_penetration = anchor.s_past - spot_1m_low
                is_swept = (sweep_penetration >= sweep_buffer) and (sweep_penetration <= max_depth)
                rejection_wick = spot_1m_close - spot_1m_low
            else:
                sweep_penetration = spot_1m_high - anchor.s_past
                is_swept = (sweep_penetration >= sweep_buffer) and (sweep_penetration <= max_depth)
                rejection_wick = spot_1m_high - spot_1m_close

            if not is_swept:
                continue

            # Rejection Wick Gate (Minimum 2.0 pts rejection wick)
            if rejection_wick < self.config.absorption_bottom_wick_min_pts:
                continue

            # Dynamic Discount Zone Formula:
            # Theta decay scales at 3.0% per hour elapsed (capped at 30%)
            theta_decay_pct = min(0.30, (elapsed_mins / 60.0) * 0.030)
            theta_adj_p_past_high = anchor.p_past_high * (1.0 - theta_decay_pct)

            # Option must be inside the Dynamic Discount Zone:
            # P_entry <= Theta_Adj_P_High * 1.03 (upper bound) and >= 4.5 pts discount from peak
            raw_discount_pts = anchor.p_past_high - option_ltp
            is_in_discount_zone = (
                option_ltp <= (theta_adj_p_past_high * self.config.trap_a_test_band_max) and
                raw_discount_pts >= self.config.min_discount_pts
            )

            if not is_in_discount_zone:
                continue

            # Structural Stop-Loss Calculation:
            # Placed behind swept extreme low + buffer, then clamped strictly between 4.5 and 16.0 pts
            raw_sl_pts = option_ltp - option_low if option_low > 0 else 8.0
            clamped_sl_pts = max(self.config.min_sl_floor_pts, min(self.config.max_option_sl_ceiling_pts, raw_sl_pts + 1.5))

            qualified_sweeps.append({
                "anchor": anchor,
                "anchor_key": anchor_key,
                "zone_type": zone_type,
                "option_type": option_type,
                "strike": current_strike,
                "s_past": anchor.s_past,
                "spot_sweep_price": spot_1m_low if is_support else spot_1m_high,
                "sweep_penetration": sweep_penetration,
                "rejection_wick": rejection_wick,
                "option_ltp": option_ltp,
                "anchor_p_past_high": anchor.p_past_high,
                "theta_adj_p_past_high": theta_adj_p_past_high,
                "raw_discount_pts": raw_discount_pts,
                "clamped_sl_pts": clamped_sl_pts,
                "target_3r_pts": round(clamped_sl_pts * self.config.trail_milestone_r, 2),
                "elapsed_mins": elapsed_mins
            })

        return qualified_sweeps

