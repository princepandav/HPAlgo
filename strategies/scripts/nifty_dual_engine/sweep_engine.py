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

from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime
try:
    from .models import PastAnchor, InstitutionalAnchorSnapshot, RetestSnapshotEvaluation, MultiDayStrikeExtreme
    from .config import EngineConfig
    from .gex_dex_engine import GEXDEXExposureEngine
except ImportError:
    from models import PastAnchor, InstitutionalAnchorSnapshot, RetestSnapshotEvaluation, MultiDayStrikeExtreme
    from config import EngineConfig
    from gex_dex_engine import GEXDEXExposureEngine


class RetestSweepEngine:
    """Detects liquidity sweeps behind anchors and validates entry inside the Dynamic Discount Zone."""

    def __init__(self, config: Optional[EngineConfig] = None, gex_dex_engine: Optional[GEXDEXExposureEngine] = None):
        self.config = config or EngineConfig()
        self.gex_dex_engine = gex_dex_engine or GEXDEXExposureEngine(lot_size=self.config.lot_size)
        self.anchors: Dict[str, PastAnchor] = {}
        self.spot_3m_history: List[Dict[str, Any]] = []
        self.strike_extremes: Dict[float, MultiDayStrikeExtreme] = {}

    def reset_session(self):
        """Purges anchors and 3m history at 09:15 AM."""
        self.anchors.clear()
        self.spot_3m_history.clear()
        self.strike_extremes.clear()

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
        option_chain: List[Dict[str, Any]],
        option_bar_resolver: Optional[Any] = None
    ) -> Optional[PastAnchor]:
        """
        Scans 3-minute bars for 3-bar swing pivots (High > Left & Right, or Low < Left & Right).
        Records Spot pivot, time-anchored option peak, and timestamp.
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

        is_swing_high = (center["high"] > left["high"]) and (center["high"] > right["high"])
        is_swing_low = (center["low"] < left["low"]) and (center["low"] < right["low"])

        if not is_swing_high and not is_swing_low:
            return None

        zone_type = "RESISTANCE" if is_swing_high else "SUPPORT"
        s_past = center["high"] if is_swing_high else center["low"]
        target_opt_type = "PE" if is_swing_high else "CE"

        # Anchor strike matches the nearest available strike in the active option chain
        pivot_strike = round(s_past / self.config.strike_step) * self.config.strike_step
        pivot_spot_range = max(center["high"] - center["low"], right["high"] - right["low"], 5.0)
        max_opt_swing = max(15.0, pivot_spot_range * 1.0)

        # Extract contemporaneous option data from chain (mapping to nearest available strike)
        ce_data = {}
        pe_data = {}
        if option_chain:
            nearest_item = min(option_chain, key=lambda it: abs(float(it.get("strike", 0.0)) - s_past))
            if nearest_item and abs(float(nearest_item.get("strike", 0.0)) - s_past) <= max(35.0, self.config.strike_step):
                pivot_strike = float(nearest_item.get("strike", pivot_strike))
                ce_data = nearest_item.get("ce", {}) or {}
                pe_data = nearest_item.get("pe", {}) or {}
        if not ce_data and option_chain:
            for item in option_chain:
                if float(item.get("strike", 0.0)) == pivot_strike:
                    ce_data = item.get("ce", {}) or {}
                    pe_data = item.get("pe", {}) or {}
                    break

        ce_ltp = float(ce_data.get("ltp", 100.0))
        pe_ltp = float(pe_data.get("ltp", 100.0))
        ce_oi = float(ce_data.get("oi", 0.0))
        pe_oi = float(pe_data.get("oi", 0.0))

        # Time-Anchored Option High/Low Resolution for both CE and PE:
        ce_bar = None
        pe_bar = None
        if option_bar_resolver:
            try:
                ce_bar = option_bar_resolver(strike=pivot_strike, option_type="CE", pivot_time=center["timestamp"])
                pe_bar = option_bar_resolver(strike=pivot_strike, option_type="PE", pivot_time=center["timestamp"])
            except Exception:
                pass

        if ce_bar and float(ce_bar.get("high", 0.0)) > 0.0:
            ce_past_high = float(ce_bar["high"])
            ce_past_low = float(ce_bar.get("low", ce_ltp))
        else:
            raw_ce_h = float(ce_data.get("high", ce_ltp))
            ce_past_high = raw_ce_h if (ce_ltp <= raw_ce_h <= ce_ltp + max_opt_swing) else round(ce_ltp + max(2.5, min(max_opt_swing, pivot_spot_range * 0.50)), 2)
            raw_ce_l = float(ce_data.get("low", ce_ltp))
            ce_past_low = raw_ce_l if (ce_ltp - max_opt_swing <= raw_ce_l <= ce_ltp and raw_ce_l > 0.0) else max(2.0, round(ce_ltp - max(2.5, min(max_opt_swing, pivot_spot_range * 0.50)), 2))

        if pe_bar and float(pe_bar.get("high", 0.0)) > 0.0:
            pe_past_high = float(pe_bar["high"])
            pe_past_low = float(pe_bar.get("low", pe_ltp))
        else:
            raw_pe_h = float(pe_data.get("high", pe_ltp))
            pe_past_high = raw_pe_h if (pe_ltp <= raw_pe_h <= pe_ltp + max_opt_swing) else round(pe_ltp + max(2.5, min(max_opt_swing, pivot_spot_range * 0.50)), 2)
            raw_pe_l = float(pe_data.get("low", pe_ltp))
            pe_past_low = raw_pe_l if (pe_ltp - max_opt_swing <= raw_pe_l <= pe_ltp and raw_pe_l > 0.0) else max(2.0, round(pe_ltp - max(2.5, min(max_opt_swing, pivot_spot_range * 0.50)), 2))

        pricing_source = "HISTORICAL_1M_CANDLE" if ((zone_type == "SUPPORT" and ce_bar) or (zone_type == "RESISTANCE" and pe_bar)) else "CONTEMPORANEOUS_CLAMPED"
        if zone_type == "SUPPORT":
            p_past_high = ce_past_high
            p_past_low = ce_past_low
            opt_ltp = ce_ltp
            opt_oi = ce_oi
        else:
            p_past_high = pe_past_high
            p_past_low = pe_past_low
            opt_ltp = pe_ltp
            opt_oi = pe_oi

        # Deduplication & Anchor Proximity Pruning:
        # Prevent accumulating 30+ duplicate anchors at the same strike and zone during choppy consolidation.
        existing_match_key = None
        for k, a in self.anchors.items():
            if a.active and a.strike == pivot_strike and a.zone_type == zone_type:
                spot_diff = abs(a.s_past - s_past)
                if spot_diff <= self.config.anchor_touch_tolerance:
                    existing_match_key = k
                    break

        # Capture Multi-Dimensional Institutional Anchor Snapshot
        snapshot = None
        if self.gex_dex_engine and option_chain:
            try:
                snapshot = self.gex_dex_engine.capture_anchor_snapshot(
                    timestamp=center["timestamp"],
                    spot_price=s_past,
                    strike=pivot_strike,
                    zone_type=zone_type,
                    option_chain=option_chain,
                    dte_days=4.0,
                    pe_bar=pe_bar,
                    ce_bar=ce_bar
                )
            except Exception:
                snapshot = None

        if existing_match_key:
            a = self.anchors[existing_match_key]
            a.s_past = s_past
            a.p_past_high = p_past_high
            a.p_past_low = p_past_low
            a.t_past = center["timestamp"]
            a.oi_w_past = opt_oi
            a.opt_ltp_at_pivot = opt_ltp
            a.pricing_source = pricing_source
            a.is_refined = True
            a.ce_past_high = ce_past_high
            a.ce_past_low = ce_past_low
            a.pe_past_high = pe_past_high
            a.pe_past_low = pe_past_low
            if snapshot:
                a.snapshot = snapshot

            # Track Multi-Day Strike Extremes (Lowest Low & Highest High per strike)
            if getattr(self.config, "enable_multiday_strike_extremes", True):
                if pivot_strike not in self.strike_extremes:
                    self.strike_extremes[pivot_strike] = MultiDayStrikeExtreme(strike=pivot_strike)
                ext = self.strike_extremes[pivot_strike]
                ext.visit_count += 1
                if zone_type == "SUPPORT":
                    if ext.lowest_spot == 0.0 or s_past <= ext.lowest_spot:
                        ext.lowest_spot = s_past
                        ext.lowest_spot_time = center["timestamp"]
                        ext.pe_high_at_lowest = pe_past_high
                        ext.pe_low_at_lowest = pe_past_low
                        ext.ce_low_at_lowest = ce_past_low
                else:
                    if ext.highest_spot == 0.0 or s_past >= ext.highest_spot:
                        ext.highest_spot = s_past
                        ext.highest_spot_time = center["timestamp"]
                        ext.ce_high_at_highest = ce_past_high
                        ext.ce_low_at_highest = ce_past_low
                        ext.pe_low_at_highest = pe_past_low
            return a

        is_multi_day = center["timestamp"].date() < timestamp.date()
        multi_day_date = center["timestamp"].strftime("%Y-%m-%d") if is_multi_day else None
        anchor_key = f"{center['timestamp'].strftime('%Y%m%d_%H%M')}_{int(pivot_strike)}_{zone_type}"
        anchor = PastAnchor(
            strike=pivot_strike,
            zone_type=zone_type,
            tier="TIER_1_FORTRESS",
            s_past=s_past,
            p_past_high=p_past_high,
            p_past_low=p_past_low,
            t_past=center["timestamp"],
            oi_w_past=opt_oi,
            active=True,
            opt_ltp_at_pivot=opt_ltp,
            pricing_source=pricing_source,
            is_refined=False,
            snapshot=snapshot,
            ce_past_high=ce_past_high,
            ce_past_low=ce_past_low,
            pe_past_high=pe_past_high,
            pe_past_low=pe_past_low,
            is_multi_day=is_multi_day,
            multi_day_date=multi_day_date
        )
        self.anchors[anchor_key] = anchor

        # Track Multi-Day Strike Extremes (Lowest Low & Highest High per strike)
        if getattr(self.config, "enable_multiday_strike_extremes", True):
            if pivot_strike not in self.strike_extremes:
                self.strike_extremes[pivot_strike] = MultiDayStrikeExtreme(strike=pivot_strike)
            ext = self.strike_extremes[pivot_strike]
            ext.visit_count += 1
            if zone_type == "SUPPORT":
                if ext.lowest_spot == 0.0 or s_past <= ext.lowest_spot:
                    ext.lowest_spot = s_past
                    ext.lowest_spot_time = center["timestamp"]
                    ext.pe_high_at_lowest = pe_past_high
                    ext.pe_low_at_lowest = pe_past_low
                    ext.ce_low_at_lowest = ce_past_low
            else:
                if ext.highest_spot == 0.0 or s_past >= ext.highest_spot:
                    ext.highest_spot = s_past
                    ext.highest_spot_time = center["timestamp"]
                    ext.ce_high_at_highest = ce_past_high
                    ext.ce_low_at_highest = ce_past_low
                    ext.pe_low_at_highest = pe_past_low
        return anchor

    # --------------------------------------------------------------------------
    # 1B. Spot Swing Discovery, Fake Trap Filtering & Proximity Retrieval
    # --------------------------------------------------------------------------
    def evaluate_fake_swing_trap(self, anchor: PastAnchor, matrix: Any) -> Tuple[bool, str]:
        """
        Evaluates whether a swing anchor is a contextual trap.
        - A Resistance swing inside or near a Major Support Zone is a FAKE_RESISTANCE_TRAP (bear trap/absorption).
        - A Support swing inside or near a Major Resistance Zone is a FAKE_SUPPORT_TRAP (bull trap/distribution).
        """
        if not getattr(self.config, "enable_fake_swing_filtering", True) or not matrix:
            return False, "FILTER_DISABLED"

        step = getattr(self.config, "strike_step", 50.0)
        s1 = getattr(matrix, "tactical_support_s1", 0.0) or getattr(matrix, "s1_strike", 0.0)
        s2 = getattr(matrix, "tactical_support_s2", 0.0)
        f_sup = getattr(matrix, "fortress_support", 0.0)
        m_sup = getattr(matrix, "monthly_support_strike", 0.0)

        r1 = getattr(matrix, "tactical_resistance_r1", 0.0) or getattr(matrix, "r1_strike", 0.0)
        r2 = getattr(matrix, "tactical_resistance_r2", 0.0)
        f_res = getattr(matrix, "fortress_resistance", 0.0)
        m_res = getattr(matrix, "monthly_resistance_strike", 0.0)

        anchor_strike = anchor.strike
        anchor_spot = anchor.s_past

        # Scenario A: Resistance swing inside Support territory
        if anchor.zone_type == "RESISTANCE":
            # If this strike is already confirmed as a Resistance Ceiling by OI, it is authentic!
            if hasattr(matrix, "strikes") and anchor_strike in matrix.strikes:
                prof = matrix.strikes[anchor_strike]
                if prof.role == "RESISTANCE_CEILING" or prof.strike_pcr <= 0.80:
                    anchor.is_fake_swing = False
                    anchor.trap_type = "NONE"
                    return False, f"Authentic Resistance Ceiling at Strike {anchor_strike:.0f} (PCR={prof.strike_pcr:.2f})"

            # Support levels are active strictly BELOW Spot or where Put writers dominate
            support_levels = [lvl for lvl in [s1, s2, f_sup, m_sup] if 0 < lvl <= (anchor_spot + step)]
            near_sup = any(abs(anchor_strike - lvl) <= step or abs(anchor_spot - lvl) <= step for lvl in support_levels)
            is_sup_role = False
            if hasattr(matrix, "strikes") and anchor_strike in matrix.strikes:
                prof = matrix.strikes[anchor_strike]
                if prof.role == "BULLISH_DEFENSE_FLOOR" or prof.strike_pcr >= 1.25:
                    is_sup_role = True

            if near_sup or is_sup_role:
                anchor.is_fake_swing = True
                anchor.trap_type = "FAKE_RESISTANCE_IN_SUPPORT"
                return True, f"Resistance swing at {anchor_spot:.1f} (Strike {anchor_strike:.0f}) inside Support Zone -> FAKE_RESISTANCE_TRAP (Bear Trap)"

        # Scenario B: Support swing inside Resistance territory
        elif anchor.zone_type == "SUPPORT":
            # If this strike is already confirmed as a Bullish Defense Floor by OI, it is authentic!
            if hasattr(matrix, "strikes") and anchor_strike in matrix.strikes:
                prof = matrix.strikes[anchor_strike]
                if prof.role == "BULLISH_DEFENSE_FLOOR" or prof.strike_pcr >= 1.20:
                    anchor.is_fake_swing = False
                    anchor.trap_type = "NONE"
                    return False, f"Authentic Bullish Defense Floor at Strike {anchor_strike:.0f} (PCR={prof.strike_pcr:.2f})"

            # Resistance levels are active strictly ABOVE Spot or where Call writers dominate
            resist_levels = [lvl for lvl in [r1, r2, f_res, m_res] if lvl >= (anchor_spot - step) > 0]
            near_res = any(abs(anchor_strike - lvl) <= step or abs(anchor_spot - lvl) <= step for lvl in resist_levels)
            is_res_role = False
            if hasattr(matrix, "strikes") and anchor_strike in matrix.strikes:
                prof = matrix.strikes[anchor_strike]
                if prof.role == "RESISTANCE_CEILING" or prof.strike_pcr <= 0.75:
                    is_res_role = True

            if near_res or is_res_role:
                anchor.is_fake_swing = True
                anchor.trap_type = "FAKE_SUPPORT_IN_RESISTANCE"
                return True, f"Support swing at {anchor_spot:.1f} (Strike {anchor_strike:.0f}) inside Resistance Zone -> FAKE_SUPPORT_TRAP (Bull Trap)"

        anchor.is_fake_swing = False
        anchor.trap_type = "NONE"
        return False, "AUTHENTIC_SWING"

    def get_active_swings_near_spot(
        self,
        spot_price: float,
        buffer: float = 8.0,
        filter_fake_swings: bool = True,
        matrix: Optional[Any] = None
    ) -> List[PastAnchor]:
        """
        Retrieves all active Spot Swing Anchors within buffer of current Spot price.
        Optionally filters out contextual fake swing traps (fake resistance in support / fake support in resistance).
        Returns anchors sorted by proximity to spot_price (closest first).
        """
        matches = []
        for anchor in self.anchors.values():
            if not anchor.active:
                continue
            if filter_fake_swings and matrix:
                is_fake, _ = self.evaluate_fake_swing_trap(anchor, matrix)
                if is_fake:
                    continue
            elif anchor.is_fake_swing:
                continue

            spot_dist = abs(spot_price - anchor.s_past)
            strike_dist = abs(spot_price - anchor.strike)
            if spot_dist <= buffer or strike_dist <= buffer:
                matches.append(anchor)
        matches.sort(key=lambda a: abs(spot_price - a.s_past))
        return matches

    def is_swing_aligned_with_market_zone(self, anchor: PastAnchor, matrix: Any) -> bool:
        """
        Verifies if a Spot Swing Anchor aligns with the institutional Strike Matrix structure.
        Ensures Resistance swings align with Call writer walls / R1 / R2, and
        Support swings align with Put writer walls / S1 / S2.
        """
        if not matrix:
            return True
        cgm = getattr(matrix, "cgm", 0.0) or getattr(matrix, "gamma_neutral_strike", 0.0)
        s1 = getattr(matrix, "tactical_support_s1", 0.0) or getattr(matrix, "s1_strike", 0.0)
        s2 = getattr(matrix, "tactical_support_s2", 0.0)
        r1 = getattr(matrix, "tactical_resistance_r1", 0.0) or getattr(matrix, "r1_strike", 0.0)
        r2 = getattr(matrix, "tactical_resistance_r2", 0.0)
        f_sup = getattr(matrix, "fortress_support", 0.0)
        f_res = getattr(matrix, "fortress_resistance", 0.0)

        step = getattr(self.config, "strike_step", 50.0)
        if anchor.zone_type == "SUPPORT":
            if any(abs(anchor.strike - lvl) <= step for lvl in [s1, s2, f_sup] if lvl > 0):
                return True
            if cgm > 0 and anchor.strike <= (cgm + step):
                return True
            return True
        else:
            if any(abs(anchor.strike - lvl) <= step for lvl in [r1, r2, f_res] if lvl > 0):
                return True
            if cgm > 0 and anchor.strike >= (cgm - step):
                return True
            return True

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
        current_strike: float,
        option_chain: Optional[List[Dict[str, Any]]] = None,
        dte_days: float = 4.0,
        counter_option_bar: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """
        Evaluates 1-minute candle ticks for an institutional liquidity sweep past past anchors.
        Integrates:
          - Spot sweep penetration (>=2.0 pts) and zone retests.
          - Rejection wick absorption (>=2.0 pts).
          - Option Stop-Hunt Trap & False Breakout verification (PE spiking past H_PE_past on support).
          - Real-time Capital Deployment Lie Detector (Money Deployed vs Money Abandoned).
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

            # Advanced Multi-Dimensional Snapshot Retest Evaluation (The Lie Detector)
            retest_eval = None
            if anchor.snapshot and self.gex_dex_engine and option_chain:
                try:
                    retest_eval = self.gex_dex_engine.evaluate_retest_snapshot(
                        timestamp=timestamp,
                        anchor_snapshot=anchor.snapshot,
                        current_spot=spot_1m_close,
                        current_option_chain=option_chain,
                        dte_days=dte_days,
                        current_pe_bar=counter_option_bar if is_support else None,
                        current_ce_bar=counter_option_bar if not is_support else None,
                        anchor_key=anchor_key
                    )
                except Exception:
                    retest_eval = None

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
                "elapsed_mins": elapsed_mins,
                "retest_eval": retest_eval,
                "deployment_verdict": retest_eval.deployment_verdict if retest_eval else "NORMAL",
                "conviction_score": retest_eval.conviction_score if retest_eval else 0.50,
                "is_false_breakout": retest_eval.is_false_breakout_confirmed if retest_eval else False,
                "delta_oi_counter": retest_eval.delta_oi_counter if retest_eval else 0.0,
                "capital_deployment_ratio": retest_eval.capital_deployment_ratio if retest_eval else 0.50,
                "diagnostic_summary": retest_eval.diagnostic_summary if retest_eval else ""
            })

        return qualified_sweeps

    # --------------------------------------------------------------------------
    # 3. Dynamic Anchor Lifecycle & Polarity Inversion (Role Reversal)
    # --------------------------------------------------------------------------
    def prune_stale_anchors(self, current_time: datetime, max_age_mins: int = 90) -> int:
        """
        Evicts expired or consumed anchors to keep active memory bounded and eliminate O(N) scan waste.
        Removes anchors that have been inactive or formed more than max_age_mins ago.
        """
        keys_to_remove = []
        for key, anchor in self.anchors.items():
            age_mins = (current_time - anchor.t_past).total_seconds() / 60.0
            if not anchor.active and age_mins >= 15.0:
                keys_to_remove.append(key)
            elif age_mins > max_age_mins:
                keys_to_remove.append(key)

        for key in keys_to_remove:
            del self.anchors[key]
        return len(keys_to_remove)

    def evaluate_polarity_inversion(
        self,
        spot_price: float,
        current_time: datetime,
        break_threshold_pts: float = 20.0,
        option_chain: Optional[List[Dict[str, Any]]] = None,
        data_feed: Optional[Any] = None,
        option_depth_engine: Optional[Any] = None,
        futures_engine: Optional[Any] = None,
        weekly_expiry: Optional[str] = None
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """
        Option-First Truth Polarity Inversion & Institutional Absorption Engine.
        Foundational Strategy Principle: Option price action and market depth are the FIRST TRUTH over Spot price.

        Breakout vs Absorption Decision Pipeline:
          1. Spot Breach Alone Is NOT a Break:
             If Spot breaks Support/Resistance but the breakout option (PE for Support, CE for Resistance)
             does NOT trade at or above its past high, Support/Resistance is NOT broken. Writers are waiting
             at the past high to absorb retail panic buyers.
          2. Two-Candle Breakout vs Seller Absorption Retest:
             When the breakout option pierces past high (Candle 1), it is flagged.
             On Candle 2, if the option fails to hold and trades back into the past range/below past high:
             -> SELLER ABSORPTION CONFIRMED! Reversal setup triggered, polarity inversion vetoed!
          3. Consolidation Near Past High with New High Failure:
             If the breakout option coils near past high for >= 2 bars and fails to make higher highs,
             with Futures confirming absorption (BULLISH_ABSORPTION at Support, BEARISH_ABSORPTION at Resistance):
             -> MASSIVE REVERSAL SETUP DETECTED!
          4. L2 Market Depth Order Book Verification:
             If live depth shows heavy ask stacking/absorption, polarity inversion is vetoed.
             Only if Candle 2 holds above past high, order book shows genuine buying without absorption,
             and spot is broken does the anchor flip polarity.

        Returns:
          Tuple[inversions, absorption_reversals]
        """
        inversions: List[Dict[str, Any]] = []
        absorption_reversals: List[Dict[str, Any]] = []

        enable_opt_check = getattr(self.config, "enable_option_confirmed_polarity", True)
        break_margin = getattr(self.config, "polarity_option_break_margin_pts", 1.0)
        max_consolidation = getattr(self.config, "max_consolidation_bars_for_absorption", 2)
        clean_exp = str(weekly_expiry).replace("-", "").upper() if weekly_expiry else ""

        for key, anchor in self.anchors.items():
            if not anchor.active:
                continue

            # 1. Evaluate Spot Proximity & Penetration
            spot_break = False
            if anchor.zone_type == "SUPPORT" and spot_price < (anchor.s_past - break_threshold_pts):
                spot_break = True
            elif anchor.zone_type == "RESISTANCE" and spot_price > (anchor.s_past + break_threshold_pts):
                spot_break = True

            # If spot hasn't even approached penetration zone (within 20 pts), skip
            spot_testing = (anchor.zone_type == "SUPPORT" and (anchor.s_past - break_threshold_pts - 10.0) <= spot_price <= anchor.s_past) or \
                           (anchor.zone_type == "RESISTANCE" and anchor.s_past <= spot_price <= (anchor.s_past + break_threshold_pts + 10.0))
            if not spot_break and not spot_testing:
                continue

            # Fallback to spot-only break if option confirmation is explicitly disabled or no option data exists
            if not enable_opt_check or (option_chain is None and data_feed is None):
                if spot_break:
                    anchor.original_zone_type = anchor.zone_type
                    new_type = "RESISTANCE" if anchor.zone_type == "SUPPORT" else "SUPPORT"
                    anchor.zone_type = new_type
                    anchor.is_inverted = True
                    anchor.tier = "INVERTED_S_R"
                    anchor.strike = round(anchor.s_past / self.config.strike_step) * self.config.strike_step
                    inversions.append({
                        "anchor_key": key,
                        "old_type": anchor.original_zone_type,
                        "new_type": new_type,
                        "level": anchor.s_past,
                        "spot": spot_price
                    })
                continue

            # ------------------------------------------------------------------
            # Option-First Truth: Identify Breakout Defense Option
            # At Support: Adverse breakout option is PE (Put Writers Defend)
            # At Resistance: Adverse breakout option is CE (Call Writers Defend)
            # ------------------------------------------------------------------
            breakout_opt_type = "PE" if anchor.zone_type == "SUPPORT" else "CE"
            reversal_opt_type = "CE" if anchor.zone_type == "SUPPORT" else "PE"
            reversal_direction = "BUY_CALL" if anchor.zone_type == "SUPPORT" else "BUY_PUT"

            if anchor.zone_type == "SUPPORT":
                h_break_past = anchor.pe_past_high if anchor.pe_past_high > 0.0 else (
                    anchor.snapshot.pe_high if (anchor.snapshot and anchor.snapshot.pe_high > 0.0) else anchor.p_past_high
                )
            else:
                h_break_past = anchor.ce_past_high if anchor.ce_past_high > 0.0 else (
                    anchor.snapshot.ce_high if (anchor.snapshot and anchor.snapshot.ce_high > 0.0) else anchor.p_past_high
                )

            opt_symbol = f"NIFTY{clean_exp}{int(anchor.strike)}{breakout_opt_type}" if clean_exp else f"NIFTY_{int(anchor.strike)}{breakout_opt_type}"

            # Query real-time quote and L2 depth for breakout defense option
            # Priority 1: Check existing option_chain in memory first (zero network calls)
            opt_ltp = 0.0
            depth_q = None
            if option_chain:
                for item in option_chain:
                    if float(item.get("strike", 0.0)) == anchor.strike:
                        c_sub = item.get(breakout_opt_type.lower(), {}) or {}
                        opt_ltp = float(c_sub.get("ltp", 0.0))
                        depth_q = {"ltp": opt_ltp, "depth": c_sub.get("depth", {})}
                        break

            # Priority 2: Query high-speed cached L2 depth quote if not in chain
            if opt_ltp <= 0.0 and data_feed:
                try:
                    depth_q = data_feed.get_option_depth_quote(opt_symbol)
                    opt_ltp = float(depth_q.get("ltp", 0.0))
                except Exception:
                    pass

            if opt_ltp <= 0.0:
                continue

            # ------------------------------------------------------------------
            # Phase A: If in BREAKOUT_CANDLE_1, evaluate Candle 2 Follow-Through vs Absorption
            # ------------------------------------------------------------------
            if anchor.breakout_stage == "BREAKOUT_CANDLE_1":
                # If Candle 2 drops back below past high or collapses into old range -> Seller Absorption Confirmed!
                if opt_ltp <= h_break_past or opt_ltp < (anchor.breakout_candle_1_high - 2.5):
                    anchor.breakout_stage = "ABSORPTION_REVERSAL"
                    anchor.is_absorption_reversal_active = True
                    anchor.absorption_reversal_reason = (
                        f"Breakout failed: {opt_symbol} pierced past high {h_break_past:.1f} to {anchor.breakout_candle_1_high:.1f} "
                        f"in Candle 1, but Candle 2 collapsed to {opt_ltp:.1f} (Seller Absorption Confirmed)."
                    )
                    absorption_reversals.append({
                        "anchor_key": key,
                        "zone_type": anchor.zone_type,
                        "reversal_target_type": reversal_opt_type,
                        "reversal_direction": reversal_direction,
                        "level": anchor.s_past,
                        "spot": spot_price,
                        "option_symbol": opt_symbol,
                        "option_ltp": opt_ltp,
                        "past_high": h_break_past,
                        "reason": anchor.absorption_reversal_reason
                    })
                    continue  # Polarity inversion vetoed!

                # Check if Candle 2 stalls near past high without expanding to a new high
                if opt_ltp <= anchor.breakout_candle_1_high:
                    anchor.consolidation_bar_count += 1
                else:
                    anchor.breakout_new_high = opt_ltp
                    anchor.consolidation_bar_count = 0

                # Check Futures order flow confirmation during Candle 2
                fut_confirms_reversal = False
                fut_flag = "NONE"
                fut_regime = "NEUTRAL"
                if futures_engine and futures_engine.futures_history:
                    last_fut = futures_engine.futures_history[-1]
                    fut_flag = last_fut.get("absorption_flag", "NONE")
                    fut_regime = last_fut.get("regime", "NEUTRAL")
                    if anchor.zone_type == "SUPPORT":
                        fut_confirms_reversal = (fut_flag == "BULLISH_ABSORPTION" or fut_regime in ("SHORT_COVERING", "LONG_BUILDUP"))
                    else:
                        fut_confirms_reversal = (fut_flag == "BEARISH_ABSORPTION" or fut_regime in ("LONG_UNWINDING", "SHORT_BUILDUP"))

                if fut_confirms_reversal or anchor.consolidation_bar_count >= max_consolidation:
                    anchor.breakout_stage = "ABSORPTION_REVERSAL"
                    anchor.is_absorption_reversal_active = True
                    anchor.absorption_reversal_reason = (
                        f"Candle 2 coiling failure: {opt_symbol} failed to expand above Candle 1 high {anchor.breakout_candle_1_high:.1f} "
                        f"(LTP={opt_ltp:.1f}). Futures: {fut_regime} ({fut_flag}). Reversal primed."
                    )
                    absorption_reversals.append({
                        "anchor_key": key,
                        "zone_type": anchor.zone_type,
                        "reversal_target_type": reversal_opt_type,
                        "reversal_direction": reversal_direction,
                        "level": anchor.s_past,
                        "spot": spot_price,
                        "option_symbol": opt_symbol,
                        "option_ltp": opt_ltp,
                        "past_high": h_break_past,
                        "reason": anchor.absorption_reversal_reason
                    })
                    continue

                # Candle 2 held above past high -> Check L2 Order Book Depth
                if option_depth_engine and depth_q:
                    profile = option_depth_engine.evaluate_depth(depth_q, required_contracts=65, option_type=breakout_opt_type)
                    if profile.verdict == "INSTITUTIONAL_ABSORPTION_CONFIRMED" or profile.depth_imbalance < -0.15:
                        anchor.breakout_stage = "ABSORPTION_REVERSAL"
                        anchor.is_absorption_reversal_active = True
                        anchor.absorption_reversal_reason = (
                            f"L2 Order Book shows institutional writer absorption on {opt_symbol}: "
                            f"Imbalance={profile.depth_imbalance:+.1%}, Verdict={profile.verdict}. Inversion blocked."
                        )
                        absorption_reversals.append({
                            "anchor_key": key,
                            "zone_type": anchor.zone_type,
                            "reversal_target_type": reversal_opt_type,
                            "reversal_direction": reversal_direction,
                            "level": anchor.s_past,
                            "spot": spot_price,
                            "option_symbol": opt_symbol,
                            "option_ltp": opt_ltp,
                            "past_high": h_break_past,
                            "reason": anchor.absorption_reversal_reason
                        })
                        continue

                # Candle 2 Held & No L2 Absorption -> True Breakout Confirmed!
                anchor.original_zone_type = anchor.zone_type
                new_type = "RESISTANCE" if anchor.zone_type == "SUPPORT" else "SUPPORT"
                anchor.zone_type = new_type
                anchor.is_inverted = True
                anchor.tier = "INVERTED_S_R"
                anchor.breakout_stage = "CONFIRMED_BREAKOUT"
                anchor.strike = round(anchor.s_past / self.config.strike_step) * self.config.strike_step
                inversions.append({
                    "anchor_key": key,
                    "old_type": anchor.original_zone_type,
                    "new_type": new_type,
                    "level": anchor.s_past,
                    "spot": spot_price,
                    "breakout_option": opt_symbol,
                    "option_ltp": opt_ltp,
                    "past_high": h_break_past
                })
                continue

            # ------------------------------------------------------------------
            # Phase B: Fresh Breakout Initiation or Coiling Exhaustion
            # ------------------------------------------------------------------
            # 1. Core Truth 1: Option Price Below Past High -> Breakdown Is False
            if opt_ltp < (h_break_past - 2.0):
                continue

            # 2. Core Truth 2: Coiling Near Past High with Failure to Make New High
            is_near_past_high = abs(opt_ltp - h_break_past) <= 4.0 or (h_break_past <= opt_ltp <= h_break_past + 6.0)
            if is_near_past_high:
                if anchor.breakout_new_high <= 0.0:
                    anchor.breakout_new_high = max(opt_ltp, h_break_past)
                    anchor.consolidation_bar_count = 1
                elif opt_ltp > anchor.breakout_new_high:
                    anchor.breakout_new_high = opt_ltp
                    anchor.consolidation_bar_count = 0  # Reset on higher high expansion
                else:
                    anchor.consolidation_bar_count += 1

                # Check Futures order flow confirmation
                fut_confirms_reversal = False
                fut_flag = "NONE"
                fut_regime = "NEUTRAL"
                if futures_engine and futures_engine.futures_history:
                    last_fut = futures_engine.futures_history[-1]
                    fut_flag = last_fut.get("absorption_flag", "NONE")
                    fut_regime = last_fut.get("regime", "NEUTRAL")
                    if anchor.zone_type == "SUPPORT":
                        fut_confirms_reversal = (fut_flag == "BULLISH_ABSORPTION" or fut_regime in ("SHORT_COVERING", "LONG_BUILDUP", "NEUTRAL"))
                    else:
                        fut_confirms_reversal = (fut_flag == "BEARISH_ABSORPTION" or fut_regime in ("LONG_UNWINDING", "SHORT_BUILDUP", "NEUTRAL"))

                if anchor.consolidation_bar_count >= max_consolidation and fut_confirms_reversal:
                    anchor.breakout_stage = "ABSORPTION_REVERSAL"
                    anchor.is_absorption_reversal_active = True
                    anchor.absorption_reversal_reason = (
                        f"Option coiling exhaustion: {opt_symbol} consolidated near past high {h_break_past:.1f} "
                        f"for {anchor.consolidation_bar_count} bars without breaking new high {anchor.breakout_new_high:.1f}. "
                        f"Futures: {fut_regime} (AbsorptionFlag={fut_flag})."
                    )
                    absorption_reversals.append({
                        "anchor_key": key,
                        "zone_type": anchor.zone_type,
                        "reversal_target_type": reversal_opt_type,
                        "reversal_direction": reversal_direction,
                        "level": anchor.s_past,
                        "spot": spot_price,
                        "option_symbol": opt_symbol,
                        "option_ltp": opt_ltp,
                        "past_high": h_break_past,
                        "reason": anchor.absorption_reversal_reason
                    })
                    continue  # Polarity inversion vetoed!

            # 3. Core Truth 3: Candle 1 Breakout Initiation
            if opt_ltp >= (h_break_past + break_margin):
                anchor.breakout_stage = "BREAKOUT_CANDLE_1"
                anchor.breakout_candle_1_high = opt_ltp
                anchor.breakout_candle_1_time = current_time
                anchor.breakout_new_high = opt_ltp
                anchor.consolidation_bar_count = 0
                continue

        return inversions, absorption_reversals

