# -*- coding: utf-8 -*-
"""
HP Algo - Component 1: Futures Price-OI & 10-Point Order Flow State Engine (Macro Compass)
Author & Lead Quant: Prince Pandav
Document Reference: Part 3, NIFTY Quantitative Dual-Engine Master Technical Specification

Advanced Quantitative Upgrade:
  1. 10-Point Spatial Futures Price Zone Quantization (e.g. 25000-25010, 25010-25020).
  2. Order Flow Volume Delta (Lee-Ready Tick Algorithm):
     - Aggressive Buyer Volume (Executed at Ask)
     - Aggressive Seller Volume (Executed at Bid)
     - Net Volume Delta & Cumulative Volume Delta (CVD) per 10-point zone.
  3. Real-Time Order Book Depth & Passive Liquidity Imbalance (Bid Depth vs Ask Depth).
  4. Point of Control (POC) High-Volume Node Migration Tracking.
  5. Machine Learning Composite Flow Index & Absorption Trap Detection:
     - Eliminates false naive 'Long Buildup' during exhaustion/distribution.
     - Eliminates false naive 'Short Buildup' during passive buyer absorption.
     - Robustly verifies true Quadrant regimes (Long Buildup, Short Buildup, Short Covering, Long Unwinding).
"""

import math
from typing import Dict, Any, List, Optional
from datetime import datetime

try:
    from .models import Futures10PtZone, FuturesOrderFlowProfile
except ImportError:
    from models import Futures10PtZone, FuturesOrderFlowProfile


class FuturesPriceOIEngine:
    """
    Institutional 10-Point Order Flow & 4-Quadrant Matrix classifying Futures
    accumulation, distribution, absorption, and liquidation.
    """

    def __init__(self, zone_step: float = 10.0):
        self.zone_step: float = zone_step
        self.prev_fut_price: float = 0.0
        self.prev_fut_oi: float = 0.0
        self.prev_total_volume: float = 0.0
        self.prev_bid: float = 0.0
        self.prev_ask: float = 0.0
        self.session_open_oi: float = 0.0
        self.session_open_price: float = 0.0
        self.active_poc_zone: float = 0.0
        self.zones: Dict[float, Futures10PtZone] = {}
        self.futures_history: List[Dict[str, Any]] = []

    def reset_session(self, opening_price: float = 0.0, opening_oi: float = 0.0):
        """Clears memory at 09:15 AM to ensure zero overnight contamination."""
        self.prev_fut_price = opening_price
        self.prev_fut_oi = opening_oi
        self.prev_total_volume = 0.0
        self.prev_bid = 0.0
        self.prev_ask = 0.0
        self.session_open_price = opening_price
        self.session_open_oi = opening_oi
        self.active_poc_zone = math.floor(opening_price / self.zone_step) * self.zone_step if opening_price > 0 else 0.0
        self.zones.clear()
        self.futures_history.clear()

    def update(
        self,
        timestamp: datetime,
        fut_price: float,
        fut_oi: float,
        volume: float = 0.0,
        bid: float = 0.0,
        ask: float = 0.0,
        bid_qty: float = 0.0,
        ask_qty: float = 0.0,
        depth: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Ingests continuous Futures tick/3-minute updates, classifies volume delta into
        10-point price zones, calculates book depth imbalance, and computes the
        Machine Learning Composite Institutional Flow Index.
        """
        if self.session_open_oi == 0.0 and fut_oi > 0:
            self.session_open_oi = fut_oi
        if self.session_open_price == 0.0 and fut_price > 0:
            self.session_open_price = fut_price

        # Initial baseline snapshot
        if self.prev_fut_price <= 0.0:
            self.prev_fut_price = fut_price
            self.prev_fut_oi = fut_oi
            self.prev_total_volume = volume
            self.prev_bid = bid
            self.prev_ask = ask

            zone_key = math.floor(fut_price / self.zone_step) * self.zone_step
            self.zones[zone_key] = Futures10PtZone(
                zone_price=zone_key,
                trade_count=1,
                total_volume=max(volume, 100.0),
                bid_volume=max(volume, 100.0) * 0.5,
                ask_volume=max(volume, 100.0) * 0.5,
                delta_volume=0.0,
                cvd=0.0,
                bid_depth=bid_qty,
                ask_depth=ask_qty,
                vwap=fut_price,
                last_timestamp=timestamp,
                is_poc=True
            )
            self.active_poc_zone = zone_key

            state_entry = {
                "timestamp": timestamp,
                "fut_price": fut_price,
                "fut_oi": fut_oi,
                "delta_p": 0.0,
                "delta_oi": 0.0,
                "cumulative_delta_oi": 0.0,
                "regime": "NEUTRAL",
                "interpretation": "Baseline Established.",
                "zone_price": zone_key,
                "zone_volume": self.zones[zone_key].total_volume,
                "zone_delta_vol": 0.0,
                "zone_cvd": 0.0,
                "zone_delta_ratio": 0.0,
                "depth_imbalance": 0.0,
                "flow_index": 0.0,
                "poc_zone": zone_key,
                "absorption_flag": "NONE",
                "confidence_score": 0.50
            }
            self.futures_history.append(state_entry)
            return state_entry

        # ----------------------------------------------------------------------
        # 1. Delta Calculations
        # ----------------------------------------------------------------------
        delta_p = round(fut_price - self.prev_fut_price, 2)
        delta_oi = round(fut_oi - self.prev_fut_oi, 2)

        if volume > 0 and self.prev_total_volume > 0:
            delta_vol = max(0.0, volume - self.prev_total_volume)
        else:
            delta_vol = volume if volume > 0 else 100.0

        # ----------------------------------------------------------------------
        # 2. 10-Point Spatial Price Zone Quantization
        # ----------------------------------------------------------------------
        zone_key = math.floor(fut_price / self.zone_step) * self.zone_step
        if zone_key not in self.zones:
            self.zones[zone_key] = Futures10PtZone(
                zone_price=zone_key,
                vwap=fut_price,
                last_timestamp=timestamp
            )
        zone = self.zones[zone_key]

        # ----------------------------------------------------------------------
        # 3. Order Flow Volume Delta Classification (Lee-Ready Tick Algorithm)
        # ----------------------------------------------------------------------
        if self.prev_ask > 0 and fut_price >= self.prev_ask:
            # Aggressive market buy lifting the offer
            ask_vol = delta_vol
            bid_vol = 0.0
        elif self.prev_bid > 0 and fut_price <= self.prev_bid:
            # Aggressive market sell hitting the bid
            bid_vol = delta_vol
            ask_vol = 0.0
        elif delta_p > 0:
            # Uptick inside spread
            ask_vol = delta_vol * 0.75
            bid_vol = delta_vol * 0.25
        elif delta_p < 0:
            # Downtick inside spread
            bid_vol = delta_vol * 0.75
            ask_vol = delta_vol * 0.25
        else:
            # Neutral / unchanged tick
            ask_vol = delta_vol * 0.50
            bid_vol = delta_vol * 0.50

        # ----------------------------------------------------------------------
        # 4. Order Book Depth & Passive Liquidity Weighting
        # ----------------------------------------------------------------------
        b_depth = 0.0
        a_depth = 0.0
        if isinstance(depth, dict) and ("buy" in depth or "sell" in depth):
            buy_list = depth.get("buy") or []
            sell_list = depth.get("sell") or []
            b_depth = sum(float(item.get("quantity", 0)) for item in buy_list[:5])
            a_depth = sum(float(item.get("quantity", 0)) for item in sell_list[:5])
        elif bid_qty > 0 or ask_qty > 0:
            b_depth = float(bid_qty)
            a_depth = float(ask_qty)
        else:
            # Synthetic depth baseline
            b_depth = 3500.0 if delta_p >= 0 else 2000.0
            a_depth = 3500.0 if delta_p <= 0 else 2000.0

        depth_imbalance = (b_depth - a_depth) / max(1.0, b_depth + a_depth)

        # ----------------------------------------------------------------------
        # 5. Update Zone In-Memory Ledger
        # ----------------------------------------------------------------------
        zone.trade_count += 1
        zone.total_volume += delta_vol
        zone.bid_volume += bid_vol
        zone.ask_volume += ask_vol
        zone.delta_volume = zone.ask_volume - zone.bid_volume
        zone.cvd += (ask_vol - bid_vol)
        zone.bid_depth = b_depth
        zone.ask_depth = a_depth
        zone.depth_imbalance = round(depth_imbalance, 3)
        zone.delta_ratio = round(zone.delta_volume / max(1.0, zone.total_volume), 3)
        zone.vwap = round(((zone.vwap * max(0.0, zone.total_volume - delta_vol)) + (fut_price * delta_vol)) / max(1.0, zone.total_volume), 2)
        zone.last_timestamp = timestamp

        # ----------------------------------------------------------------------
        # 6. Point of Control (POC) High-Volume Node Migration
        # ----------------------------------------------------------------------
        poc_candidate = max(self.zones.values(), key=lambda z: z.total_volume)
        for z in self.zones.values():
            z.is_poc = (z.zone_price == poc_candidate.zone_price)
        self.active_poc_zone = poc_candidate.zone_price

        # ----------------------------------------------------------------------
        # 7. Machine Learning Multi-Factor Composite Flow Index
        # ----------------------------------------------------------------------
        # Normalized Features in [-1.0, +1.0]
        x1_delta_ratio = zone.delta_ratio
        x2_depth_imbalance = zone.depth_imbalance
        x3_price_momentum = math.tanh(delta_p / 12.0)
        x4_oi_expansion = math.tanh(delta_oi / 15000.0)

        # Institutional Composite Flow Index:
        # 40% Trade Delta Aggression + 25% Book Depth Imbalance + 35% Price Progress
        flow_index = round(0.40 * x1_delta_ratio + 0.25 * x2_depth_imbalance + 0.35 * x3_price_momentum, 3)
        flow_index = max(-1.0, min(1.0, flow_index))

        # ----------------------------------------------------------------------
        # 8. True Institutional Quadrant & Absorption Trap Detection
        # ----------------------------------------------------------------------
        absorption_flag = "NONE"

        # Trap 1: PASSIVE BUYER ABSORPTION (The Naive Short-Buildup Trap)
        # Price ticks lower or flat, but aggressive buy delta or massive bid book is absorbing sells at support
        if delta_p <= 0 and (x1_delta_ratio > 0.20 or x2_depth_imbalance > 0.30):
            absorption_flag = "PASSIVE_BUYER_ABSORPTION"
            regime = "LONG_BUILDUP"
            interpretation = "Institutional Accumulation: Passive limit buyers absorbing aggressive sell flow at support."

        # Trap 2: EXHAUSTION DISTRIBUTION (The Naive Long-Buildup Trap)
        # Price ticks higher or flat on weak volume, but aggressive sell delta or massive ask book is dumping into retail
        elif delta_p >= 0 and (x1_delta_ratio < -0.20 or x2_depth_imbalance < -0.30):
            absorption_flag = "EXHAUSTION_DISTRIBUTION"
            regime = "SHORT_BUILDUP"
            interpretation = "Institutional Distribution: Aggressive sellers unloading inventory into retail buy ticks at resistance."

        # Standard Flow-Governed 4 Quadrants
        elif flow_index >= 0.0 and delta_oi >= 0.0:
            regime = "LONG_BUILDUP"
            interpretation = "Institutional Accumulation: Fresh aggressive buyers lifting offers with expanding OI."
        elif flow_index < 0.0 and delta_oi >= 0.0:
            regime = "SHORT_BUILDUP"
            interpretation = "Institutional Distribution: Aggressive sellers hitting bids with expanding OI."
        elif flow_index >= 0.0 and delta_oi < 0.0:
            regime = "SHORT_COVERING"
            interpretation = "Trapped Bears Covering: Aggressive ask-lifting driven by short liquidation."
        elif flow_index < 0.0 and delta_oi < 0.0:
            regime = "LONG_UNWINDING"
            interpretation = "Collapsing Floor: Trapped bulls liquidating positions at bid prices."
        else:
            regime = "NEUTRAL"
            interpretation = "Equilibrium: Order flow and open interest in balance."

        # Tag zone absorption state
        if absorption_flag == "PASSIVE_BUYER_ABSORPTION":
            zone.absorption_type = "BUYER_ABSORPTION"
        elif absorption_flag == "EXHAUSTION_DISTRIBUTION":
            zone.absorption_type = "SELLER_ABSORPTION"

        confidence_score = round(min(0.99, max(0.50, abs(flow_index) * 0.5 + abs(x4_oi_expansion) * 0.5)), 2)

        # ----------------------------------------------------------------------
        # 9. Update Cache & Build Output
        # ----------------------------------------------------------------------
        self.prev_fut_price = fut_price
        self.prev_fut_oi = fut_oi
        if volume > 0:
            self.prev_total_volume = volume
        if bid > 0:
            self.prev_bid = bid
        if ask > 0:
            self.prev_ask = ask

        state_entry = {
            "timestamp": timestamp,
            "fut_price": fut_price,
            "fut_oi": fut_oi,
            "delta_p": delta_p,
            "delta_oi": delta_oi,
            "cumulative_delta_oi": fut_oi - self.session_open_oi if self.session_open_oi > 0 else 0.0,
            "regime": regime,
            "interpretation": interpretation,
            "zone_price": zone_key,
            "zone_volume": zone.total_volume,
            "zone_delta_vol": zone.delta_volume,
            "zone_cvd": zone.cvd,
            "zone_delta_ratio": zone.delta_ratio,
            "depth_imbalance": zone.depth_imbalance,
            "flow_index": flow_index,
            "poc_zone": self.active_poc_zone,
            "absorption_flag": absorption_flag,
            "confidence_score": confidence_score
        }
        self.futures_history.append(state_entry)
        return state_entry

    def is_support_qualified(self, regime: str, absorption_flag: str = "NONE") -> bool:
        """
        Support Qualification Logic:
        Strictly vetoes LONG_UNWINDING (Collapsing Floor) unless true PASSIVE_BUYER_ABSORPTION
        is confirmed by the 10-point order flow matrix.
        """
        if regime == "LONG_UNWINDING" and absorption_flag != "PASSIVE_BUYER_ABSORPTION":
            return False  # Veto: Real liquidation cascades through support
        return True

    def is_resistance_qualified(self, regime: str, absorption_flag: str = "NONE") -> bool:
        """
        Resistance Qualification Logic:
        Strictly vetoes SHORT_COVERING (Short Squeeze Momentum) unless true EXHAUSTION_DISTRIBUTION
        is confirmed by the 10-point order flow matrix.
        """
        if regime == "SHORT_COVERING" and absorption_flag != "EXHAUSTION_DISTRIBUTION":
            return False  # Veto: Real short covering blows through resistance
        return True

    def get_recent_regimes(self, count: int = 5) -> List[str]:
        """Returns the list of recent quadrant classifications."""
        return [b["regime"] for b in self.futures_history[-count:]]

    def get_10pt_zone_matrix(self) -> List[Dict[str, Any]]:
        """
        Returns a sorted tabular footprint snapshot of all active 10-point price zones.
        """
        rows = []
        for z_key in sorted(self.zones.keys(), reverse=True):
            z = self.zones[z_key]
            rows.append({
                "zone_price": z.zone_price,
                "trade_count": z.trade_count,
                "total_volume": z.total_volume,
                "ask_volume": z.ask_volume,
                "bid_volume": z.bid_volume,
                "delta_volume": z.delta_volume,
                "cvd": z.cvd,
                "delta_ratio": z.delta_ratio,
                "depth_imbalance": z.depth_imbalance,
                "vwap": z.vwap,
                "is_poc": z.is_poc,
                "absorption_type": z.absorption_type,
                "last_timestamp": z.last_timestamp.strftime("%H:%M:%S") if z.last_timestamp else ""
            })
        return rows
