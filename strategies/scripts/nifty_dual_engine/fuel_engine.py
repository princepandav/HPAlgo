# -*- coding: utf-8 -*-
"""
HP Algo - Component 2: Consolidation Fuel Engine (Energy Accumulation)
Author & Lead Quant: Prince Pandav
Document Reference: Part 4, NIFTY Quantitative Dual-Engine Master Technical Specification

Enforces volatility compression and pre-sweep coiling checks:
  1. Tracks rolling 3 to 6 3-minute bars (9 to 18 minutes of trading).
  2. Measures Range(High - Low) <= consolidation_range_threshold (25.0 to 45.0 pts).
  3. Rejects 'Collapsing Floor' setups where price plunges directly without accumulating fuel.
"""

from typing import List, Dict, Any, Optional
from datetime import datetime
try:
    from .models import ConsolidationBox
    from .config import EngineConfig
except ImportError:
    from models import ConsolidationBox
    from config import EngineConfig


class ConsolidationFuelEngine:
    """Verifies that price has built up trapped retail stop orders before validating a sweep."""

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        self.spot_bars: List[Dict[str, Any]] = []
        self.current_box: Optional[ConsolidationBox] = None

    def reset_session(self):
        """Purges intraday candle memory at 09:15 AM."""
        self.spot_bars.clear()
        self.current_box = None

    def update(
        self,
        timestamp: datetime,
        spot_open: float,
        spot_high: float,
        spot_low: float,
        spot_close: float,
        futures_state: str = "NEUTRAL",
        delta_oi: float = 0.0
    ) -> ConsolidationBox:
        """
        Ingests a 3-minute Spot bar and recalculates the rolling consolidation fuel box.
        """
        self.spot_bars.append({
            "timestamp": timestamp,
            "open": spot_open,
            "high": spot_high,
            "low": spot_low,
            "close": spot_close,
            "fut_state": futures_state,
            "delta_oi": delta_oi
        })

        # Evaluate over rolling lookback window (default: 6 bars / 18 mins)
        lookback = self.config.consolidation_lookback_bars
        recent_bars = self.spot_bars[-lookback:]
        num_bars = len(recent_bars)

        if num_bars < self.config.consolidation_min_bars:
            # Insufficient bars to establish a fuel box (e.g. first 6 mins of session)
            self.current_box = ConsolidationBox(
                start_time=timestamp,
                high_spot=spot_high,
                low_spot=spot_low,
                range_pts=spot_high - spot_low,
                num_bars=num_bars,
                is_fuel_sufficient=False
            )
            return self.current_box

        box_high = max(b["high"] for b in recent_bars)
        box_low = min(b["low"] for b in recent_bars)
        box_range = box_high - box_low

        # Accumulate metrics of contracts and trapped regimes inside the box
        fut_fuel_loaded = sum(abs(b["delta_oi"]) for b in recent_bars)
        short_buildup_count = sum(1 for b in recent_bars if b["fut_state"] == "SHORT_BUILDUP")
        long_buildup_count = sum(1 for b in recent_bars if b["fut_state"] == "LONG_BUILDUP")

        # Range must be compressed: <= consolidation_range_threshold (default: 45 pts, tight: 25 pts)
        is_fuel_sufficient = (box_range <= self.config.consolidation_range_threshold) and (num_bars >= self.config.consolidation_min_bars)

        self.current_box = ConsolidationBox(
            start_time=recent_bars[0]["timestamp"],
            end_time=timestamp,
            high_spot=box_high,
            low_spot=box_low,
            range_pts=box_range,
            num_bars=num_bars,
            fut_fuel_loaded=fut_fuel_loaded,
            short_buildup_count=short_buildup_count,
            long_buildup_count=long_buildup_count,
            is_fuel_sufficient=is_fuel_sufficient
        )
        return self.current_box

    def verify_sweep_fuel(self, spot_sweep_price: float, zone_type: str) -> Dict[str, Any]:
        """
        Validates whether a liquidity sweep is emerging from a valid compressed fuel box.
        Returns validation status and institutional diagnostics.
        """
        if self.current_box is None or not self.current_box.is_fuel_sufficient:
            return {
                "approved": False,
                "reason": "FAILED_NO_FUEL: Market moving in freefall without consolidation box.",
                "box_range": self.current_box.range_pts if self.current_box else 0.0,
                "bars": self.current_box.num_bars if self.current_box else 0
            }

        # Check for trap-specific fuel alignment:
        # At Support (Call setup): If retail shorted inside the box (Short Buildup), explosive short-covering fuel exists!
        # At Resistance (Put setup): If retail bought inside the box (Long Buildup), trapped long-unwinding fuel exists!
        has_fuel = False
        if zone_type == "SUPPORT":
            has_fuel = (self.current_box.short_buildup_count >= 1) or (self.current_box.range_pts <= self.config.consolidation_min_range_pts)
        elif zone_type == "RESISTANCE":
            has_fuel = (self.current_box.long_buildup_count >= 1) or (self.current_box.range_pts <= self.config.consolidation_min_range_pts)
        else:
            has_fuel = True

        return {
            "approved": has_fuel or self.current_box.is_fuel_sufficient,
            "reason": "APPROVED_FUEL_LOADED" if has_fuel else "MARGINAL_FUEL",
            "box_range": self.current_box.range_pts,
            "bars": self.current_box.num_bars,
            "fuel_loaded_oi": self.current_box.fut_fuel_loaded
        }

