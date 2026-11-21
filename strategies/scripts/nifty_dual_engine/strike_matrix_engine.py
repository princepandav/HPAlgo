"""
================================================================================
HP ALGO: FORWARD-LOOKING PREDICTIVE OPTION CHAIN STRIKE MATRIX (MODULE 18)
Author & Lead Quant: Prince Pandav
Target Asset: NIFTY 50 Index (Continuous Options Chain & Round Strike Corridors)
================================================================================
Foundational Principle:
  1. Retail technical analysis relies on lagging past price candles, which are
     decimal-polluted and backward-looking.
  2. Institutions deploy capital in advance via Open Interest (OI) and real-time
     Change in OI (ΔOI) at ROUND STRIKE NUMBERS (multiples of 50.0 pts).
  3. Monthly Total OI establishes Macro Iron Support & Resistance boundaries.
  4. Real-time continuous ΔOI reveals intraday Bullish Defense Floors vs Resistance Ceilings.
  5. The market moves inside 50-point strike corridors (e.g. 25200 <-> 25250 <-> 25300 <-> 25350).
  6. Execution Trigger: Spot enters a Strike Zone (K ± buffer) and the adverse breakout
     option tests its historical high benchmark, prints a 1-minute rejection wick (>= 45%),
     and fails to hold, confirming institutional seller absorption.
================================================================================
"""

import math
import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple, Any

try:
    from strategies.scripts.nifty_dual_engine.config import EngineConfig
    from strategies.scripts.nifty_dual_engine.models import (
        StrikeProfile,
        StrikeMatrixSnapshot,
        OptionRejectionVerdict,
        OITimelineEvent,
    )
except ImportError:
    try:
        from .config import EngineConfig
        from .models import (
            StrikeProfile,
            StrikeMatrixSnapshot,
            OptionRejectionVerdict,
            OITimelineEvent,
        )
    except ImportError:
        from config import EngineConfig
        from models import (
            StrikeProfile,
            StrikeMatrixSnapshot,
            OptionRejectionVerdict,
            OITimelineEvent,
        )

logger = logging.getLogger("NiftyDualEngine.StrikeMatrix")


class StrikeMatrixEngine:
    """
    Module 18: Forward-Looking Predictive Option Chain Strike Matrix & Option Rejection Engine.
    Maps forward-looking institutional support/resistance corridors and verifies 1m option rejection wicks.
    """

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        # Session opening OI baselines: key = (strike, "PE"|"CE") -> opening_oi
        self.session_open_oi: Dict[Tuple[float, str], float] = {}
        # Session opening LTP: key = (strike, "PE"|"CE") -> opening_ltp
        self.strike_open_ltp: Dict[Tuple[float, str], float] = {}
        # Historical option price benchmarks per strike: key = strike -> {'pe_past_high': float, 'ce_past_high': float, 't': datetime}
        self.strike_benchmarks: Dict[float, Dict[str, Any]] = {}
        # Continuous Strike Matrix OI Flow Timeline Ledger
        self.oi_timeline: List[OITimelineEvent] = []
        # Cache for latest snapshot
        self.latest_snapshot: Optional[StrikeMatrixSnapshot] = None

    def reset_session(self):
        """Resets daily session tracking for a fresh trading day."""
        self.session_open_oi.clear()
        self.strike_open_ltp.clear()
        self.strike_benchmarks.clear()
        self.oi_timeline.clear()
        self.latest_snapshot = None
        logger.info("[*] StrikeMatrixEngine: Session reset complete. Cleared opening OI baselines, benchmarks, and OI timeline.")

    def record_option_benchmark(
        self,
        strike: float,
        option_type: str,
        high_price: float,
        timestamp: datetime
    ):
        """
        Records or updates historical peak option premium recorded when Spot was trading at this strike.
        """
        strike_key = float(round(strike / self.config.strike_step) * self.config.strike_step)
        if strike_key not in self.strike_benchmarks:
            self.strike_benchmarks[strike_key] = {
                "pe_past_high": 0.0,
                "ce_past_high": 0.0,
                "last_updated": timestamp
            }

        bm = self.strike_benchmarks[strike_key]
        opt_key = f"{option_type.lower()}_past_high"
        current_h = bm.get(opt_key, 0.0)
        if high_price > current_h:
            bm[opt_key] = round(high_price, 2)
            bm["last_updated"] = timestamp

    def get_option_benchmark(self, strike: float, option_type: str) -> float:
        """Retrieves historical peak option premium benchmark for a strike."""
        strike_key = float(round(strike / self.config.strike_step) * self.config.strike_step)
        bm = self.strike_benchmarks.get(strike_key, {})
        opt_key = f"{option_type.lower()}_past_high"
        return float(bm.get(opt_key, 0.0))

    def evaluate_chain(
        self,
        timestamp: datetime,
        spot_price: float,
        weekly_chain: List[Dict[str, Any]],
        monthly_chain: Optional[List[Dict[str, Any]]] = None,
        zone_buffer: float = 10.0
    ) -> StrikeMatrixSnapshot:
        """
        Evaluates the entire option chain across all 4 structural tiers:
          Layer 1: Macro Walls (Monthly and Weekly Max OI)
          Layer 2: Intraday ΔOI and Weighted Strike Dominance Score D(K)
          Layer 3: Dynamic Strike Corridor & Fairway Detection
          Layer 4: Historical Benchmark Integration
        """
        strike_step = self.config.strike_step
        atm_strike = round(spot_price / strike_step) * strike_step
        radius = getattr(self.config, "strike_matrix_radius", 15)

        # ----------------------------------------------------------------------
        # Layer 1: Macro Walls (Monthly Expiry Analysis)
        # ----------------------------------------------------------------------
        monthly_support = 0.0
        monthly_resistance = 0.0
        if monthly_chain:
            max_m_pe_oi = -1.0
            max_m_ce_oi = -1.0
            for item in monthly_chain:
                k = float(item.get("strike", 0.0))
                pe_oi = float(item.get("pe", {}).get("oi", 0.0))
                ce_oi = float(item.get("ce", {}).get("oi", 0.0))
                if pe_oi > max_m_pe_oi:
                    max_m_pe_oi = pe_oi
                    monthly_support = k
                if ce_oi > max_m_ce_oi:
                    max_m_ce_oi = ce_oi
                    monthly_resistance = k

        # ----------------------------------------------------------------------
        # Layer 2: Strike Dominance D(K) & Intraday ΔOI Tracking (Weekly Chain)
        # ----------------------------------------------------------------------
        strikes_profile: Dict[float, StrikeProfile] = {}
        weekly_support_candidates: List[Tuple[float, float]] = []  # (strike, pe_oi)
        weekly_resistance_candidates: List[Tuple[float, float]] = [] # (strike, ce_oi)
        timeline_events_batch: List[OITimelineEvent] = []

        min_strike = atm_strike - (radius * strike_step)
        max_strike = atm_strike + (radius * strike_step)

        min_ratio = getattr(self.config, "strike_dominance_min_ratio", 1.35)
        ceiling_ratio = 1.0 / min_ratio  # ~0.74

        for item in weekly_chain:
            k = float(item.get("strike", 0.0))
            if k < min_strike or k > max_strike:
                continue

            ce_sub = item.get("ce", {}) or {}
            pe_sub = item.get("pe", {}) or {}

            pe_oi = float(pe_sub.get("oi", 0.0))
            ce_oi = float(ce_sub.get("oi", 0.0))
            pe_ltp = float(pe_sub.get("ltp", 0.0))
            ce_ltp = float(ce_sub.get("ltp", 0.0))

            pe_key = (k, "PE")
            ce_key = (k, "CE")
            if pe_key not in self.session_open_oi and pe_oi > 0:
                self.session_open_oi[pe_key] = pe_oi
            if ce_key not in self.session_open_oi and ce_oi > 0:
                self.session_open_oi[ce_key] = ce_oi

            if pe_key not in self.strike_open_ltp and pe_ltp > 0:
                self.strike_open_ltp[pe_key] = pe_ltp
            if ce_key not in self.strike_open_ltp and ce_ltp > 0:
                self.strike_open_ltp[ce_key] = ce_ltp

            pe_open = self.session_open_oi.get(pe_key, pe_oi)
            ce_open = self.session_open_oi.get(ce_key, ce_oi)
            pe_open_ltp = self.strike_open_ltp.get(pe_key, pe_ltp)
            ce_open_ltp = self.strike_open_ltp.get(ce_key, ce_ltp)

            pe_doi = pe_oi - pe_open
            ce_doi = ce_oi - ce_open

            weekly_support_candidates.append((k, pe_oi))
            weekly_resistance_candidates.append((k, ce_oi))

            # ------------------------------------------------------------------
            # Continuous Strike Matrix OI Flow Timeline Ledger
            # ------------------------------------------------------------------
            if getattr(self.config, "enable_oi_timeline_ledger", True):
                classification = "NEUTRAL_CHOP"
                implication = f"Balanced activity at {k:.0f}"
                strength = 0.50

                if pe_doi >= 5000 and pe_ltp <= (pe_open_ltp + 2.0):
                    classification = "AGGRESSIVE_PUT_WRITING"
                    implication = f"Put writers heavily defending floor at {k:.0f} (+{pe_doi:,.0f} contracts)"
                    strength = min(1.0, 0.60 + (pe_doi / 50000.0))
                elif pe_doi <= -5000 and pe_ltp > pe_open_ltp:
                    classification = "PUT_UNWINDING_BREAKDOWN"
                    implication = f"Put writers capitulating/unwinding floor at {k:.0f} ({pe_doi:,.0f} contracts)"
                    strength = min(1.0, 0.60 + (abs(pe_doi) / 50000.0))
                elif ce_doi >= 5000 and ce_ltp <= (ce_open_ltp + 2.0):
                    classification = "AGGRESSIVE_CALL_WRITING"
                    implication = f"Call writers heavily capping ceiling at {k:.0f} (+{ce_doi:,.0f} contracts)"
                    strength = min(1.0, 0.60 + (ce_doi / 50000.0))
                elif ce_doi <= -5000 and ce_ltp > ce_open_ltp:
                    classification = "CALL_COVERING_BREAKOUT"
                    implication = f"Call writers trapped/covering shorts at {k:.0f} ({ce_doi:,.0f} contracts)"
                    strength = min(1.0, 0.60 + (abs(ce_doi) / 50000.0))
                elif pe_doi > 2500 and ce_doi > 2500:
                    classification = "STRADDLE_VOL_ACCUMULATION"
                    implication = f"Volatility compression / two-sided writing at {k:.0f}"
                    strength = 0.70

                if classification != "NEUTRAL_CHOP" or abs(k - atm_strike) <= strike_step:
                    ev = OITimelineEvent(
                        timestamp=timestamp,
                        strike=k,
                        spot_price=spot_price,
                        ce_oi=ce_oi,
                        pe_oi=pe_oi,
                        ce_delta_oi=ce_doi,
                        pe_delta_oi=pe_doi,
                        ce_ltp=ce_ltp,
                        pe_ltp=pe_ltp,
                        classification=classification,
                        market_implication=implication,
                        strength_score=round(strength, 2)
                    )
                    timeline_events_batch.append(ev)
                    self.oi_timeline.append(ev)

            # ------------------------------------------------------------------
            # Compute Strike Dominance Score D(K)
            # D(K) weights Total OI by the relative momentum of intraday ΔOI
            # ------------------------------------------------------------------
            pe_mult = 1.0 + (math.copysign(1.0, pe_doi) * (abs(pe_doi) / max(pe_oi, 1.0)))
            ce_mult = 1.0 + (math.copysign(1.0, ce_doi) * (abs(ce_doi) / max(ce_oi, 1.0)))
            pe_effective = max(1.0, pe_oi * max(0.2, pe_mult))
            ce_effective = max(1.0, ce_oi * max(0.2, ce_mult))

            dom_score = round(pe_effective / ce_effective, 3)
            strike_pcr = round(pe_oi / max(ce_oi, 1.0), 3)

            # Role classification
            if dom_score >= min_ratio and pe_doi >= 0:
                role = "BULLISH_DEFENSE_FLOOR"
            elif dom_score <= ceiling_ratio and ce_doi >= 0:
                role = "RESISTANCE_CEILING"
            elif strike_pcr >= 1.50:
                role = "BULLISH_DEFENSE_FLOOR"
            elif strike_pcr <= 0.65:
                role = "RESISTANCE_CEILING"
            else:
                role = "CONTESTED_NEUTRAL"

            # Historical option benchmark integration
            pe_bench = self.get_option_benchmark(k, "PE")
            ce_bench = self.get_option_benchmark(k, "CE")
            # If spot is currently at this strike, contemporaneously seed benchmarks
            if abs(spot_price - k) <= zone_buffer:
                raw_pe_h = float(pe_sub.get("high", pe_ltp))
                raw_ce_h = float(ce_sub.get("high", ce_ltp))
                if raw_pe_h > pe_bench:
                    self.record_option_benchmark(k, "PE", raw_pe_h, timestamp)
                    pe_bench = raw_pe_h
                if raw_ce_h > ce_bench:
                    self.record_option_benchmark(k, "CE", raw_ce_h, timestamp)
                    ce_bench = raw_ce_h

            strikes_profile[k] = StrikeProfile(
                strike=k,
                pe_oi=pe_oi,
                ce_oi=ce_oi,
                pe_change_oi=pe_doi,
                ce_change_oi=ce_doi,
                strike_pcr=strike_pcr,
                dominance_score=dom_score,
                role=role,
                pe_ltp=pe_ltp,
                ce_ltp=ce_ltp,
                pe_past_high=pe_bench,
                ce_past_high=ce_bench,
                last_updated=timestamp
            )

        # ----------------------------------------------------------------------
        # Layer 3: Dynamic Strike Hierarchy & Corridors
        # ----------------------------------------------------------------------
        # Weekly Fortress Walls (Max OI in weekly universe)
        fortress_supp = max(weekly_support_candidates, key=lambda x: x[1])[0] if weekly_support_candidates else atm_strike - 100.0
        fortress_res = max(weekly_resistance_candidates, key=lambda x: x[1])[0] if weekly_resistance_candidates else atm_strike + 100.0

        if monthly_support <= 0.0:
            monthly_support = fortress_supp
        if monthly_resistance <= 0.0:
            monthly_resistance = fortress_res

        # Identify Tactical S1, S2 (below Spot)
        below_strikes = [k for k in sorted(strikes_profile.keys()) if k < (spot_price - zone_buffer)]
        s1 = 0.0
        s2 = 0.0
        # Priority 1: Nearest strike below spot with BULLISH_DEFENSE_FLOOR
        defense_strikes_below = [k for k in below_strikes if strikes_profile[k].role == "BULLISH_DEFENSE_FLOOR"]
        if defense_strikes_below:
            s1 = defense_strikes_below[-1]
            if len(defense_strikes_below) >= 2:
                s2 = defense_strikes_below[-2]
            else:
                s2 = s1 - strike_step
        elif below_strikes:
            s1 = below_strikes[-1]
            s2 = s1 - strike_step
        else:
            s1 = atm_strike - strike_step
            s2 = s1 - strike_step

        # Identify Tactical R1, R2 (above Spot)
        above_strikes = [k for k in sorted(strikes_profile.keys()) if k > (spot_price + zone_buffer)]
        r1 = 0.0
        r2 = 0.0
        ceiling_strikes_above = [k for k in above_strikes if strikes_profile[k].role == "RESISTANCE_CEILING"]
        if ceiling_strikes_above:
            r1 = ceiling_strikes_above[0]
            if len(ceiling_strikes_above) >= 2:
                r2 = ceiling_strikes_above[1]
            else:
                r2 = r1 + strike_step
        elif above_strikes:
            r1 = above_strikes[0]
            r2 = r1 + strike_step
        else:
            r1 = atm_strike + strike_step
            r2 = r1 + strike_step

        # State relative to round strikes (Fairway vs Strike Zone)
        dist_to_atm = spot_price - atm_strike
        is_in_strike_zone = abs(dist_to_atm) <= zone_buffer
        active_corridor = f"{int(s1)} <-> {int(r1)}"

        # Overall market posture from ATM cluster dominance and strike zone proximity
        atm_prof = strikes_profile.get(atm_strike)
        atm_role = atm_prof.role if atm_prof else "CONTESTED_NEUTRAL"
        if not is_in_strike_zone:
            posture = "FAIRWAY_RANGE"
        else:
            if atm_role == "BULLISH_DEFENSE_FLOOR":
                posture = "STRIKE_ZONE_SUPPORT"
            elif atm_role == "RESISTANCE_CEILING":
                posture = "STRIKE_ZONE_RESISTANCE"
            else:
                posture = "STRIKE_ZONE_CONTESTED"

        # Prune timeline ledger to configured capacity
        max_events = getattr(self.config, "oi_timeline_max_events", 500)
        if len(self.oi_timeline) > max_events:
            self.oi_timeline = self.oi_timeline[-max_events:]

        snapshot = StrikeMatrixSnapshot(
            timestamp=timestamp,
            spot_price=spot_price,
            monthly_support_strike=monthly_support,
            monthly_resistance_strike=monthly_resistance,
            weekly_support_strike=fortress_supp,
            weekly_resistance_strike=fortress_res,
            tactical_support_s1=s1,
            tactical_support_s2=s2,
            fortress_support=fortress_supp,
            tactical_resistance_r1=r1,
            tactical_resistance_r2=r2,
            fortress_resistance=fortress_res,
            nearest_strike=atm_strike,
            nearest_strike_role=atm_role,
            spot_distance_to_nearest=dist_to_atm,
            is_in_strike_zone=is_in_strike_zone,
            active_corridor=active_corridor,
            market_posture=posture,
            strikes=strikes_profile,
            timeline_events=timeline_events_batch
        )

        self.latest_snapshot = snapshot
        return snapshot

    def get_strike_oi_intent(self, strike: float) -> Dict[str, Any]:
        """
        Retrieves latest institutional OI flow intent and recent events for a given strike.
        Provides situational awareness on whether writers are actively building floor/ceiling or capitulating.
        """
        strike_k = float(round(strike / self.config.strike_step) * self.config.strike_step)
        recent = [ev for ev in reversed(self.oi_timeline) if ev.strike == strike_k]
        if recent:
            latest = recent[0]
            return {
                "strike": strike_k,
                "classification": latest.classification,
                "market_implication": latest.market_implication,
                "pe_delta_oi": latest.pe_delta_oi,
                "ce_delta_oi": latest.ce_delta_oi,
                "strength_score": latest.strength_score,
                "timestamp": latest.timestamp
            }
        # Fallback to strike profile if available
        if self.latest_snapshot and strike_k in self.latest_snapshot.strikes:
            prof = self.latest_snapshot.strikes[strike_k]
            cls_name = "AGGRESSIVE_PUT_WRITING" if prof.role == "BULLISH_DEFENSE_FLOOR" else ("AGGRESSIVE_CALL_WRITING" if prof.role == "RESISTANCE_CEILING" else "NEUTRAL_CHOP")
            return {
                "strike": strike_k,
                "classification": cls_name,
                "market_implication": f"Static role={prof.role}",
                "pe_delta_oi": prof.pe_change_oi,
                "ce_delta_oi": prof.ce_change_oi,
                "strength_score": 0.60,
                "timestamp": prof.last_updated or datetime.now()
            }
        return {
            "strike": strike_k,
            "classification": "NEUTRAL_CHOP",
            "market_implication": "No timeline data",
            "pe_delta_oi": 0.0,
            "ce_delta_oi": 0.0,
            "strength_score": 0.50,
            "timestamp": datetime.now()
        }

    def verify_1m_option_high_rejection(
        self,
        strike: float,
        zone_type: str,
        opt_1m_bar: Dict[str, Any],
        past_high_benchmark: float,
        option_symbol: str = ""
    ) -> OptionRejectionVerdict:
        """
        Layer 4: 1-Minute Option High Rejection & Institutional Absorption Verification.
        Foundational Rule:
          At Support Strike (zone_type == "SUPPORT"):
            - Adverse breakout option is PE.
            - PE tests or slightly spikes above past high benchmark (High >= PastHigh - tolerance).
            - PE fails to hold high, prints upper rejection wick (>= 45%), and pulls back (>= 2.0 pts).
            -> Proves Put buyers were absorbed by institutional Put writers! Trigger BUY_CALL.
          At Resistance Strike (zone_type == "RESISTANCE"):
            - Adverse breakout option is CE.
            - CE tests or slightly spikes above past high benchmark (High >= PastHigh - tolerance).
            - CE fails to hold high, prints upper rejection wick (>= 45%), and pulls back (>= 2.0 pts).
            -> Proves Call buyers were absorbed by institutional Call writers! Trigger BUY_PUT.
        """
        opt_type = "PE" if zone_type == "SUPPORT" else "CE"
        setup_type = "BUY_CALL" if zone_type == "SUPPORT" else "BUY_PUT"

        c_open = float(opt_1m_bar.get("open", 0.0))
        c_high = float(opt_1m_bar.get("high", 0.0))
        c_low = float(opt_1m_bar.get("low", 0.0))
        c_close = float(opt_1m_bar.get("close", 0.0))

        if c_high <= 0.0 or c_close <= 0.0 or (c_high - c_low) < 0.25:
            return OptionRejectionVerdict(
                verified=False,
                setup_type=setup_type,
                strike=strike,
                option_type=opt_type,
                option_symbol=option_symbol,
                verdict="NO_DATA",
                reason="Invalid 1m bar data or flat tick for adverse option."
            )

        pullback_pts = c_high - c_close

        # Detect if bar data is from Day OHLC quote (range > 30 pts or explicitly flagged)
        is_day_quote = opt_1m_bar.get("is_day_quote", False) or (c_high - c_low) > 30.0

        if is_day_quote:
            # When evaluating from day quote, range must NOT be day_high - day_low (which can be 100+ pts!).
            # Evaluate against local swing range around the high test and pullback.
            local_range = max(pullback_pts * 1.25, 3.0)
            wick_ratio = pullback_pts / local_range
        else:
            bar_range = max(0.5, c_high - c_low)
            # Rejection from high: distance sellers pushed price down from candle high (covers both shooting star wicks & red bars)
            rejection_drop = c_high - c_close
            wick_ratio = rejection_drop / bar_range

        test_tol = getattr(self.config, "option_high_test_tolerance_pts", 1.5)
        min_wick_ratio = getattr(self.config, "option_rejection_min_wick_ratio", 0.35)
        min_pullback = getattr(self.config, "option_rejection_min_pullback_pts", 2.0)

        # Condition 1: Did the option reach/test its historical high benchmark?
        # If no past benchmark exists, fallback to verifying if candle made a new high and was rejected
        tested_high = (c_high >= (past_high_benchmark - test_tol)) if past_high_benchmark > 0.0 else True

        if not tested_high:
            return OptionRejectionVerdict(
                verified=False,
                setup_type=setup_type,
                strike=strike,
                option_type=opt_type,
                option_symbol=option_symbol,
                rejection_wick_ratio=round(wick_ratio, 3),
                pullback_pts=round(pullback_pts, 2),
                past_high=past_high_benchmark,
                candle_high=c_high,
                candle_close=c_close,
                verdict="HIGH_NOT_TESTED",
                reason=f"{opt_type} high ({c_high:.2f}) has not yet reached past swing benchmark ({past_high_benchmark:.2f}). Waiting for option to trade at benchmark price."
            )

        # Condition 2: Is there a true breakout without rejection? (Strong close near high)
        if c_close >= (c_high - 0.75) and wick_ratio < 0.20:
            return OptionRejectionVerdict(
                verified=False,
                setup_type=setup_type,
                strike=strike,
                option_type=opt_type,
                option_symbol=option_symbol,
                rejection_wick_ratio=round(wick_ratio, 3),
                pullback_pts=round(pullback_pts, 2),
                past_high=past_high_benchmark,
                candle_high=c_high,
                candle_close=c_close,
                verdict="TRUE_BREAKOUT_IN_PROGRESS",
                reason=f"{opt_type} is holding strong above past high without rejection (Wick={wick_ratio:.1%}, Close={c_close:.2f})."
            )

        # Condition 3: Confirmed Rejection Wick & Seller Absorption
        is_rejected = (wick_ratio >= min_wick_ratio) and (pullback_pts >= min_pullback)
        if past_high_benchmark > 0.0:
            # Must close back below or within 1 pt of past high
            is_rejected = is_rejected and (c_close <= past_high_benchmark + 1.0)

        if is_rejected:
            reason_str = (
                f"CONFIRMED ABSORPTION: {opt_type} surged to {c_high:.2f} (PastHigh={past_high_benchmark:.2f}), "
                f"faced aggressive seller rejection (Wick={wick_ratio:.1%}, Pullback={pullback_pts:.2f} pts), "
                f"and collapsed to {c_close:.2f} within 1m candle."
            )
            return OptionRejectionVerdict(
                verified=True,
                setup_type=setup_type,
                strike=strike,
                option_type=opt_type,
                option_symbol=option_symbol,
                rejection_wick_ratio=round(wick_ratio, 3),
                pullback_pts=round(pullback_pts, 2),
                past_high=past_high_benchmark,
                candle_high=c_high,
                candle_close=c_close,
                verdict="CONFIRMED_ABSORPTION_REVERSAL",
                reason=reason_str
            )
        else:
            return OptionRejectionVerdict(
                verified=False,
                setup_type=setup_type,
                strike=strike,
                option_type=opt_type,
                option_symbol=option_symbol,
                rejection_wick_ratio=round(wick_ratio, 3),
                pullback_pts=round(pullback_pts, 2),
                past_high=past_high_benchmark,
                candle_high=c_high,
                candle_close=c_close,
                verdict="NO_REJECTION",
                reason=f"Insufficient rejection: Wick={wick_ratio:.1%} (min {min_wick_ratio:.1%}), Pullback={pullback_pts:.2f} pts."
            )
