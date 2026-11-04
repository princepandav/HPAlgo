# -*- coding: utf-8 -*-
"""
HP Algo - Component 1: Futures Price-OI State Engine (Macro Compass)
Author & Lead Quant: Prince Pandav
Document Reference: Part 3, NIFTY Quantitative Dual-Engine Master Technical Specification

Classifies institutional money flow across Continuous Futures on 3-minute bars:
  Quadrant 1: Long Buildup   (dP > 0, dOI > 0) -> Aggressive Institutional Buying (Confirms Calls)
  Quadrant 2: Short Covering (dP > 0, dOI < 0) -> Trapped Bears Liquidating (Fast Momentum Fuel)
  Quadrant 3: Long Unwinding (dP < 0, dOI < 0) -> Trapped Bulls Dumping -> 'COLLAPSING FLOOR' (VETOES CALLS)
  Quadrant 4: Short Buildup  (dP < 0, dOI > 0) -> Aggressive Institutional Selling (Confirms Puts)
"""

from typing import Dict, Any, List, Optional
from datetime import datetime


class FuturesPriceOIEngine:
    """Institutional 4-Quadrant Matrix classifying Futures accumulation and distribution."""

    def __init__(self):
        self.prev_fut_price: float = 0.0
        self.prev_fut_oi: float = 0.0
        self.session_open_oi: float = 0.0
        self.futures_history: List[Dict[str, Any]] = []

    def reset_session(self, opening_price: float = 0.0, opening_oi: float = 0.0):
        """Clears memory at 09:15 AM to ensure zero overnight contamination."""
        self.prev_fut_price = opening_price
        self.prev_fut_oi = opening_oi
        self.session_open_oi = opening_oi
        self.futures_history.clear()

    def update(self, timestamp: datetime, fut_price: float, fut_oi: float) -> Dict[str, Any]:
        """
        Ingests 3-minute continuous Futures price and OI, calculates deltas,
        and classifies current market regime into 1 of 4 quadrants.
        """
        if self.session_open_oi == 0.0 and fut_oi > 0:
            self.session_open_oi = fut_oi

        if self.prev_fut_price <= 0.0:
            self.prev_fut_price = fut_price
            if self.prev_fut_oi <= 0.0:
                self.prev_fut_oi = fut_oi
            state_entry = {
                "timestamp": timestamp,
                "fut_price": fut_price,
                "fut_oi": fut_oi,
                "delta_p": 0.0,
                "delta_oi": 0.0,
                "cumulative_delta_oi": 0.0,
                "regime": "NEUTRAL",
                "interpretation": "Baseline Established."
            }
            self.futures_history.append(state_entry)
            return state_entry

        delta_p = fut_price - self.prev_fut_price
        delta_oi = fut_oi - self.prev_fut_oi

        if delta_p > 0 and delta_oi > 0:
            regime = "LONG_BUILDUP"
            interpretation = "Institutional Accumulation: Fresh buyers entering with volume."
        elif delta_p < 0 and delta_oi > 0:
            regime = "SHORT_BUILDUP"
            interpretation = "Institutional Distribution: Fresh aggressive sellers shorting."
        elif delta_p > 0 and delta_oi < 0:
            regime = "SHORT_COVERING"
            interpretation = "Trapped Bears Covering: Fast short-squeeze momentum fuel."
        elif delta_p < 0 and delta_oi < 0:
            regime = "LONG_UNWINDING"
            interpretation = "Collapsing Floor: Trapped bulls liquidating failed longs."
        else:
            regime = "NEUTRAL"
            interpretation = "Equilibrium: Minimal delta in price and open interest."

        self.prev_fut_price = fut_price
        self.prev_fut_oi = fut_oi

        state_entry = {
            "timestamp": timestamp,
            "fut_price": fut_price,
            "fut_oi": fut_oi,
            "delta_p": delta_p,
            "delta_oi": delta_oi,
            "cumulative_delta_oi": fut_oi - self.session_open_oi if self.session_open_oi > 0 else 0.0,
            "regime": regime,
            "interpretation": interpretation
        }
        self.futures_history.append(state_entry)
        return state_entry

    def is_support_qualified(self, regime: str) -> bool:
        """
        State Qualification Logic:
        A support level is valid if NOT in Long Unwinding (Collapsing Floor).
        Short Buildup (retail shorting breakdown) and Long Buildup (institutional accumulation)
        provide strong liquidity fuel for trapped reversals.
        """
        if regime == "LONG_UNWINDING":
            return False  # Strict Veto: Trapped bulls liquidating guarantees support collapse
        return True

    def is_resistance_qualified(self, regime: str) -> bool:
        """
        A resistance level is valid if NOT in Short Covering (aggressive short squeeze blowing through ceiling).
        Long Buildup (trapped breakout buyers) and Short Buildup (institutional distribution) qualify.
        """
        if regime == "SHORT_COVERING":
            return False  # Strict Veto: Bears covering generates upward momentum through resistance
        return True

    def get_recent_regimes(self, count: int = 5) -> List[str]:
        """Returns the list of recent quadrant classifications."""
        return [b["regime"] for b in self.futures_history[-count:]]
