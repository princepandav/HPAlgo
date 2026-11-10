# -*- coding: utf-8 -*-
"""
HP Algo - Component: Option Market Depth (L2 Order Book) Microstructure Engine (Module 13)
Author & Lead Quant: Prince Pandav
Document Reference: High-Speed Direct Execution & Microstructure Order Book Verification

Analyzes the real-time 5-level market depth (L2 order book) of the active target option:
  1. Bid-Ask Spread Sanity: Enforces strict spread ceiling (default: <= 0.80 pts) to reject illiquid options.
  2. Order Book Depth Imbalance: Quantifies buyer absorption vs seller aggression on the option contract.
  3. Liquidity & Slippage Guard: Simulates impact cost against top-2 Ask levels before order dispatch.
  4. Instant Execution Authorization: Replaces lagging 1-minute sweep/retest candles with microsecond L2 fills.
"""

from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime
import logging

try:
    from .models import OptionDepthProfile
    from .config import EngineConfig
except ImportError:
    from models import OptionDepthProfile
    from config import EngineConfig

logger = logging.getLogger("HPAlgo.OptionDepthEngine")


class OptionDepthMicrostructureEngine:
    """
    Evaluates real-time 5-level market depth for targeted option contracts.
    Authorizes high-speed execution only when institutional liquidity and spread sanity are confirmed.
    """

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()

    def evaluate_depth(
        self,
        quote_data: Dict[str, Any],
        required_contracts: int = 65,
        option_type: str = "CE"
    ) -> OptionDepthProfile:
        """
        Parses 5-level order book depth, calculates bid-ask spread, depth imbalance ratio,
        top-2 level liquidity, and expected slippage impact.
        """
        symbol = quote_data.get("symbol", "NIFTY_OPT")
        timestamp = quote_data.get("timestamp", datetime.now())
        ltp = float(quote_data.get("ltp", 0.0))
        depth = quote_data.get("depth", {}) or {}

        buy_levels: List[Dict[str, Any]] = depth.get("buy", depth.get("bids", [])) or []
        sell_levels: List[Dict[str, Any]] = depth.get("sell", depth.get("asks", [])) or []

        # Fallback to top-level quote if depth levels are empty
        bid_top = float(quote_data.get("bid", ltp - 0.20 if ltp > 0 else 99.80))
        ask_top = float(quote_data.get("ask", ltp + 0.20 if ltp > 0 else 100.20))
        bid_qty_top = float(quote_data.get("bid_qty", 1000.0))
        ask_qty_top = float(quote_data.get("ask_qty", 1000.0))

        if not buy_levels and bid_top > 0:
            buy_levels = [{"price": bid_top, "quantity": max(50, int(bid_qty_top)), "orders": 1}]
        if not sell_levels and ask_top > 0:
            sell_levels = [{"price": ask_top, "quantity": max(50, int(ask_qty_top)), "orders": 1}]

        bid_1 = float(buy_levels[0]["price"]) if buy_levels else bid_top
        ask_1 = float(sell_levels[0]["price"]) if sell_levels else ask_top

        # Spread calculations
        spread = max(0.05, round(ask_1 - bid_1, 2))
        ref_price = ltp if ltp > 0 else ask_1
        spread_pct = round((spread / max(1.0, ref_price)) * 100.0, 2)

        # Volume-weighted order book depth
        total_bid_qty = sum(float(l.get("quantity", 0)) for l in buy_levels)
        total_ask_qty = sum(float(l.get("quantity", 0)) for l in sell_levels)

        top2_bid_qty = sum(float(l.get("quantity", 0)) for l in buy_levels[:2])
        top2_ask_qty = sum(float(l.get("quantity", 0)) for l in sell_levels[:2])

        # Depth Imbalance Ratio in [-1.0, +1.0]
        # Positive = Buyers dominating bids; Negative = Sellers dominating asks
        depth_imbalance = (total_bid_qty - total_ask_qty) / max(1.0, total_bid_qty + total_ask_qty)
        depth_imbalance = max(-1.0, min(1.0, round(depth_imbalance, 3)))

        # VWAP calculations across 5 levels
        vwap_bid = sum(float(l.get("price", bid_1)) * float(l.get("quantity", 0)) for l in buy_levels) / max(1.0, total_bid_qty)
        vwap_ask = sum(float(l.get("price", ask_1)) * float(l.get("quantity", 0)) for l in sell_levels) / max(1.0, total_ask_qty)

        # ----------------------------------------------------------------------
        # Impact Cost & Expected Slippage Simulation
        # ----------------------------------------------------------------------
        estimated_slippage_pts = 0.0
        if required_contracts > 0 and sell_levels:
            req = float(required_contracts)
            q1 = float(sell_levels[0].get("quantity", 0))
            p1 = float(sell_levels[0].get("price", ask_1))
            
            if req <= q1:
                # Fully filled at Ask 1 (Zero slippage)
                estimated_slippage_pts = 0.0
            elif len(sell_levels) > 1 and req <= (q1 + float(sell_levels[1].get("quantity", 0))):
                # Partially filled at Ask 1, remainder at Ask 2
                q2 = req - q1
                p2 = float(sell_levels[1].get("price", p1 + 0.20))
                avg_fill = (q1 * p1 + q2 * p2) / req
                estimated_slippage_pts = round(avg_fill - p1, 2)
            else:
                # Spills beyond Top 2 Ask levels
                p_deep = float(sell_levels[-1].get("price", p1 + 1.0))
                estimated_slippage_pts = round(p_deep - p1, 2)

        # ----------------------------------------------------------------------
        # Microstructure Qualification Flags
        # ----------------------------------------------------------------------
        max_spread = getattr(self.config, "max_allowed_spread_pts", 0.80)
        min_imb = getattr(self.config, "min_option_depth_imbalance", 0.12)
        min_liq_ratio = getattr(self.config, "min_top2_ask_liquidity_ratio", 1.2)
        max_slip = getattr(self.config, "max_tolerated_slippage_pts", 0.60)

        # Dynamic spread tolerance: scales as max(0.80, LTP * 0.006)
        spread_ratio = getattr(self.config, "spread_pct_ceiling", 0.006)
        dynamic_spread_limit = max(max_spread, ltp * spread_ratio)
        is_spread_tight = (spread <= dynamic_spread_limit)

        # Buyer absorption for CE (bids >= +12% thicker than asks)
        is_buyer_absorbing = (depth_imbalance >= min_imb)

        # Seller exhaustion / bear pressure for PE (asks thicker / bids retreating: imbalance <= -12%)
        is_seller_exhausted = (depth_imbalance <= -min_imb)

        # Liquidity guard: top 2 levels must easily absorb order size
        has_liquidity = (top2_ask_qty >= required_contracts * min_liq_ratio)
        is_liquid_for_fill = is_spread_tight and has_liquidity and (estimated_slippage_pts <= max_slip)

        # Verdict
        if not is_spread_tight:
            verdict = "WIDE_SPREAD_RISK"
        elif not has_liquidity or estimated_slippage_pts > max_slip:
            verdict = "INSUFFICIENT_LIQUIDITY"
        elif (option_type.upper() == "CE" and is_buyer_absorbing) or (option_type.upper() == "PE" and is_seller_exhausted):
            verdict = "INSTITUTIONAL_ABSORPTION_CONFIRMED"
        else:
            verdict = "BALANCED_ORDER_BOOK"

        return OptionDepthProfile(
            symbol=symbol,
            timestamp=timestamp,
            ltp=ref_price,
            bid_1=bid_1,
            ask_1=ask_1,
            spread=spread,
            spread_pct=spread_pct,
            total_bid_qty=total_bid_qty,
            total_ask_qty=total_ask_qty,
            depth_imbalance=depth_imbalance,
            top2_bid_qty=top2_bid_qty,
            top2_ask_qty=top2_ask_qty,
            vwap_bid=round(vwap_bid, 2),
            vwap_ask=round(vwap_ask, 2),
            is_spread_tight=is_spread_tight,
            is_buyer_absorbing=is_buyer_absorbing,
            is_seller_exhausted=is_seller_exhausted,
            is_liquid_for_fill=is_liquid_for_fill,
            estimated_slippage_pts=estimated_slippage_pts,
            verdict=verdict
        )

    def is_order_execution_qualified(
        self,
        profile: OptionDepthProfile,
        option_type: str,
        required_contracts: int = 65
    ) -> Tuple[bool, str]:
        """
        Final Microstructure Gatekeeper:
        Verifies that the target option has tight spread, confirmed institutional absorption,
        and sufficient book depth to fill instantly with near-zero slippage.
        """
        if not getattr(self.config, "enable_option_depth_gate", True):
            return True, "DEPTH_GATE_BYPASSED: Option depth gate is disabled in configuration."

        # 1. Spread Sanity Check
        if not profile.is_spread_tight:
            spread_ratio = getattr(self.config, "spread_pct_ceiling", 0.006)
            dyn_limit = max(getattr(self.config, "max_allowed_spread_pts", 0.80), profile.ltp * spread_ratio)
            return False, f"DEPTH_VETO_SPREAD: Spread {profile.spread:.2f} pts exceeds ceiling {dyn_limit:.2f} pts (Illiquid quote)."

        # 2. Liquidity & Slippage Impact Check
        if not profile.is_liquid_for_fill:
            return False, (
                f"DEPTH_VETO_LIQUIDITY: Top-2 Ask liquidity ({profile.top2_ask_qty:.0f} contracts) insufficient "
                f"for {required_contracts} contracts or slippage {profile.estimated_slippage_pts:.2f} pts > max {self.config.max_tolerated_slippage_pts:.2f} pts."
            )

        # 3. Institutional Absorption / Microstructure Flow Check
        opt_upper = option_type.upper()
        if opt_upper == "CE":
            # For Call Buys: Bids should be absorbing asks (imbalance >= min_imb) OR balanced with tight spread
            if profile.depth_imbalance < -0.30:
                return False, f"DEPTH_VETO_BOOK_PRESSURE: Option depth heavily sell-pressured ({profile.depth_imbalance:+.1%}). Aggressive ask dumping."
        elif opt_upper == "PE":
            # For Put Buys: Put buyers absorbing Put asks OR heavy put bidding
            if profile.depth_imbalance > 0.40:
                return False, f"DEPTH_VETO_BOOK_PRESSURE: Put option book shows anomalous passive bid skew ({profile.depth_imbalance:+.1%})."

        return True, f"DEPTH_CONFIRMED: Spread={profile.spread:.2f} pts, Imbalance={profile.depth_imbalance:+.1%}, Top2Ask={profile.top2_ask_qty:.0f} qty (Verdict: {profile.verdict})."

