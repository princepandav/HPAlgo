# -*- coding: utf-8 -*-
"""
HP Algo - Component: Session Lifecycle & Institutional Thesis Engine (Phase 2 & 3)
Author & Lead Quant: Prince Pandav
Document Reference: Master Technical Specification - Multi-Phase Session Lifecycle

Manages time horizons and institutional game-plan discovery:
  1. 09:15 - 09:18 : Opening Scan (Ingests overnight inventory from overnight_inventory.py).
  2. 09:18 - 09:30 : Realignment Window (Tracks 1m/3m ΔOI: Capitulation vs Active Defense).
  3. 09:30 Sharp   : Institutional Thesis Lock (Locks regime, fortress walls, and directive).
  4. 09:30 - 15:15 : Active Confirmation Phase (Enforces thesis + GEX/DEX probabilities).
  5. 15:15 - 15:30 : Session Wind-Down (Square-off mode, blocks new entries).

Includes instant mid-session catch-up fallback if started after 09:30 AM.
"""

from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, time
import logging

try:
    from .models import OvernightInventoryProfile, SessionThesis
    from .overnight_inventory import OvernightInventoryEngine
    from .gex_dex_engine import MarketExposureProfile
except ImportError:
    from models import OvernightInventoryProfile, SessionThesis
    from overnight_inventory import OvernightInventoryEngine
    from gex_dex_engine import MarketExposureProfile

logger = logging.getLogger("HPAlgo.SessionLifecycle")


class SessionLifecycleEngine:
    """Orchestrates market opening phases and locks the day's institutional thesis."""

    def __init__(self, strike_step: float = 50.0):
        self.strike_step = strike_step
        self.overnight_engine = OvernightInventoryEngine(strike_step=strike_step)
        self.thesis: Optional[SessionThesis] = None
        self.opening_chain_oi: Dict[Tuple[float, str], float] = {}
        self.is_thesis_locked: bool = False
        self.session_date: Optional[str] = None

    def reset_session(self, current_date: str):
        """Clears memory at 09:15 AM."""
        self.session_date = current_date
        self.overnight_engine.reset_session()
        self.thesis = None
        self.opening_chain_oi.clear()
        self.is_thesis_locked = False

    def ingest_opening_baseline(
        self,
        timestamp: datetime,
        opening_spot: float,
        prev_close_spot: float,
        option_chain: List[Dict[str, Any]]
    ) -> OvernightInventoryProfile:
        """Records initial 09:15 AM OI baselines and analyzes overnight trap status."""
        for item in option_chain:
            k = float(item.get("strike", 0.0))
            if k <= 0:
                continue
            ce_oi = float((item.get("ce", {}) or {}).get("oi", 0.0))
            pe_oi = float((item.get("pe", {}) or {}).get("oi", 0.0))
            self.opening_chain_oi[(k, "CE")] = ce_oi
            self.opening_chain_oi[(k, "PE")] = pe_oi

        return self.overnight_engine.analyze_opening_inventory(
            timestamp, opening_spot, prev_close_spot, option_chain
        )

    def calculate_morning_delta_oi(
        self,
        option_chain: List[Dict[str, Any]]
    ) -> Tuple[float, float, Dict[float, float], Dict[float, float]]:
        """
        Calculates cumulative ΔOI since 09:15 across all strikes.
        Returns: (total_pe_doi, total_ce_doi, pe_doi_by_strike, ce_doi_by_strike)
        """
        total_pe_doi = 0.0
        total_ce_doi = 0.0
        pe_doi_by_strike = {}
        ce_doi_by_strike = {}

        for item in option_chain:
            k = float(item.get("strike", 0.0))
            if k <= 0:
                continue
            ce_oi = float((item.get("ce", {}) or {}).get("oi", 0.0))
            pe_oi = float((item.get("pe", {}) or {}).get("oi", 0.0))

            ce_open = self.opening_chain_oi.get((k, "CE"), ce_oi)
            pe_open = self.opening_chain_oi.get((k, "PE"), pe_oi)

            ce_doi = ce_oi - ce_open
            pe_doi = pe_oi - pe_open

            total_ce_doi += ce_doi
            total_pe_doi += pe_doi
            ce_doi_by_strike[k] = ce_doi
            pe_doi_by_strike[k] = pe_doi

        return total_pe_doi, total_ce_doi, pe_doi_by_strike, ce_doi_by_strike

    def lock_institutional_thesis(
        self,
        timestamp: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        gex_dex_profile: MarketExposureProfile,
        expiry_str: str = ""
    ) -> SessionThesis:
        """
        Executes at 09:30 AM (or fast catch-up upon startup):
        Synthesizes Overnight Traps + Morning ΔOI Realignment + GEX/DEX to lock the Day's Thesis.
        """
        total_pe_doi, total_ce_doi, pe_doi_map, ce_doi_map = self.calculate_morning_delta_oi(option_chain)

        # 1. Identify Fortress Walls based on morning writing
        # Fortress Support: Strike <= Spot with highest PE ΔOI (or highest PE OI)
        puts_below = {k: v for k, v in pe_doi_map.items() if k <= spot_price}
        if puts_below and max(puts_below.values()) > 0:
            support_strike = max(puts_below.items(), key=lambda x: x[1])[0]
        else:
            support_strike = gex_dex_profile.put_wall_strike

        # Fortress Resistance: Strike >= Spot with highest CE ΔOI (or highest CE OI)
        calls_above = {k: v for k, v in ce_doi_map.items() if k >= spot_price}
        if calls_above and max(calls_above.values()) > 0:
            resistance_strike = max(calls_above.items(), key=lambda x: x[1])[0]
        else:
            resistance_strike = gex_dex_profile.call_wall_strike

        corridor_width = max(resistance_strike - support_strike, 50.0)

        # 2. Extract Option Premiums for Fortress Walls
        chain_by_k = {float(item.get("strike", 0)): item for item in option_chain}
        supp_item = chain_by_k.get(support_strike, {})
        res_item = chain_by_k.get(resistance_strike, {})

        supp_ltp = float((supp_item.get("pe", {}) or {}).get("ltp", 0.0))
        res_ltp = float((res_item.get("ce", {}) or {}).get("ltp", 0.0))

        clean_exp = str(expiry_str).replace("-", "").upper()
        supp_sym = f"NIFTY{clean_exp}{int(support_strike)}PE"
        res_sym = f"NIFTY{clean_exp}{int(resistance_strike)}CE"

        # 3. Classify Institutional Commitment & Thesis
        trap_prof = self.overnight_engine.profile
        trap_context = trap_prof.overnight_bias if trap_prof else "UNKNOWN_BASELINE"

        p_bull = gex_dex_profile.p_bullish_conviction
        p_bear = gex_dex_profile.p_bearish_conviction

        # Net Realignment ΔOI ratio
        doi_denom = total_pe_doi + total_ce_doi
        doi_bias = (total_pe_doi - total_ce_doi) / doi_denom if doi_denom > 0 else 0.0

        if p_bull > 0.60 or (trap_context == "CALLS_TRAPPED" and total_pe_doi > total_ce_doi):
            regime = "TRENDING_BULLISH"
            dominant_party = "PUT_WRITERS"
            morning_commit = "CALL_COVERING_PUT_RAMPING"
            directive = "ONLY_BUY_CALLS"
        elif p_bear > 0.60 or (trap_context == "PUTS_TRAPPED" and total_ce_doi > total_pe_doi):
            regime = "TRENDING_BEARISH"
            dominant_party = "CALL_WRITERS"
            morning_commit = "PUT_UNWINDING_CALL_RAMPING"
            directive = "ONLY_BUY_PUTS"
        else:
            regime = "PINNED_RANGE"
            dominant_party = "STRADDLE_SELLERS"
            morning_commit = "BALANCED_TWO_WAY_WRITING"
            directive = "RANGE_BOUND_FADE"

        thesis = SessionThesis(
            timestamp=timestamp,
            regime=regime,
            dominant_party=dominant_party,
            fortress_support_strike=support_strike,
            fortress_resistance_strike=resistance_strike,
            support_option_symbol=supp_sym,
            resistance_option_symbol=res_sym,
            support_option_ltp=supp_ltp,
            resistance_option_ltp=res_ltp,
            corridor_width_pts=corridor_width,
            overnight_trap_context=trap_context,
            morning_commitment=morning_commit,
            strategy_directive=directive,
            is_locked=True
        )

        self.thesis = thesis
        self.is_thesis_locked = True
        return thesis

    def update_lifecycle_state(
        self,
        current_time: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        gex_dex_profile: MarketExposureProfile,
        expiry_str: str = ""
    ) -> Tuple[str, Optional[SessionThesis]]:
        """
        Advances session state machine based on current wall-clock time:
          - 09:15 to 09:18: "OPENING_SCAN"
          - 09:18 to 09:30: "REALIGNMENT_DISCOVERY"
          - 09:30 to 15:15: "ACTIVE_CONFIRMATION" (Thesis locked)
          - 15:15 to 15:30: "SESSION_WIND_DOWN"
        """
        t = current_time.time()
        t_915 = time(9, 15)
        t_918 = time(9, 18)
        t_930 = time(9, 30)
        t_1515 = time(15, 15)

        # Baseline capture
        if not self.opening_chain_oi and option_chain:
            self.ingest_opening_baseline(current_time, spot_price, spot_price, option_chain)

        if t < t_918:
            return "OPENING_SCAN", self.thesis
        elif t < t_930:
            return "REALIGNMENT_DISCOVERY", self.thesis
        elif t <= t_1515:
            if not self.is_thesis_locked:
                self.lock_institutional_thesis(
                    current_time, spot_price, option_chain, gex_dex_profile, expiry_str
                )
            return "ACTIVE_CONFIRMATION", self.thesis
        else:
            return "SESSION_WIND_DOWN", self.thesis

    def is_trade_allowed_by_thesis(self, direction: str) -> Tuple[bool, str]:
        """
        Confirmation Gate: Verifies incoming signal against the day's locked institutional thesis.
        Prevents buying against institutional market maker flow.
        """
        if not self.thesis or not self.thesis.is_locked:
            return True, "THESIS_WARMUP: Permissive execution during warmup."

        if self.thesis.strategy_directive == "ONLY_BUY_CALLS" and direction == "BUY_PUT":
            return False, f"THESIS_VETO: Thesis is {self.thesis.regime} (Dominance: {self.thesis.dominant_party}). All PUT entries blocked."

        if self.thesis.strategy_directive == "ONLY_BUY_PUTS" and direction == "BUY_CALL":
            return False, f"THESIS_VETO: Thesis is {self.thesis.regime} (Dominance: {self.thesis.dominant_party}). All CALL entries blocked."

        return True, "THESIS_CONFIRMED: Trade aligns with institutional stance."

