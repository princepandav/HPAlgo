"""
================================================================================
HP ALGO: UNIFIED STRIKE-CENTRIC MEMORY ARCHITECTURE (MODULE 19)
Author & Lead Quant: Prince Pandav
Target Asset: NIFTY 50 Index (Continuous Options Chain & Round Strike Corridors)
================================================================================
Foundational Law (Prince Pandav):
  1. Price alone has no memory — strikes have memory! In NIFTY 50, all true
     support and resistance levels are strictly 50-point round strike numbers.
  2. Whenever Spot trades within a 10-point buffer of ANY round strike (K ± 10.0 pts),
     the algorithm activates high-speed calculation of strike CE and PE metrics
     (High, Low, LTP, OI, ΔOI, Depth Imbalance, DEX, Futures flow) and captures an
     immutable timestamped StrikeZoneSnapshot.
  3. When Spot re-tests that zone later, the algorithm compares current snapshot S(K, t2)
     against prior snapshot S(K, t1).
  4. The Comparative Differential ΔS(K) evaluates:
     - Vector 1 (Capital Shift): Who added fresh margin? (Put Writers vs Call Writers)
     - Vector 2 (Option Benchmark): Did adverse option break out or reject at t1's High?
     - Vector 3 (Microstructure): Did limit sellers absorb aggressive market orders?
     - Vector 4 (DEX Transition): Did institutional capital lock the floor or ceiling?
  5. Only when comparative institutional absorption is proven does the algo execute
     with strict pure 1:3 Risk-Reward and clamped stop bounds.
================================================================================
"""

import math
import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any

try:
    from strategies.scripts.nifty_dual_engine.config import EngineConfig
    from strategies.scripts.nifty_dual_engine.models import (
        StrikeZoneSnapshot,
        StrikeComparisonVerdict,
    )
except ImportError:
    try:
        from .config import EngineConfig
        from .models import (
            StrikeZoneSnapshot,
            StrikeComparisonVerdict,
        )
    except ImportError:
        from config import EngineConfig
        from models import (
            StrikeZoneSnapshot,
            StrikeComparisonVerdict,
        )

logger = logging.getLogger("NiftyDualEngine.StrikeMemory")


class StrikeMemoryEngine:
    """
    Module 19: Unified Strike-Centric Memory Architecture (SCMA).
    Maintains historical memory of visits, option benchmarks, and capital shifts
    at every 50-point round strike node in NIFTY 50.
    """

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        # Historical snapshots per strike: key = strike (e.g. 25250.0) -> List[StrikeZoneSnapshot]
        self.strike_history: Dict[float, List[StrikeZoneSnapshot]] = {}
        # Last visit timestamp per strike to prevent duplicate snapshots within same tick wave
        self.last_snapshot_time: Dict[float, datetime] = {}
        # Last active strike node visited
        self.current_active_strike: Optional[float] = None
        # Track when Spot transitions from Fairway into Strike Zone
        self.is_currently_in_strike_zone: bool = False

    def reset_session(self):
        """Resets all historical memory for a clean trading session."""
        self.strike_history.clear()
        self.last_snapshot_time.clear()
        self.current_active_strike = None
        self.is_currently_in_strike_zone = False
        logger.info("[*] StrikeMemoryEngine: Session reset complete. Cleared all strike-node historical memory.")

    def find_active_strike_node(
        self,
        spot_price: float,
        buffer_pts: Optional[float] = None
    ) -> Tuple[Optional[float], float, bool]:
        """
        Determines if Spot is inside a 10-point Strike Zone or in the open Fairway.
        Returns:
          (strike_level, distance_to_strike, is_in_zone)
        """
        step = getattr(self.config, "strike_step", 50.0)
        buf = buffer_pts if buffer_pts is not None else getattr(self.config, "strike_zone_buffer_pts", 10.0)

        nearest_strike = float(round(spot_price / step) * step)
        dist = spot_price - nearest_strike
        is_in_zone = abs(dist) <= buf

        return (nearest_strike if is_in_zone else None, dist, is_in_zone)

    def get_visit_count(self, strike: float) -> int:
        """Returns total historical snapshots recorded for strike today."""
        return len(self.strike_history.get(strike, []))

    def get_latest_snapshot(self, strike: float) -> Optional[StrikeZoneSnapshot]:
        """Returns the most recent snapshot for strike."""
        snaps = self.strike_history.get(strike, [])
        return snaps[-1] if snaps else None

    def get_prior_benchmark_snapshot(self, strike: float) -> Optional[StrikeZoneSnapshot]:
        """
        Returns the initial benchmark or prior retest snapshot for comparative analysis.
        If 2 or more snapshots exist, returns the snapshot immediately preceding the current one.
        """
        snaps = self.strike_history.get(strike, [])
        if len(snaps) >= 2:
            return snaps[-2]
        elif len(snaps) == 1:
            return snaps[0]
        return None

    def capture_snapshot(
        self,
        strike: float,
        timestamp: datetime,
        spot_price: float,
        ce_depth_quote: Dict[str, Any],
        pe_depth_quote: Dict[str, Any],
        ce_oi_data: Dict[str, Any],
        pe_oi_data: Dict[str, Any],
        strike_call_dex_cr: float = 0.0,
        strike_put_dex_cr: float = 0.0,
        futures_quote: Optional[Dict[str, Any]] = None,
        futures_regime: str = "NEUTRAL",
        futures_abs_flag: str = "NONE",
        futures_cvd: float = 0.0,
        force_snapshot: bool = False
    ) -> StrikeZoneSnapshot:
        """
        Captures an immutable StrikeZoneSnapshot at strike K and saves to historical memory.
        Enforces a minimum interval between sequential snapshots unless force_snapshot is True.
        """
        min_interval = getattr(self.config, "strike_snapshot_min_interval_sec", 15.0)
        last_t = self.last_snapshot_time.get(strike)

        # Vector 1: Option Price Structure & Benchmarks
        ce_ltp = float(ce_depth_quote.get("ltp", 0.0))
        ce_high = float(ce_depth_quote.get("high", ce_ltp))
        ce_low = float(ce_depth_quote.get("low", ce_ltp))
        ce_open = float(ce_depth_quote.get("open", ce_ltp))
        ce_close = float(ce_depth_quote.get("close", ce_ltp))
        ce_vwap = float(ce_depth_quote.get("vwap", ce_ltp))

        pe_ltp = float(pe_depth_quote.get("ltp", 0.0))
        pe_high = float(pe_depth_quote.get("high", pe_ltp))
        pe_low = float(pe_depth_quote.get("low", pe_ltp))
        pe_open = float(pe_depth_quote.get("open", pe_ltp))
        pe_close = float(pe_depth_quote.get("close", pe_ltp))
        pe_vwap = float(pe_depth_quote.get("vwap", pe_ltp))

        # Vector 2: Open Interest & Capital Distribution
        ce_total_oi = float(ce_oi_data.get("oi", ce_depth_quote.get("oi", 0.0)))
        pe_total_oi = float(pe_oi_data.get("oi", pe_depth_quote.get("oi", 0.0)))
        ce_change_oi = float(ce_oi_data.get("change_oi", ce_oi_data.get("doi", 0.0)))
        pe_change_oi = float(pe_oi_data.get("change_oi", pe_oi_data.get("doi", 0.0)))

        strike_pcr = round(pe_total_oi / max(ce_total_oi, 1.0), 3)

        # Compute Dominance Score D(K)
        pe_mult = 1.0 + (math.copysign(1.0, pe_change_oi) * (abs(pe_change_oi) / max(pe_total_oi, 1.0)))
        ce_mult = 1.0 + (math.copysign(1.0, ce_change_oi) * (abs(ce_change_oi) / max(ce_total_oi, 1.0)))
        pe_eff = max(1.0, pe_total_oi * max(0.2, pe_mult))
        ce_eff = max(1.0, ce_total_oi * max(0.2, ce_mult))
        dom_score = round(pe_eff / ce_eff, 3)

        min_dom = getattr(self.config, "strike_dominance_min_ratio", 1.35)
        ceiling_dom = round(1.0 / min_dom, 3)
        if dom_score >= min_dom and pe_change_oi >= 0:
            role = "BULLISH_DEFENSE_FLOOR"
        elif dom_score <= ceiling_dom and ce_change_oi >= 0:
            role = "RESISTANCE_CEILING"
        elif strike_pcr >= 1.50:
            role = "BULLISH_DEFENSE_FLOOR"
        elif strike_pcr <= 0.65:
            role = "RESISTANCE_CEILING"
        else:
            role = "CONTESTED_NEUTRAL"

        # Vector 3: Microstructure & Order Book Depth
        def extract_depth_metrics(q: Dict[str, Any]) -> Tuple[float, float, float, float]:
            depth = q.get("depth", {})
            bids = depth.get("buy", depth.get("bids", []))
            asks = depth.get("sell", depth.get("asks", []))
            b_p = bids[0]["price"] if bids else q.get("bid", 0.0)
            a_p = asks[0]["price"] if asks else q.get("ask", 0.0)
            spr = round(max(0.05, a_p - b_p), 2) if (a_p > 0 and b_p > 0) else 0.10
            tot_b = sum(b.get("quantity", 0) for b in bids) if bids else float(q.get("bid_qty", 1000))
            tot_a = sum(a.get("quantity", 0) for a in asks) if asks else float(q.get("ask_qty", 1000))
            imb = round((tot_b - tot_a) / max(1.0, tot_b + tot_a), 3)
            top2_ask = float(sum(a.get("quantity", 0) for a in asks[:2])) if len(asks) >= 2 else (float(asks[0].get("quantity", 1000)) if asks else 1000.0)
            return spr, imb, top2_ask, 0.0

        ce_spr, ce_imb, ce_top2, ce_slip = extract_depth_metrics(ce_depth_quote)
        pe_spr, pe_imb, pe_top2, pe_slip = extract_depth_metrics(pe_depth_quote)

        # Extract Implied Volatility (IV) and compute Strike IV Skew
        ce_iv = float(ce_depth_quote.get("iv", ce_oi_data.get("iv", 0.0)) or 14.0)
        pe_iv = float(pe_depth_quote.get("iv", pe_oi_data.get("iv", 0.0)) or 14.0)
        strike_iv_skew = round(pe_iv - ce_iv, 2)
        atm_iv = round((ce_iv + pe_iv) / 2.0, 2)

        # Vector 4: Macro DEX & Futures Order Flow
        fut_q = futures_quote or {}
        fut_p = float(fut_q.get("ltp", fut_q.get("price", spot_price)))
        net_dex_cr = round(strike_put_dex_cr - strike_call_dex_cr, 2)

        visit_idx = self.get_visit_count(strike) + 1

        snapshot = StrikeZoneSnapshot(
            strike=strike,
            timestamp=timestamp,
            visit_index=visit_idx,
            spot_price=spot_price,
            ce_ltp=ce_ltp,
            ce_high=ce_high,
            ce_low=ce_low,
            ce_open=ce_open,
            ce_close=ce_close,
            ce_vwap=ce_vwap,
            ce_iv=ce_iv,
            pe_ltp=pe_ltp,
            pe_high=pe_high,
            pe_low=pe_low,
            pe_open=pe_open,
            pe_close=pe_close,
            pe_vwap=pe_vwap,
            pe_iv=pe_iv,
            strike_iv_skew=strike_iv_skew,
            atm_iv=atm_iv,
            ce_total_oi=ce_total_oi,
            pe_total_oi=pe_total_oi,
            ce_change_oi=ce_change_oi,
            pe_change_oi=pe_change_oi,
            strike_pcr=strike_pcr,
            dominance_score=dom_score,
            role=role,
            ce_spread=ce_spr,
            pe_spread=pe_spr,
            ce_depth_imbalance=ce_imb,
            pe_depth_imbalance=pe_imb,
            ce_top2_ask_qty=ce_top2,
            pe_top2_ask_qty=pe_top2,
            ce_slippage_pts=ce_slip,
            pe_slippage_pts=pe_slip,
            strike_call_dex_cr=strike_call_dex_cr,
            strike_put_dex_cr=strike_put_dex_cr,
            strike_net_dex_cr=net_dex_cr,
            futures_price=fut_p,
            futures_regime=futures_regime,
            futures_absorption_flag=futures_abs_flag,
            futures_cvd=futures_cvd
        )

        # Check interval gating: if too close to last snapshot, update the latest snapshot's high/low
        if not force_snapshot and last_t and (timestamp - last_t).total_seconds() < min_interval:
            if self.strike_history[strike]:
                latest = self.strike_history[strike][-1]
                # Update continuous high/low watermark
                latest.ce_high = max(latest.ce_high, ce_high)
                latest.ce_low = min(latest.ce_low, ce_low) if latest.ce_low > 0 else ce_low
                latest.ce_ltp = ce_ltp
                latest.pe_high = max(latest.pe_high, pe_high)
                latest.pe_low = min(latest.pe_low, pe_low) if latest.pe_low > 0 else pe_low
                latest.pe_ltp = pe_ltp
                latest.spot_price = spot_price
                latest.ce_iv = ce_iv
                latest.pe_iv = pe_iv
                latest.strike_iv_skew = strike_iv_skew
                latest.atm_iv = atm_iv
                return latest

        # Store fresh snapshot
        if strike not in self.strike_history:
            self.strike_history[strike] = []
        self.strike_history[strike].append(snapshot)
        self.last_snapshot_time[strike] = timestamp
        self.current_active_strike = strike
        self.is_currently_in_strike_zone = True

        logger.info(
            f"[STRIKE SNAPSHOT CAPTURED: {int(strike)}] Visit #{visit_idx} @ {timestamp.strftime('%H:%M:%S')} | "
            f"Spot={spot_price:.2f} | Role={role} (D={dom_score:.2f}, PCR={strike_pcr:.2f}) | "
            f"CE: LTP={ce_ltp:.2f} (H={ce_high:.2f}, L={ce_low:.2f}) | "
            f"PE: LTP={pe_ltp:.2f} (H={pe_high:.2f}, L={pe_low:.2f}) | "
            f"Net DEX=Rs. {net_dex_cr:,.0f} Cr"
        )
        return snapshot

    def compare_strike_snapshots(
        self,
        current_snapshot: StrikeZoneSnapshot,
        prior_snapshot: Optional[StrikeZoneSnapshot] = None
    ) -> StrikeComparisonVerdict:
        """
        Executes the 4-Vector Comparative Differential Analysis:
          ΔS(K) = S(K, t2) - S(K, t1)
        Determines who is dominating, whether the adverse option was absorbed, and
        verifies if order execution is approved.
        """
        strike = current_snapshot.strike
        t_curr = current_snapshot.timestamp

        # If no prior snapshot, check historical memory
        if prior_snapshot is None:
            prior_snapshot = self.get_prior_benchmark_snapshot(strike)

        # Baseline: If this is the very first visit to this strike today
        if prior_snapshot is None or prior_snapshot == current_snapshot or current_snapshot.visit_index <= 1:
            return StrikeComparisonVerdict(
                strike=strike,
                timestamp=t_curr,
                prior_timestamp=None,
                visit_count=1,
                spot_price=current_snapshot.spot_price,
                time_elapsed_sec=0.0,
                verdict="FIRST_TOUCH_BENCHMARK",
                approved=False,
                setup_type="NONE",
                conviction="NORMAL",
                confidence_score=0.50,
                reason=f"Strike {int(strike)} initial touch benchmark established. Waiting for retest verification."
            )

        t_prior = prior_snapshot.timestamp
        elapsed_sec = max(1.0, (t_curr - t_prior).total_seconds())

        # Enforce minimum elapsed time to qualify as a true retest
        min_retest_sec = getattr(self.config, "strike_revisit_min_elapsed_sec", 25.0)
        if elapsed_sec < min_retest_sec:
            return StrikeComparisonVerdict(
                strike=strike,
                timestamp=t_curr,
                prior_timestamp=t_prior,
                visit_count=current_snapshot.visit_index,
                spot_price=current_snapshot.spot_price,
                time_elapsed_sec=elapsed_sec,
                verdict="STANDBY",
                approved=False,
                setup_type="NONE",
                conviction="NORMAL",
                confidence_score=0.50,
                reason=f"Retest elapsed time ({elapsed_sec:.1f}s) < required minimum ({min_retest_sec:.1f}s)."
            )

        # ----------------------------------------------------------------------
        # Vector 1: Marginal Capital Accumulation (Δ²OI)
        # ----------------------------------------------------------------------
        delta_pe_oi = current_snapshot.pe_total_oi - prior_snapshot.pe_total_oi
        delta_ce_oi = current_snapshot.ce_total_oi - prior_snapshot.ce_total_oi
        min_doi_diff = getattr(self.config, "strike_marginal_doi_min_threshold", 25000.0)

        # ----------------------------------------------------------------------
        # Vector 2: Option Benchmark & Rejection Analysis
        # ----------------------------------------------------------------------
        # Determine candidate orientation:
        # Bullish Defense Floor -> Target CE (BUY_CALL), Adverse PE
        # Resistance Ceiling   -> Target PE (BUY_PUT), Adverse CE
        # If neutral, orient by current dominance score
        is_bullish = current_snapshot.role == "BULLISH_DEFENSE_FLOOR" or (
            current_snapshot.role == "CONTESTED_NEUTRAL" and current_snapshot.dominance_score >= 1.20
        )
        is_bearish = current_snapshot.role == "RESISTANCE_CEILING" or (
            current_snapshot.role == "CONTESTED_NEUTRAL" and current_snapshot.dominance_score <= 0.80
        )

        test_tol = getattr(self.config, "option_high_test_tolerance_pts", 1.5)
        min_wick = getattr(self.config, "option_rejection_min_wick_ratio", 0.45)
        min_pullback = getattr(self.config, "option_rejection_min_pullback_pts", 2.0)
        max_opt_margin = getattr(self.config, "strike_target_opt_max_expansion_pts", 2.5)

        # Setup 1: Potential Bullish Reversal at Support
        if is_bullish:
            setup_type = "BUY_CALL"
            adverse_type = "PE"
            target_type = "CE"

            # Adverse Option is PE
            adv_prior_high = prior_snapshot.pe_high
            adv_curr_high = current_snapshot.pe_high
            adv_curr_close = current_snapshot.pe_close
            adv_curr_open = current_snapshot.pe_open
            adv_curr_low = current_snapshot.pe_low

            adv_bar_range = max(0.5, adv_curr_high - adv_curr_low)
            adv_upper_wick = adv_curr_high - max(adv_curr_open, adv_curr_close)
            adv_pullback = adv_curr_high - adv_curr_close
            adv_wick_ratio = adv_upper_wick / adv_bar_range

            adv_tested_high = (adv_curr_high >= (adv_prior_high - test_tol)) if adv_prior_high > 0.0 else True
            adv_rejected = (adv_wick_ratio >= min_wick) and (adv_pullback >= min_pullback)
            if adv_prior_high > 0.0:
                adv_rejected = adv_rejected and (adv_curr_close <= adv_prior_high + 1.0)

            # Target Option is CE
            tgt_prior_low = prior_snapshot.ce_low
            tgt_curr_ltp = current_snapshot.ce_ltp
            tgt_expansion = max(0.0, tgt_curr_ltp - tgt_prior_low) if tgt_prior_low > 0.0 else 0.0
            tgt_retest_valid = (tgt_expansion <= max_opt_margin) or (tgt_prior_low <= 0.0)

            # Vector 5: Implied Volatility & High-IV Seller Absorption
            adv_prior_iv = prior_snapshot.pe_iv
            adv_curr_iv = current_snapshot.pe_iv
            adv_iv_shift = round(adv_curr_iv - adv_prior_iv, 2)
            tgt_prior_iv = prior_snapshot.ce_iv
            tgt_curr_iv = current_snapshot.ce_iv
            tgt_iv_shift = round(tgt_curr_iv - tgt_prior_iv, 2)

            # Seller actively selling high IV:
            # Adverse PE tested high level while IV was elevated (>= prior or >= 13.5) and was rejected
            seller_high_iv_abs = adv_tested_high and (adv_curr_iv >= adv_prior_iv - 0.2 or adv_curr_iv >= 13.5) and adv_rejected
            iv_summary = (
                f"Adverse PE IV={adv_curr_iv:.1f}% ({adv_iv_shift:+.1f}%) | "
                f"Target CE IV={tgt_curr_iv:.1f}% ({tgt_iv_shift:+.1f}%) | "
                f"High-IV Absorption={'CONFIRMED' if seller_high_iv_abs else 'NEUTRAL'}"
            )

            # Check if adverse PE is in runaway breakout
            if adv_curr_close >= (adv_curr_high - 0.75) and adv_wick_ratio < 0.20 and adv_curr_high > adv_prior_high:
                return StrikeComparisonVerdict(
                    strike=strike,
                    timestamp=t_curr,
                    prior_timestamp=t_prior,
                    visit_count=current_snapshot.visit_index,
                    spot_price=current_snapshot.spot_price,
                    time_elapsed_sec=elapsed_sec,
                    delta_pe_oi=delta_pe_oi,
                    delta_ce_oi=delta_ce_oi,
                    adverse_option_type="PE",
                    adverse_tested_high=adv_tested_high,
                    adverse_wick_ratio=round(adv_wick_ratio, 3),
                    adverse_pullback_pts=round(adv_pullback, 2),
                    adverse_rejected=False,
                    adverse_iv=round(adv_curr_iv, 2),
                    adverse_iv_shift=adv_iv_shift,
                    target_option_type="CE",
                    target_opt_expansion_pts=round(tgt_expansion, 2),
                    target_retest_valid=tgt_retest_valid,
                    target_iv=round(tgt_curr_iv, 2),
                    target_iv_shift=tgt_iv_shift,
                    seller_high_iv_absorption=False,
                    iv_summary=iv_summary,
                    verdict="TRUE_BREAKOUT_IN_PROGRESS",
                    approved=False,
                    setup_type="BUY_CALL",
                    conviction="LOW",
                    confidence_score=0.20,
                    reason=f"Adverse PE broke out above {adv_prior_high:.2f} to {adv_curr_high:.2f} with zero rejection (Wick={adv_wick_ratio:.1%}). Support broken."
                )

            # Check for confirmed institutional absorption
            # Criteria: Put writers adding or defending OI, Adverse PE rejected, Target CE near zone low
            put_writers_dominant = (delta_pe_oi >= delta_ce_oi) or (current_snapshot.dominance_score >= min_dom)
            confirmed_bullish = adv_tested_high and adv_rejected and put_writers_dominant and tgt_retest_valid

            if confirmed_bullish:
                conf = 0.88 if (delta_pe_oi > min_doi_diff and adv_wick_ratio >= 0.55) else 0.80
                if seller_high_iv_abs:
                    conf = min(0.95, conf + 0.05)
                return StrikeComparisonVerdict(
                    strike=strike,
                    timestamp=t_curr,
                    prior_timestamp=t_prior,
                    visit_count=current_snapshot.visit_index,
                    spot_price=current_snapshot.spot_price,
                    time_elapsed_sec=elapsed_sec,
                    delta_pe_oi=delta_pe_oi,
                    delta_ce_oi=delta_ce_oi,
                    marginal_doi_ratio=round(delta_pe_oi / max(delta_ce_oi, 1.0), 2),
                    adverse_option_type="PE",
                    adverse_tested_high=True,
                    adverse_wick_ratio=round(adv_wick_ratio, 3),
                    adverse_pullback_pts=round(adv_pullback, 2),
                    adverse_rejected=True,
                    adverse_iv=round(adv_curr_iv, 2),
                    adverse_iv_shift=adv_iv_shift,
                    target_option_type="CE",
                    target_opt_expansion_pts=round(tgt_expansion, 2),
                    target_retest_valid=True,
                    target_iv=round(tgt_curr_iv, 2),
                    target_iv_shift=tgt_iv_shift,
                    seller_high_iv_absorption=seller_high_iv_abs,
                    iv_summary=iv_summary,
                    microstructure_absorption_flag=current_snapshot.futures_absorption_flag,
                    dex_capital_shift_cr=round(current_snapshot.strike_net_dex_cr - prior_snapshot.strike_net_dex_cr, 2),
                    verdict="CONFIRMED_BULLISH_ABSORPTION",
                    approved=True,
                    setup_type="BUY_CALL",
                    conviction="HIGH_CONVICTION" if conf >= 0.85 else "NORMAL_CONVICTION",
                    confidence_score=conf,
                    reason=(
                        f"CONFIRMED BULLISH ABSORPTION at {int(strike)}: Adverse PE surged to {adv_curr_high:.2f} "
                        f"(tested {adv_prior_high:.2f}), rejected with {adv_wick_ratio:.1%} wick (-{adv_pullback:.2f} pts pullback). "
                        f"Put Writers dominant (D={current_snapshot.dominance_score:.2f}, ΔPE_OI={delta_pe_oi:+,.0f}). "
                        f"High-IV Absorption={'YES' if seller_high_iv_abs else 'NEUTRAL'}. Target CE at discount."
                    )
                )

        # Setup 2: Potential Bearish Reversal at Resistance
        elif is_bearish:
            setup_type = "BUY_PUT"
            adverse_type = "CE"
            target_type = "PE"

            # Adverse Option is CE
            adv_prior_high = prior_snapshot.ce_high
            adv_curr_high = current_snapshot.ce_high
            adv_curr_close = current_snapshot.ce_close
            adv_curr_open = current_snapshot.ce_open
            adv_curr_low = current_snapshot.ce_low

            adv_bar_range = max(0.5, adv_curr_high - adv_curr_low)
            adv_upper_wick = adv_curr_high - max(adv_curr_open, adv_curr_close)
            adv_pullback = adv_curr_high - adv_curr_close
            adv_wick_ratio = adv_upper_wick / adv_bar_range

            adv_tested_high = (adv_curr_high >= (adv_prior_high - test_tol)) if adv_prior_high > 0.0 else True
            adv_rejected = (adv_wick_ratio >= min_wick) and (adv_pullback >= min_pullback)
            if adv_prior_high > 0.0:
                adv_rejected = adv_rejected and (adv_curr_close <= adv_prior_high + 1.0)

            # Target Option is PE
            tgt_prior_low = prior_snapshot.pe_low
            tgt_curr_ltp = current_snapshot.pe_ltp
            tgt_expansion = max(0.0, tgt_curr_ltp - tgt_prior_low) if tgt_prior_low > 0.0 else 0.0
            tgt_retest_valid = (tgt_expansion <= max_opt_margin) or (tgt_prior_low <= 0.0)

            # Vector 5: Implied Volatility & High-IV Seller Absorption
            adv_prior_iv = prior_snapshot.ce_iv
            adv_curr_iv = current_snapshot.ce_iv
            adv_iv_shift = round(adv_curr_iv - adv_prior_iv, 2)
            tgt_prior_iv = prior_snapshot.pe_iv
            tgt_curr_iv = current_snapshot.pe_iv
            tgt_iv_shift = round(tgt_curr_iv - tgt_prior_iv, 2)

            # Seller actively selling high IV:
            # Adverse CE tested high level while IV was elevated (>= prior or >= 13.5) and was rejected
            seller_high_iv_abs = adv_tested_high and (adv_curr_iv >= adv_prior_iv - 0.2 or adv_curr_iv >= 13.5) and adv_rejected
            iv_summary = (
                f"Adverse CE IV={adv_curr_iv:.1f}% ({adv_iv_shift:+.1f}%) | "
                f"Target PE IV={tgt_curr_iv:.1f}% ({tgt_iv_shift:+.1f}%) | "
                f"High-IV Absorption={'CONFIRMED' if seller_high_iv_abs else 'NEUTRAL'}"
            )

            # Check if adverse CE is in runaway breakout
            if adv_curr_close >= (adv_curr_high - 0.75) and adv_wick_ratio < 0.20 and adv_curr_high > adv_prior_high:
                return StrikeComparisonVerdict(
                    strike=strike,
                    timestamp=t_curr,
                    prior_timestamp=t_prior,
                    visit_count=current_snapshot.visit_index,
                    spot_price=current_snapshot.spot_price,
                    time_elapsed_sec=elapsed_sec,
                    delta_pe_oi=delta_pe_oi,
                    delta_ce_oi=delta_ce_oi,
                    adverse_option_type="CE",
                    adverse_tested_high=adv_tested_high,
                    adverse_wick_ratio=round(adv_wick_ratio, 3),
                    adverse_pullback_pts=round(adv_pullback, 2),
                    adverse_rejected=False,
                    adverse_iv=round(adv_curr_iv, 2),
                    adverse_iv_shift=adv_iv_shift,
                    target_option_type="PE",
                    target_opt_expansion_pts=round(tgt_expansion, 2),
                    target_retest_valid=tgt_retest_valid,
                    target_iv=round(tgt_curr_iv, 2),
                    target_iv_shift=tgt_iv_shift,
                    seller_high_iv_absorption=False,
                    iv_summary=iv_summary,
                    verdict="TRUE_BREAKOUT_IN_PROGRESS",
                    approved=False,
                    setup_type="BUY_PUT",
                    conviction="LOW",
                    confidence_score=0.20,
                    reason=f"Adverse CE broke out above {adv_prior_high:.2f} to {adv_curr_high:.2f} with zero rejection (Wick={adv_wick_ratio:.1%}). Resistance breached."
                )

            # Check for confirmed institutional absorption
            call_writers_dominant = (delta_ce_oi >= delta_pe_oi) or (current_snapshot.dominance_score <= ceiling_dom)
            confirmed_bearish = adv_tested_high and adv_rejected and call_writers_dominant and tgt_retest_valid

            if confirmed_bearish:
                conf = 0.88 if (delta_ce_oi > min_doi_diff and adv_wick_ratio >= 0.55) else 0.80
                if seller_high_iv_abs:
                    conf = min(0.95, conf + 0.05)
                return StrikeComparisonVerdict(
                    strike=strike,
                    timestamp=t_curr,
                    prior_timestamp=t_prior,
                    visit_count=current_snapshot.visit_index,
                    spot_price=current_snapshot.spot_price,
                    time_elapsed_sec=elapsed_sec,
                    delta_pe_oi=delta_pe_oi,
                    delta_ce_oi=delta_ce_oi,
                    marginal_doi_ratio=round(delta_ce_oi / max(delta_pe_oi, 1.0), 2),
                    adverse_option_type="CE",
                    adverse_tested_high=True,
                    adverse_wick_ratio=round(adv_wick_ratio, 3),
                    adverse_pullback_pts=round(adv_pullback, 2),
                    adverse_rejected=True,
                    adverse_iv=round(adv_curr_iv, 2),
                    adverse_iv_shift=adv_iv_shift,
                    target_option_type="PE",
                    target_opt_expansion_pts=round(tgt_expansion, 2),
                    target_retest_valid=True,
                    target_iv=round(tgt_curr_iv, 2),
                    target_iv_shift=tgt_iv_shift,
                    seller_high_iv_absorption=seller_high_iv_abs,
                    iv_summary=iv_summary,
                    microstructure_absorption_flag=current_snapshot.futures_absorption_flag,
                    dex_capital_shift_cr=round(current_snapshot.strike_net_dex_cr - prior_snapshot.strike_net_dex_cr, 2),
                    verdict="CONFIRMED_BEARISH_ABSORPTION",
                    approved=True,
                    setup_type="BUY_PUT",
                    conviction="HIGH_CONVICTION" if conf >= 0.85 else "NORMAL_CONVICTION",
                    confidence_score=conf,
                    reason=(
                        f"CONFIRMED BEARISH ABSORPTION at {int(strike)}: Adverse CE surged to {adv_curr_high:.2f} "
                        f"(tested {adv_prior_high:.2f}), rejected with {adv_wick_ratio:.1%} wick (-{adv_pullback:.2f} pts pullback). "
                        f"Call Writers dominant (D={current_snapshot.dominance_score:.2f}, ΔCE_OI={delta_ce_oi:+,.0f}). "
                        f"High-IV Absorption={'YES' if seller_high_iv_abs else 'NEUTRAL'}. Target PE at discount."
                    )
                )

        # Fallback / Contested / Absorption not yet complete
        return StrikeComparisonVerdict(
            strike=strike,
            timestamp=t_curr,
            prior_timestamp=t_prior,
            visit_count=current_snapshot.visit_index,
            spot_price=current_snapshot.spot_price,
            time_elapsed_sec=elapsed_sec,
            delta_pe_oi=delta_pe_oi,
            delta_ce_oi=delta_ce_oi,
            verdict="CONTESTED_NEUTRAL",
            approved=False,
            setup_type="NONE",
            conviction="LOW",
            confidence_score=0.40,
            reason=f"Strike {int(strike)} retest in progress: Rejection wick or marginal writer dominance not yet confirmed."
        )
