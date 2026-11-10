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
    from .models import PastAnchor, InstitutionalAnchorSnapshot, RetestSnapshotEvaluation
    from .config import EngineConfig
    from .gex_dex_engine import GEXDEXExposureEngine
except ImportError:
    from models import PastAnchor, InstitutionalAnchorSnapshot, RetestSnapshotEvaluation
    from config import EngineConfig
    from gex_dex_engine import GEXDEXExposureEngine


class RetestSweepEngine:
    """Detects liquidity sweeps behind anchors and validates entry inside the Dynamic Discount Zone."""

    def __init__(self, config: Optional[EngineConfig] = None, gex_dex_engine: Optional[GEXDEXExposureEngine] = None):
        self.config = config or EngineConfig()
        self.gex_dex_engine = gex_dex_engine or GEXDEXExposureEngine(lot_size=self.config.lot_size)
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

        # Anchor strike precisely matches the pivot extreme price level
        pivot_strike = round(s_past / self.config.strike_step) * self.config.strike_step
        pivot_spot_range = max(center["high"] - center["low"], right["high"] - right["low"], 5.0)
        max_opt_swing = max(8.0, pivot_spot_range * 0.65)

        # Extract contemporaneous option data for pivot_strike from chain
        target_opt_data = {}
        for item in option_chain:
            if float(item.get("strike", 0.0)) == pivot_strike:
                target_opt_data = item.get(target_opt_type.lower(), {}) or {}
                break

        opt_ltp = float(target_opt_data.get("ltp", 100.0))
        raw_high = float(target_opt_data.get("high", opt_ltp))
        raw_low = float(target_opt_data.get("low", opt_ltp))
        opt_oi = float(target_opt_data.get("oi", 0.0))

        # Time-Anchored Option High/Low Resolution:
        # Step A: Attempt exact historical candle resolution for center["timestamp"]
        resolved_bar = None
        if option_bar_resolver:
            try:
                resolved_bar = option_bar_resolver(
                    strike=pivot_strike,
                    option_type=target_opt_type,
                    pivot_time=center["timestamp"]
                )
            except Exception:
                resolved_bar = None

        pricing_source = "CONTEMPORANEOUS_CLAMPED"
        if resolved_bar and float(resolved_bar.get("high", 0.0)) > 0.0:
            p_past_high = float(resolved_bar["high"])
            p_past_low = float(resolved_bar.get("low", opt_ltp))
            pricing_source = "HISTORICAL_1M_CANDLE"
        else:
            # Step B: Contemporaneous Pricing & Delta Estimation Fallback
            # Prevent broker cumulative day-high (e.g. 337.80) from corrupting the anchor!
            if raw_high <= (opt_ltp + max_opt_swing) and raw_high >= opt_ltp:
                p_past_high = raw_high
            else:
                # raw_high is the broker cumulative day-high from morning.
                # Anchor to the option's contemporaneous value during the 3m pivot window.
                p_past_high = round(opt_ltp + max(2.5, min(max_opt_swing, pivot_spot_range * 0.50)), 2)

            if raw_low >= (opt_ltp - max_opt_swing) and raw_low <= opt_ltp and raw_low > 0.0:
                p_past_low = raw_low
            else:
                p_past_low = max(2.0, round(opt_ltp - max(2.5, min(max_opt_swing, pivot_spot_range * 0.50)), 2))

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
                pe_bar = option_bar_resolver(strike=pivot_strike, option_type="PE", pivot_time=center["timestamp"]) if option_bar_resolver else None
                ce_bar = option_bar_resolver(strike=pivot_strike, option_type="CE", pivot_time=center["timestamp"]) if option_bar_resolver else None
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
            if snapshot:
                a.snapshot = snapshot
            return a

        anchor_key = f"{center['timestamp'].strftime('%H:%M')}_{pivot_strike}"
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
            snapshot=snapshot
        )
        self.anchors[anchor_key] = anchor
        return anchor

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
        break_threshold_pts: float = 20.0
    ) -> List[Dict[str, Any]]:
        """
        Detects Role Reversal (Polarity Inversion):
          - Support broken downwards by >= 20 pts flips into Inverted Resistance.
          - Resistance broken upwards by >= 20 pts flips into Inverted Support.
        Returns list of inverted anchor events.
        """
        inversions = []
        for key, anchor in self.anchors.items():
            if not anchor.active:
                continue

            # Support broken decisively to the downside -> Inverted Resistance (Sell zone)
            if anchor.zone_type == "SUPPORT" and spot_price < (anchor.s_past - break_threshold_pts):
                anchor.original_zone_type = "SUPPORT"
                anchor.zone_type = "RESISTANCE"
                anchor.is_inverted = True
                anchor.tier = "INVERTED_S_R"
                anchor.strike = round(anchor.s_past / self.config.strike_step) * self.config.strike_step
                inversions.append({
                    "anchor_key": key,
                    "old_type": "SUPPORT",
                    "new_type": "RESISTANCE",
                    "level": anchor.s_past,
                    "spot": spot_price
                })

            # Resistance broken decisively to the upside -> Inverted Support (Buy zone)
            elif anchor.zone_type == "RESISTANCE" and spot_price > (anchor.s_past + break_threshold_pts):
                anchor.original_zone_type = "RESISTANCE"
                anchor.zone_type = "SUPPORT"
                anchor.is_inverted = True
                anchor.tier = "INVERTED_S_R"
                anchor.strike = round(anchor.s_past / self.config.strike_step) * self.config.strike_step
                inversions.append({
                    "anchor_key": key,
                    "old_type": "RESISTANCE",
                    "new_type": "SUPPORT",
                    "level": anchor.s_past,
                    "spot": spot_price
                })

        return inversions

