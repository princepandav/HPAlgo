# -*- coding: utf-8 -*-
"""
HP Algo - Component: Session Lifecycle & Dynamic Institutional Thesis Engine (Phase 2 & 3)
Author & Lead Quant: Prince Pandav
Document Reference: Master Technical Specification - Multi-Phase Session Lifecycle

Manages time horizons and institutional game-plan discovery:
  1. 09:15 - 09:18 : Opening Scan (Ingests overnight inventory from overnight_inventory.py).
  2. 09:18 - 09:30 : Realignment Window (Tracks 1m/3m ΔOI: Capitulation vs Active Defense).
  3. 09:30 Sharp   : Institutional Thesis Lock (Locks initial baseline regime, fortress walls, and directive).
  4. 09:30 - 15:15 : Dynamic 30-Minute Evolution & Active Confirmation Phase:
                     - Checks market regime evolution every 30 minutes.
                     - Ingests real-time 10-point Futures Bid-Ask Order Flow (CVD, Depth Imbalance, POC).
                     - Ingests Option Cluster PCR shifts and GEX/DEX conviction over the last 30 minutes.
                     - Dynamically adapts directive (ONLY_BUY_CALLS <-> ONLY_BUY_PUTS <-> RANGE_BOUND_FADE)
                       with mathematical hysteresis to prevent thrashing.
  5. 15:15 - 15:30 : Session Wind-Down (Square-off mode, blocks new entries).

Includes instant mid-session catch-up fallback if started after 09:30 AM.
"""

import math
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, time, timedelta
import logging

try:
    from .models import OvernightInventoryProfile, SessionThesis, StrikeTerritoryProfile
    from .overnight_inventory import OvernightInventoryEngine
    from .gex_dex_engine import MarketExposureProfile
except ImportError:
    from models import OvernightInventoryProfile, SessionThesis, StrikeTerritoryProfile
    from overnight_inventory import OvernightInventoryEngine
    from gex_dex_engine import MarketExposureProfile

logger = logging.getLogger("HPAlgo.SessionLifecycle")


class SessionLifecycleEngine:
    """
    Orchestrates market opening phases, locks initial 09:30 AM thesis,
    and evolves the institutional directive every 30 minutes using real-time
    Futures order flow and Options cluster dynamics.
    """

    def __init__(self, strike_step: float = 50.0, config: Optional[Any] = None):
        self.strike_step = strike_step
        self.config = config
        self.overnight_engine = OvernightInventoryEngine(strike_step=strike_step)
        self.thesis: Optional[SessionThesis] = None
        self.opening_chain_oi: Dict[Tuple[float, str], float] = {}
        self.is_thesis_locked: bool = False
        self.session_date: Optional[str] = None
        self.last_thesis_eval_time: Optional[datetime] = None
        self.snapshot_history: List[Dict[str, Any]] = []

    def reset_session(self, current_date: str):
        """Clears memory at 09:15 AM."""
        self.session_date = current_date
        self.overnight_engine.reset_session()
        self.thesis = None
        self.opening_chain_oi.clear()
        self.is_thesis_locked = False
        self.last_thesis_eval_time = None
        self.snapshot_history.clear()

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

    def _record_snapshot(
        self,
        timestamp: datetime,
        spot_price: float,
        cluster_metrics: Optional[Dict[str, Any]],
        gex_dex_profile: MarketExposureProfile,
        futures_engine: Optional[Any]
    ):
        """Maintains rolling memory of 3-minute snapshots for 30m window comparison."""
        snap = {
            "timestamp": timestamp,
            "spot_price": spot_price,
            "cluster_pcr": cluster_metrics.get("cluster_pcr", 1.0) if cluster_metrics else 1.0,
            "atm_pcr": cluster_metrics.get("atm_pcr", 1.0) if cluster_metrics else 1.0,
            "net_dex_cr": gex_dex_profile.net_writer_dex_cr,
            "net_gex_cr": gex_dex_profile.net_gex_cr,
            "p_bull": gex_dex_profile.p_bullish_conviction,
            "p_bear": gex_dex_profile.p_bearish_conviction,
            "poc_zone": getattr(futures_engine, "active_poc_zone", spot_price) if futures_engine else spot_price
        }
        self.snapshot_history.append(snap)
        # Prune snapshots older than 90 minutes
        cutoff = timestamp - timedelta(minutes=90)
        self.snapshot_history = [s for s in self.snapshot_history if s["timestamp"] >= cutoff]

    def _get_30m_snapshot(self, current_time: datetime) -> Optional[Dict[str, Any]]:
        """Finds the historical snapshot nearest to 30 minutes ago."""
        target_time = current_time - timedelta(minutes=30)
        # Select snapshots that are at least 18 minutes old
        valid = [s for s in self.snapshot_history if (current_time - s["timestamp"]).total_seconds() >= 18 * 60]
        if not valid:
            return self.snapshot_history[0] if self.snapshot_history else None
        return min(valid, key=lambda s: abs((s["timestamp"] - target_time).total_seconds()))

    def lock_institutional_thesis(
        self,
        timestamp: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        gex_dex_profile: MarketExposureProfile,
        expiry_str: str = "",
        futures_engine: Optional[Any] = None,
        cluster_metrics: Optional[Dict[str, Any]] = None
    ) -> SessionThesis:
        """
        Executes at 09:30 AM (or fast catch-up upon startup):
        Synthesizes Overnight Traps + Morning ΔOI Realignment + GEX/DEX to lock the initial Day's Thesis.
        """
        total_pe_doi, total_ce_doi, pe_doi_map, ce_doi_map = self.calculate_morning_delta_oi(option_chain)

        # 1. Identify Fortress Walls based on morning writing
        puts_below = {k: v for k, v in pe_doi_map.items() if k <= spot_price}
        if puts_below and max(puts_below.values()) > 0:
            support_strike = max(puts_below.items(), key=lambda x: x[1])[0]
        else:
            support_strike = gex_dex_profile.put_wall_strike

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
        zero_flip = gex_dex_profile.zero_gamma_flip

        # Ground Truth Structural Lockout:
        # If market opened with CALLS_TRAPPED (Gap Up) and Spot is above Zero Gamma Flip,
        # Call writers are underwater. ONLY_BUY_PUTS is strictly prohibited unless Spot breaks below Zero Flip.
        # Conversely, if market opened with PUTS_TRAPPED (Gap Down) and Spot is below Zero Gamma Flip,
        # Put writers are underwater. ONLY_BUY_CALLS is strictly prohibited unless Spot breaks above Zero Flip.
        if trap_context == "CALLS_TRAPPED" and spot_price >= zero_flip:
            if p_bull >= 0.50 or total_pe_doi >= total_ce_doi:
                regime = "TRENDING_BULLISH"
                dominant_party = "PUT_WRITERS"
                morning_commit = "CALL_COVERING_PUT_RAMPING"
                directive = "ONLY_BUY_CALLS"
            else:
                regime = "PINNED_RANGE"
                dominant_party = "STRADDLE_SELLERS"
                morning_commit = "BALANCED_TWO_WAY_WRITING"
                directive = "RANGE_BOUND_FADE"

        elif trap_context == "PUTS_TRAPPED" and spot_price <= zero_flip:
            if p_bear >= 0.50 or total_ce_doi >= total_pe_doi:
                regime = "TRENDING_BEARISH"
                dominant_party = "CALL_WRITERS"
                morning_commit = "PUT_UNWINDING_CALL_RAMPING"
                directive = "ONLY_BUY_PUTS"
            else:
                regime = "PINNED_RANGE"
                dominant_party = "STRADDLE_SELLERS"
                morning_commit = "BALANCED_TWO_WAY_WRITING"
                directive = "RANGE_BOUND_FADE"

        else:
            if p_bull > 0.60 and spot_price >= zero_flip:
                regime = "TRENDING_BULLISH"
                dominant_party = "PUT_WRITERS"
                morning_commit = "CALL_COVERING_PUT_RAMPING"
                directive = "ONLY_BUY_CALLS"
            elif p_bear > 0.60 and spot_price <= zero_flip:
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
            is_locked=True,
            evolution_count=0,
            last_updated_time=timestamp,
            update_reason="INITIAL_0930_LOCK"
        )

        self.thesis = thesis
        self.is_thesis_locked = True
        self.last_thesis_eval_time = timestamp
        self._record_snapshot(timestamp, spot_price, cluster_metrics, gex_dex_profile, futures_engine)
        return thesis

    def evaluate_and_evolve_thesis(
        self,
        current_time: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        gex_dex_profile: MarketExposureProfile,
        expiry_str: str = "",
        futures_engine: Optional[Any] = None,
        cluster_metrics: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, Optional[SessionThesis]]:
        """
        Dynamically evaluates market regime changes over the last 30 minutes:
          - Analyzes real-time Futures Bid-Ask Order Flow (CVD, Depth Imbalance, POC).
          - Analyzes Option Cluster PCR shifts (ΔPCR) and GEX/DEX directional migration.
          - Applies machine learning multi-factor scoring with hysteresis to update directive.
        """
        if not self.thesis or not self.is_thesis_locked:
            return False, self.thesis

        if self.config and not getattr(self.config, "enable_dynamic_thesis_evolution", True):
            return False, self.thesis

        reeval_mins = getattr(self.config, "thesis_reeval_interval_mins", 30.0) if self.config else 30.0
        transition_thresh = getattr(self.config, "thesis_transition_threshold", 0.22) if self.config else 0.22
        pcr_shift_thresh = getattr(self.config, "thesis_pcr_shift_threshold", 0.25) if self.config else 0.25

        last_eval = self.last_thesis_eval_time or self.thesis.timestamp
        elapsed_mins = (current_time - last_eval).total_seconds() / 60.0

        # Check only every 30 minutes (or configured interval)
        if elapsed_mins < reeval_mins:
            return False, self.thesis

        past_snap = self._get_30m_snapshot(current_time)
        if not past_snap:
            self.last_thesis_eval_time = current_time
            return False, self.thesis

        # ----------------------------------------------------------------------
        # 1. Option Cluster & Greeks Shift (Last 30 Minutes)
        # ----------------------------------------------------------------------
        current_pcr = cluster_metrics.get("cluster_pcr", 1.0) if cluster_metrics else 1.0
        past_pcr = past_snap.get("cluster_pcr", current_pcr)
        delta_pcr = current_pcr - past_pcr
        pcr_score = math.tanh(delta_pcr * 2.0)  # [-1.0, +1.0]

        gex_score = gex_dex_profile.p_bullish_conviction - gex_dex_profile.p_bearish_conviction  # [-1.0, +1.0]

        # ----------------------------------------------------------------------
        # 2. Futures Real-Time Order Flow Footprint (Last 30 Minutes)
        # ----------------------------------------------------------------------
        fut_score = 0.0
        recent_cvd = 0.0
        depth_imb = 0.0
        poc_shift = 0.0

        if futures_engine and hasattr(futures_engine, "get_10pt_zone_matrix"):
            matrix = futures_engine.get_10pt_zone_matrix()
            if matrix:
                # Aggregate CVD and volume across top active zones
                recent_cvd = sum(z.get("delta_volume", 0.0) for z in matrix[:5])
                total_v = sum(z.get("total_volume", 0.0) for z in matrix[:5])
                net_flow_ratio = recent_cvd / max(1.0, total_v)
                depth_imb = sum(z.get("depth_imbalance", 0.0) for z in matrix[:3]) / max(1, len(matrix[:3]))
                poc_shift = getattr(futures_engine, "active_poc_zone", spot_price) - past_snap.get("poc_zone", spot_price)

                fut_score = 0.45 * net_flow_ratio + 0.35 * depth_imb + 0.20 * math.tanh(poc_shift / 25.0)
                fut_score = max(-1.0, min(1.0, fut_score))
        else:
            d_spot = spot_price - past_snap.get("spot_price", spot_price)
            fut_score = math.tanh(d_spot / 25.0)

        # ----------------------------------------------------------------------
        # 3. Machine Learning Composite 30-Minute Transition Score
        # ----------------------------------------------------------------------
        # 40% Futures Order Flow + 35% Cluster PCR Shift + 25% GEX/DEX Conviction
        s_transition = round(0.40 * fut_score + 0.35 * pcr_score + 0.25 * gex_score, 3)
        s_transition = max(-1.0, min(1.0, s_transition))

        # ----------------------------------------------------------------------
        # 4. Multi-Regime Classification with Anti-Thrashing Hysteresis
        # ----------------------------------------------------------------------
        old_directive = self.thesis.strategy_directive
        old_regime = self.thesis.regime
        old_dominant = self.thesis.dominant_party

        new_regime = old_regime
        new_dominant = old_dominant
        new_directive = old_directive
        reason = ""

        # Bullish Shift (Put Writers Takeover):
        if s_transition >= transition_thresh and (current_pcr >= 1.05 or delta_pcr >= pcr_shift_thresh):
            new_regime = "TRENDING_BULLISH"
            new_dominant = "PUT_WRITERS"
            new_directive = "ONLY_BUY_CALLS"
            reason = (
                f"30m Bullish Reversal: Score={s_transition:+.2f} | Fut CVD={recent_cvd:+,.0f} | "
                f"Cluster PCR={current_pcr:.2f} (Shift={delta_pcr:+.2f})"
            )

        # Bearish Shift (Call Writers Takeover):
        elif s_transition <= -transition_thresh and (current_pcr <= 0.95 or delta_pcr <= -pcr_shift_thresh):
            new_regime = "TRENDING_BEARISH"
            new_dominant = "CALL_WRITERS"
            new_directive = "ONLY_BUY_PUTS"
            reason = (
                f"30m Bearish Breakdown: Score={s_transition:+.2f} | Fut CVD={recent_cvd:+,.0f} | "
                f"Cluster PCR={current_pcr:.2f} (Shift={delta_pcr:+.2f})"
            )

        # Range Pinning (Balanced Two-Way Writing / Mean Reverting):
        elif abs(s_transition) < 0.18 and 0.85 <= current_pcr <= 1.20:
            new_regime = "PINNED_RANGE"
            new_dominant = "STRADDLE_SELLERS"
            new_directive = "RANGE_BOUND_FADE"
            reason = f"30m Corridor Pinning: Order flow balanced in corridor. Score={s_transition:+.2f} | PCR={current_pcr:.2f}"

        # ----------------------------------------------------------------------
        # 5. Execute Evolution if Stance Changed
        # ----------------------------------------------------------------------
        has_evolved = (new_directive != old_directive)
        self.last_thesis_eval_time = current_time

        if has_evolved:
            self.thesis.evolution_count += 1
            self.thesis.regime = new_regime
            self.thesis.dominant_party = new_dominant
            self.thesis.strategy_directive = new_directive
            self.thesis.last_updated_time = current_time
            self.thesis.update_reason = reason

            # Re-anchor Fortress Walls to current active walls
            self.thesis.fortress_support_strike = gex_dex_profile.put_wall_strike
            self.thesis.fortress_resistance_strike = gex_dex_profile.call_wall_strike
            self.thesis.corridor_width_pts = max(50.0, self.thesis.fortress_resistance_strike - self.thesis.fortress_support_strike)

            chain_by_k = {float(item.get("strike", 0)): item for item in option_chain}
            supp_item = chain_by_k.get(self.thesis.fortress_support_strike, {})
            res_item = chain_by_k.get(self.thesis.fortress_resistance_strike, {})
            self.thesis.support_option_ltp = float((supp_item.get("pe", {}) or {}).get("ltp", self.thesis.support_option_ltp))
            self.thesis.resistance_option_ltp = float((res_item.get("ce", {}) or {}).get("ltp", self.thesis.resistance_option_ltp))

            clean_exp = str(expiry_str).replace("-", "").upper()
            if clean_exp:
                self.thesis.support_option_symbol = f"NIFTY{clean_exp}{int(self.thesis.fortress_support_strike)}PE"
                self.thesis.resistance_option_symbol = f"NIFTY{clean_exp}{int(self.thesis.fortress_resistance_strike)}CE"

            logger.info("=" * 70)
            logger.info(
                f"[DYNAMIC THESIS EVOLUTION #{self.thesis.evolution_count}: {current_time.strftime('%H:%M:%S')} IST]\n"
                f"  • Directive Transition : {old_directive} ──> {new_directive}\n"
                f"  • Dominant Party       : {old_dominant} ──> {new_dominant}\n"
                f"  • Market Working Regime: {old_regime} ──> {new_regime}\n"
                f"  • Order Flow Shift     : Fut Score={fut_score:+.2f} | 30m Score={s_transition:+.2f}\n"
                f"  • Option Cluster PCR   : {past_pcr:.2f} ──> {current_pcr:.2f} (Shift={delta_pcr:+.2f})\n"
                f"  • Fortress Boundaries  : Support={self.thesis.fortress_support_strike:.0f} PE | Resistance={self.thesis.fortress_resistance_strike:.0f} CE\n"
                f"  • Evolution Rationale  : {reason}"
            )
            logger.info("=" * 70)

        return has_evolved, self.thesis

    def update_lifecycle_state(
        self,
        current_time: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        gex_dex_profile: MarketExposureProfile,
        expiry_str: str = "",
        futures_engine: Optional[Any] = None,
        cluster_metrics: Optional[Dict[str, Any]] = None
    ) -> Tuple[str, Optional[SessionThesis]]:
        """
        Advances session state machine based on current wall-clock time:
          - 09:15 to 09:18: "OPENING_SCAN"
          - 09:18 to 09:30: "REALIGNMENT_DISCOVERY"
          - 09:30 to 15:15: "ACTIVE_CONFIRMATION" (Thesis locked at 09:30, dynamically evolved every 30m)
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
                    current_time, spot_price, option_chain, gex_dex_profile, expiry_str,
                    futures_engine=futures_engine, cluster_metrics=cluster_metrics
                )
            else:
                # Record rolling snapshot for 30m window
                self._record_snapshot(current_time, spot_price, cluster_metrics, gex_dex_profile, futures_engine)
                # Check for 30-minute dynamic thesis evolution
                self.evaluate_and_evolve_thesis(
                    current_time, spot_price, option_chain, gex_dex_profile, expiry_str, futures_engine, cluster_metrics
                )
            return "ACTIVE_CONFIRMATION", self.thesis
        else:
            return "SESSION_WIND_DOWN", self.thesis

    def calculate_dynamic_pcr_thresholds(
        self,
        cluster_metrics: Optional[Dict[str, Any]] = None,
        strike_matrix: Optional[Any] = None,
        atm_pcr: Optional[float] = None
    ) -> Tuple[float, float]:
        """
        Calculates dynamic support and resistance PCR thresholds relative to current market baseline.
        Replaces rigid static thresholds (e.g. 0.70 / 1.25) because market is non-stationary.
        """
        if atm_pcr is None:
            atm_pcr = 1.0
            if cluster_metrics:
                atm_pcr = float(cluster_metrics.get("atm_pcr", cluster_metrics.get("cluster_pcr", 1.0)))
            elif strike_matrix and hasattr(strike_matrix, "strikes") and strike_matrix.strikes:
                atm_k = getattr(strike_matrix, "atm_strike", None)
                if atm_k and atm_k in strike_matrix.strikes:
                    prof = strike_matrix.strikes[atm_k]
                    if prof.ce_oi > 0:
                        atm_pcr = prof.pe_oi / prof.ce_oi

        # Dynamic Bullish Support Threshold:
        # In a high-PCR environment (e.g. 1.40), threshold scales up to 1.35
        # In a low-PCR environment (e.g. 0.80), threshold adjusts to 1.15
        supp_thresh = round(max(1.15, min(1.50, atm_pcr * 1.05)), 2)

        # Dynamic Bearish Resistance Threshold:
        # In a high-PCR environment (e.g. 1.40), 0.70 is too low to be resistance -> adjusted up to 0.85
        # In a low-PCR environment (e.g. 0.80), threshold scales down to 0.75
        resist_thresh = round(min(0.85, max(0.60, atm_pcr * 0.90)), 2)

        return supp_thresh, resist_thresh

    def evaluate_strike_territory(
        self,
        strike: float,
        spot_price: float,
        strike_matrix: Optional[Any] = None,
        cluster_metrics: Optional[Dict[str, Any]] = None
    ) -> StrikeTerritoryProfile:
        """
        Evaluates the dynamic institutional territory at a specific strike node K.
        Determines whether the strike is an unbreakable Put Writer Fortress, Call Writer Ceiling,
        or Contested Corridor, dynamically dictating whether only Calls or Puts can be traded.
        """
        supp_thresh, resist_thresh = self.calculate_dynamic_pcr_thresholds(cluster_metrics, strike_matrix)

        # Extract strike profile if available
        strike_pcr = 1.0
        change_pcr = 1.0
        dom_score = 1.0
        pe_oi = 0.0
        ce_oi = 0.0
        pe_doi = 0.0
        ce_doi = 0.0

        if strike_matrix and hasattr(strike_matrix, "strikes") and strike in strike_matrix.strikes:
            prof = strike_matrix.strikes[strike]
            pe_oi = prof.pe_oi
            ce_oi = prof.ce_oi
            pe_doi = prof.pe_change_oi
            ce_doi = prof.ce_change_oi
            strike_pcr = prof.strike_pcr
            dom_score = prof.dominance_score
        elif cluster_metrics:
            strike_pcr = float(cluster_metrics.get("cluster_pcr", 1.0))
            dom_score = strike_pcr

        change_pcr = round(max(0.0, pe_doi) / max(1.0, max(0.0, ce_doi)), 2) if (pe_doi != 0 or ce_doi != 0) else strike_pcr

        # Territory Classification:
        # 1. HEAVY_PUT_WRITER_ZONE (Unbreakable Support Floor):
        # Strike PCR >= Dynamic Support Threshold OR (Dominance >= 1.25 and Put Writers adding/defending OI)
        is_heavy_put = (strike_pcr >= supp_thresh) or (dom_score >= 1.25 and pe_doi >= -10000)

        # 2. HEAVY_CALL_WRITER_ZONE (Capped Resistance Ceiling):
        # Strike PCR <= Dynamic Resistance Threshold OR (Dominance <= 0.75 and Call Writers adding/defending OI)
        is_heavy_call = (strike_pcr <= resist_thresh) or (dom_score <= 0.75 and ce_doi >= -10000)

        if is_heavy_put and not is_heavy_call:
            territory_type = "HEAVY_PUT_WRITER_ZONE"
            dynamic_directive = "ONLY_BUY_CALLS"
            confidence = min(0.98, max(0.75, 0.50 + (dom_score - 1.0) * 0.25))
            reason = (
                f"Heavy Put Writer Fortress at {int(strike)}: Strike PCR={strike_pcr:.2f} >= {supp_thresh:.2f} "
                f"(D={dom_score:.2f}, ΔPE_OI={pe_doi:+,.0f}). Directive is dynamically locked to ONLY_BUY_CALLS."
            )
        elif is_heavy_call and not is_heavy_put:
            territory_type = "HEAVY_CALL_WRITER_ZONE"
            dynamic_directive = "ONLY_BUY_PUTS"
            confidence = min(0.98, max(0.75, 0.50 + (1.0 - dom_score) * 0.25))
            reason = (
                f"Heavy Call Writer Fortress at {int(strike)}: Strike PCR={strike_pcr:.2f} <= {resist_thresh:.2f} "
                f"(D={dom_score:.2f}, ΔCE_OI={ce_doi:+,.0f}). Directive is dynamically locked to ONLY_BUY_PUTS."
            )
        else:
            territory_type = "CONTESTED_CORRIDOR"
            if self.thesis and self.thesis.strategy_directive in ("ONLY_BUY_CALLS", "ONLY_BUY_PUTS"):
                dynamic_directive = self.thesis.strategy_directive
            else:
                dynamic_directive = "RANGE_BOUND_FADE"
            confidence = 0.65
            reason = f"Contested Strike Corridor at {int(strike)}: PCR={strike_pcr:.2f} in neutral band [{resist_thresh:.2f}, {supp_thresh:.2f}]."

        return StrikeTerritoryProfile(
            strike=strike,
            spot_price=spot_price,
            strike_pcr=strike_pcr,
            change_pcr=change_pcr,
            dominance_score=dom_score,
            dynamic_supp_thresh=supp_thresh,
            dynamic_resist_thresh=resist_thresh,
            territory_type=territory_type,
            dynamic_directive=dynamic_directive,
            confidence=confidence,
            reason=reason
        )

    def is_trade_allowed_by_thesis(
        self,
        direction: str,
        spot_price: Optional[float] = None,
        strike: Optional[float] = None,
        strike_matrix: Optional[Any] = None,
        cluster_metrics: Optional[Dict[str, Any]] = None
    ) -> Tuple[bool, str]:
        """
        Confirmation Gate: Verifies incoming signal against the Dynamic Strike Territory and Session Thesis.
        Prevents buying against local or macro institutional market maker flow.
        """
        is_put = direction.upper() in ("BUY_PUT", "BUY_PE", "PUT", "PE")
        is_call = direction.upper() in ("BUY_CALL", "BUY_CE", "CALL", "CE")

        # 1. Strike-Level Dynamic Territory Check (Highest Granularity)
        if strike is not None and spot_price is not None:
            territory = self.evaluate_strike_territory(
                strike=strike,
                spot_price=spot_price,
                strike_matrix=strike_matrix,
                cluster_metrics=cluster_metrics
            )
            if territory.territory_type == "HEAVY_PUT_WRITER_ZONE" and is_put:
                return False, (
                    f"DYNAMIC_THESIS_VETO: Strike {int(strike)} is a HEAVY_PUT_WRITER_ZONE "
                    f"(PCR={territory.strike_pcr:.2f}, D={territory.dominance_score:.2f}). "
                    f"All PUT entries strictly blocked into Put Writer Fortress!"
                )
            if territory.territory_type == "HEAVY_CALL_WRITER_ZONE" and is_call:
                return False, (
                    f"DYNAMIC_THESIS_VETO: Strike {int(strike)} is a HEAVY_CALL_WRITER_ZONE "
                    f"(PCR={territory.strike_pcr:.2f}, D={territory.dominance_score:.2f}). "
                    f"All CALL entries strictly blocked into Call Writer Fortress!"
                )

        # 2. Macro Session Thesis Check (Fallback / Global)
        if not self.thesis or not self.thesis.is_locked:
            return True, "THESIS_WARMUP: Permissive execution during warmup."

        if self.thesis.strategy_directive == "ONLY_BUY_CALLS" and is_put:
            return False, f"THESIS_VETO: Global Thesis is {self.thesis.regime} (Dominance: {self.thesis.dominant_party}). All PUT entries blocked."

        if self.thesis.strategy_directive == "ONLY_BUY_PUTS" and is_call:
            return False, f"THESIS_VETO: Global Thesis is {self.thesis.regime} (Dominance: {self.thesis.dominant_party}). All CALL entries blocked."

        return True, "THESIS_CONFIRMED: Trade aligns with institutional stance."
