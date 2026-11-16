# -*- coding: utf-8 -*-
"""
HP Algo - Component: Macro 3-Minute DEX Capital Deployment & Absorption Engine
Author & Lead Quant: Prince Pandav
Document Reference: Macro Greeks Structural Architecture & Institutional Capital Flow

Governs the 3-minute Macro Capital Deployment Map:
  - Pillar 1: Strike-level Call DEX, Put DEX, and Net DEX (₹ Crores capital committed).
  - Pillar 2: Active vs. Passive Delta Decomposition (Real capital flow vs. price-induced gamma drift).
  - Pillar 3: Absorption Elasticity Coefficient (E_Abs) and Institutional Absorption vs. Trap Regimes.
  - Pillar 4: Macro Consensus Compass (Welford Z-Score, Fortress Floors/Ceilings, Directional Bias).
"""

import math
from typing import Dict, Any, List, Tuple, Optional
from datetime import datetime
from dataclasses import dataclass, field
import pandas as pd


def norm_cdf(x: float) -> float:
    """High-precision standard normal cumulative distribution function."""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def norm_pdf(x: float) -> float:
    """Standard normal probability density function (Gaussian)."""
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


@dataclass
class StrikeMacroDEX:
    """
    Per-strike quantitative DEX metrics and active delta injection.
    Units: DEX in ₹ Crores (₹ 10,000,000 INR).
    """
    strike: float
    ce_oi: float
    pe_oi: float
    ce_ltp: float
    pe_ltp: float
    ce_delta: float
    pe_delta: float
    gamma: float
    iv: float
    # Pillar 1: Absolute Capital Deployed (₹ Crores)
    call_dex_cr: float          # CE_OI * CE_Delta * Spot * LotSize / 1e7
    put_dex_cr: float           # PE_OI * |PE_Delta| * Spot * LotSize / 1e7
    net_writer_dex_cr: float    # Put_DEX - Call_DEX (Positive = Bullish Put Writing)
    strike_capital_ratio: float # Put_DEX / max(Call_DEX, 0.01)
    # Pillar 2: Active vs. Passive Delta Changes (from previous snapshot)
    d_ce_oi: float = 0.0        # CE OI change
    d_pe_oi: float = 0.0        # PE OI change
    active_ce_dex_cr: float = 0.0   # d_CE_OI * CE_Delta * Spot * LotSize / 1e7 (Bearish capital injection)
    active_pe_dex_cr: float = 0.0   # d_PE_OI * |PE_Delta| * Spot * LotSize / 1e7 (Bullish capital injection)
    net_active_dex_cr: float = 0.0  # active_pe_dex_cr - active_ce_dex_cr
    passive_gamma_drift_cr: float = 0.0 # Delta change caused solely by Spot price shift dS


@dataclass
class MacroDEXSnapshot:
    """
    Complete 3-Minute Macro Capital Deployment & Absorption Snapshot.
    Decoupled from micro-execution and aligned with the institutional OI cadence.
    """
    timestamp: datetime
    spot_price: float
    delta_spot: float           # Spot price change over the 3m bar (pts)
    elapsed_seconds: float = 180.0

    # --------------------------------------------------------------------------
    # Pillar 1: Capital Deployment Map
    # --------------------------------------------------------------------------
    total_call_dex_cr: float = 0.0        # Gross Call writer capital deployed (₹ Cr)
    total_put_dex_cr: float = 0.0         # Gross Put writer capital deployed (₹ Cr)
    net_writer_dex_cr: float = 0.0        # Put DEX - Call DEX (₹ Cr)
    fortress_support_strike: float = 0.0  # Strike <= Spot with highest Put DEX
    fortress_support_dex_cr: float = 0.0  # Capital backing the Fortress Support
    fortress_resistance_strike: float = 0.0 # Strike >= Spot with highest Call DEX
    fortress_resistance_dex_cr: float = 0.0 # Capital backing the Fortress Resistance
    writer_capital_ratio: float = 1.0     # Total Put DEX / Total Call DEX

    # --------------------------------------------------------------------------
    # Pillar 2: Active vs. Passive Delta Decomposition
    # --------------------------------------------------------------------------
    delta_total_dex_cr: float = 0.0       # Total change in Net Writer DEX
    active_delta_injection_cr: float = 0.0 # Net Active Capital Injection (dOI * Delta)
    active_call_dex_injection_cr: float = 0.0 # Active Call Writing (+) / Covering (-)
    active_put_dex_injection_cr: float = 0.0  # Active Put Writing (+) / Covering (-)
    passive_gamma_drift_cr: float = 0.0   # Price-induced Delta drift (OI * Gamma * dS)
    active_flow_percentage: float = 0.0   # Active flow / (Total change + eps)

    # --------------------------------------------------------------------------
    # Pillar 3: Absorption Elasticity Coefficient & Regime
    # --------------------------------------------------------------------------
    absorption_elasticity: float = 0.0    # E_Abs = Active_DEX_Injection / dS
    absorption_regime: str = "INITIAL_BASELINE" # "BULLISH_ABSORPTION", "BEARISH_ABSORPTION", "TRUE_BULLISH_EXPANSION", "TRUE_BEARISH_EXPANSION", "BALANCED_CHOP"
    absorption_confidence: float = 0.50   # [0.0, 1.0] confidence score in the regime

    # --------------------------------------------------------------------------
    # Pillar 4: Statistical Normalization & Directional Bias
    # --------------------------------------------------------------------------
    dex_zscore: float = 0.0               # Welford rolling Z-Score of Net Writer DEX
    active_dex_zscore: float = 0.0        # Welford rolling Z-Score of Active Injection
    macro_directional_bias: str = "NEUTRAL" # "BULLISH", "BEARISH", "NEUTRAL"
    telemetry_summary: str = ""

    strikes: Dict[float, StrikeMacroDEX] = field(default_factory=dict)


class WelfordOnlineStats:
    """Computes online rolling mean and standard deviation in O(1) time and space."""
    def __init__(self):
        self.count = 0
        self.mean = 0.0
        self.M2 = 0.0

    def update(self, x: float):
        self.count += 1
        delta = x - self.mean
        self.mean += delta / self.count
        delta2 = x - self.mean
        self.M2 += delta * delta2

    def variance(self) -> float:
        return self.M2 / (self.count - 1) if self.count > 1 else 0.0

    def std_dev(self) -> float:
        return math.sqrt(self.variance())

    def z_score(self, x: float) -> float:
        if self.count < 3:
            return 0.0
        s = self.std_dev()
        return (x - self.mean) / s if s > 1e-4 else 0.0

    def reset(self):
        self.count = 0
        self.mean = 0.0
        self.M2 = 0.0


class MacroDEXEngine:
    """
    3-Minute Macro Capital Deployment & Absorption Engine.
    Quantifies where institutional capital is committed, who is pushing,
    and who is absorbing the market via Delta Exposure dynamics.
    """

    def __init__(
        self,
        config: Optional[Any] = None,
        lot_size: int = 65,
        r: float = 0.07,
        active_window_strikes: int = 10
    ):
        self.config = config
        self.lot_size = getattr(config, "lot_size", lot_size)
        self.strike_step = getattr(config, "strike_step", 50.0)
        self.r = r
        self.active_window_strikes = getattr(config, "active_window_strikes", active_window_strikes)

        # Configurable thresholds
        self.active_injection_threshold_cr = getattr(config, "macro_dex_active_injection_threshold_cr", 300.0)
        self.absorption_spot_threshold_pts = getattr(config, "macro_dex_absorption_spot_threshold_pts", 2.0)
        self.zscore_extreme = getattr(config, "macro_dex_zscore_extreme", 1.50)

        # Strike universe anchoring (prevents basket reconstitution noise)
        self.session_anchor_strike: Optional[float] = None

        # Historical timeseries snapshots
        self.history: List[MacroDEXSnapshot] = []
        self.prev_snapshot: Optional[MacroDEXSnapshot] = None

        # Welford Online Statistical Monitors
        self.net_dex_stats = WelfordOnlineStats()
        self.active_dex_stats = WelfordOnlineStats()

    def reset_session(self):
        """Resets all intraday tracking buffers at 09:15 session open."""
        self.history.clear()
        self.prev_snapshot = None
        self.session_anchor_strike = None
        self.net_dex_stats.reset()
        self.active_dex_stats.reset()

    def normalize_oi_shares(self, oi_val: float) -> float:
        """
        Normalizes Open Interest to absolute underlying shares.
        If OI is already in underlying shares (e.g. Dhan/NSE live feeds where OI is 10k - 10M), keeps it as is.
        If OI is in contracts/lots (e.g. < 20,000 contracts), multiplies by lot_size.
        """
        if oi_val <= 0:
            return 0.0
        if oi_val >= 20000.0:
            return oi_val
        return oi_val * self.lot_size

    # --------------------------------------------------------------------------
    # Analytical Black-76 / Black-Scholes Greeks Engine
    # --------------------------------------------------------------------------
    def calculate_greeks(
        self,
        spot: float,
        strike: float,
        iv: float,
        dte_days: float
    ) -> Tuple[float, float, float, float]:
        """
        Calculates analytical Call Delta, Put Delta, Gamma, and hourly Theta.
        Returns: (ce_delta, pe_delta, gamma, theta_hourly)
        """
        T = max(dte_days / 365.0, 0.0001)
        sigma = max(iv / 100.0, 0.01)
        denom = sigma * math.sqrt(T)

        d1 = (math.log(spot / strike) + (self.r + 0.5 * sigma ** 2) * T) / denom
        d2 = d1 - denom

        df = math.exp(-self.r * T)
        ce_delta = df * norm_cdf(d1)
        pe_delta = ce_delta - df  # Put-Call parity relationship: PE_Delta = CE_Delta - e^(-rT)
        gamma = (df * norm_pdf(d1)) / (spot * denom)

        # Hourly theta estimation
        daily_theta_base = (spot * norm_pdf(d1) * sigma) / (2.0 * math.sqrt(T))
        theta_hourly = max(1.0, round((daily_theta_base / 365.0) / 6.25, 2))

        return ce_delta, pe_delta, gamma, theta_hourly

    # --------------------------------------------------------------------------
    # 3-Minute Strategic Macro Update
    # --------------------------------------------------------------------------
    def update_3m_snapshot(
        self,
        timestamp: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        dte_days: float = 4.0
    ) -> MacroDEXSnapshot:
        """
        Executes the 3-minute macro capital deployment and absorption assessment.
        Decomposes Active Capital Flow from Passive Gamma Drift and computes
        Absorption Elasticity across all active strikes.
        """
        if not option_chain or spot_price <= 0:
            return self._build_empty_snapshot(timestamp, spot_price)

        # Determine spot displacement from previous snapshot
        delta_spot = (spot_price - self.prev_snapshot.spot_price) if self.prev_snapshot else 0.0
        elapsed_sec = (timestamp - self.prev_snapshot.timestamp).total_seconds() if self.prev_snapshot else 180.0
        elapsed_sec = max(10.0, elapsed_sec)

        # Focus strikes within active window around ATM (anchored to opening session ATM to eliminate churn)
        atm_strike = round(spot_price / self.strike_step) * self.strike_step
        if self.session_anchor_strike is None:
            self.session_anchor_strike = atm_strike
        elif abs(spot_price - self.session_anchor_strike) > (self.active_window_strikes * self.strike_step * 0.70):
            # Dynamic re-anchor if spot drifts far outside the corridor
            self.session_anchor_strike = atm_strike

        min_k = self.session_anchor_strike - (self.active_window_strikes * self.strike_step)
        max_k = self.session_anchor_strike + (self.active_window_strikes * self.strike_step)

        sorted_chain = sorted(
            [x for x in option_chain if min_k <= float(x.get("strike", 0.0)) <= max_k],
            key=lambda x: float(x.get("strike", 0.0))
        )

        prev_strikes = self.prev_snapshot.strikes if self.prev_snapshot else {}

        strike_metrics: Dict[float, StrikeMacroDEX] = {}
        total_call_dex = 0.0
        total_put_dex = 0.0
        total_active_ce_dex = 0.0
        total_active_pe_dex = 0.0
        total_passive_drift = 0.0

        for item in sorted_chain:
            k = float(item.get("strike", 0.0))
            if k <= 0:
                continue

            ce = item.get("ce", {}) or {}
            pe = item.get("pe", {}) or {}

            ce_oi_raw = float(ce.get("oi", 0.0))
            pe_oi_raw = float(pe.get("oi", 0.0))
            ce_shares = self.normalize_oi_shares(ce_oi_raw)
            pe_shares = self.normalize_oi_shares(pe_oi_raw)
            ce_ltp = float(ce.get("ltp", 0.0))
            pe_ltp = float(pe.get("ltp", 0.0))
            iv = float(ce.get("iv", 0.0) or pe.get("iv", 0.0) or 14.0)

            ce_delta, pe_delta, gamma, _ = self.calculate_greeks(spot_price, k, iv, dte_days)

            # Pillar 1: Absolute Capital Deployed (₹ Crores)
            # Call DEX = CE_Shares * CE_Delta * Spot / 1e7
            # Put DEX = PE_Shares * |PE_Delta| * Spot / 1e7
            call_dex = (ce_shares * ce_delta * spot_price) / 1e7
            put_dex = (pe_shares * abs(pe_delta) * spot_price) / 1e7
            net_writer_dex = put_dex - call_dex
            cap_ratio = (put_dex / call_dex) if call_dex > 0.1 else (put_dex / 0.1)

            # Pillar 2: Active vs. Passive Delta Changes
            prev_m = prev_strikes.get(k)
            if prev_m:
                d_ce_shares = ce_shares - prev_m.ce_oi  # prev_m.ce_oi stores normalized shares
                d_pe_shares = pe_shares - prev_m.pe_oi

                # Midpoint Delta for numerical stability
                mid_ce_delta = (ce_delta + prev_m.ce_delta) / 2.0
                mid_pe_delta = (abs(pe_delta) + abs(prev_m.pe_delta)) / 2.0
                mid_spot = (spot_price + self.prev_snapshot.spot_price) / 2.0

                # Active Injection: Capital flow driven strictly by new contracts opened/closed
                active_ce_dex = (d_ce_shares * mid_ce_delta * mid_spot) / 1e7
                active_pe_dex = (d_pe_shares * mid_pe_delta * mid_spot) / 1e7
                net_active_dex = active_pe_dex - active_ce_dex

                # Passive Gamma Drift: Delta change driven strictly by Spot move dS (without new contracts)
                mid_gamma = (gamma + prev_m.gamma) / 2.0
                passive_drift = (
                    (prev_m.pe_oi * mid_gamma - prev_m.ce_oi * mid_gamma)
                    * delta_spot * mid_spot / 1e7
                )
            else:
                d_ce_shares = 0.0
                d_pe_shares = 0.0
                active_ce_dex = 0.0
                active_pe_dex = 0.0
                net_active_dex = 0.0
                passive_drift = 0.0

            s_metric = StrikeMacroDEX(
                strike=k,
                ce_oi=ce_shares,
                pe_oi=pe_shares,
                ce_ltp=ce_ltp,
                pe_ltp=pe_ltp,
                ce_delta=round(ce_delta, 4),
                pe_delta=round(pe_delta, 4),
                gamma=round(gamma, 6),
                iv=round(iv, 2),
                call_dex_cr=round(call_dex, 2),
                put_dex_cr=round(put_dex, 2),
                net_writer_dex_cr=round(net_writer_dex, 2),
                strike_capital_ratio=round(cap_ratio, 2),
                d_ce_oi=round(d_ce_shares, 0),
                d_pe_oi=round(d_pe_shares, 0),
                active_ce_dex_cr=round(active_ce_dex, 2),
                active_pe_dex_cr=round(active_pe_dex, 2),
                net_active_dex_cr=round(net_active_dex, 2),
                passive_gamma_drift_cr=round(passive_drift, 2)
            )

            strike_metrics[k] = s_metric
            total_call_dex += call_dex
            total_put_dex += put_dex
            total_active_ce_dex += active_ce_dex
            total_active_pe_dex += active_pe_dex
            total_passive_drift += passive_drift

        net_writer_dex_cr = total_put_dex - total_call_dex
        net_active_injection_cr = total_active_pe_dex - total_active_ce_dex

        # Total delta change from previous snapshot
        delta_total_dex = (net_writer_dex_cr - self.prev_snapshot.net_writer_dex_cr) if self.prev_snapshot else 0.0

        # Pillar 1 Fortresses: Max Put OI below Spot & Max Call OI above Spot (Defensive Perimeters)
        puts_below = {k: m.pe_oi for k, m in strike_metrics.items() if k <= spot_price + 10.0}
        fortress_supp_k = max(puts_below.items(), key=lambda x: x[1])[0] if puts_below else (atm_strike - 100)
        fortress_supp_dex = strike_metrics[fortress_supp_k].put_dex_cr if fortress_supp_k in strike_metrics else 0.0

        calls_above = {k: m.ce_oi for k, m in strike_metrics.items() if k >= spot_price - 10.0}
        fortress_res_k = max(calls_above.items(), key=lambda x: x[1])[0] if calls_above else (atm_strike + 100)
        fortress_res_dex = strike_metrics[fortress_res_k].call_dex_cr if fortress_res_k in strike_metrics else 0.0

        # Relative Capital Imbalance Ratio in [-1.0, +1.0]
        denom_tot = total_put_dex + total_call_dex
        capital_imbalance_ratio = (total_put_dex - total_call_dex) / (denom_tot + 1e-4) if denom_tot > 0 else 0.0

        # ----------------------------------------------------------------------
        # Pillar 3: Absorption Elasticity Coefficient (E_Abs)
        # ----------------------------------------------------------------------
        # E_Abs = Active_Delta_Injection / delta_spot
        # When Spot drops (dS < 0) but Active Delta is injected (dDEX > 0), E_Abs is negative -> BULLISH ABSORPTION!
        # When Spot rallies (dS > 0) but Call Writers sell heavily (dDEX < 0), E_Abs is negative -> BEARISH ABSORPTION (Bull Trap)!
        reg_floor = 0.5  # Prevents division by zero
        denom_ds = delta_spot if abs(delta_spot) >= reg_floor else (reg_floor if delta_spot >= 0 else -reg_floor)
        absorption_elasticity = net_active_injection_cr / denom_ds

        # Classify Macro Absorption Regime
        regime, confidence = self._classify_absorption_regime(
            delta_spot=delta_spot,
            net_active_injection=net_active_injection_cr,
            elasticity=absorption_elasticity,
            active_pe_injection=total_active_pe_dex,
            active_ce_injection=total_active_ce_dex
        )

        # ----------------------------------------------------------------------
        # Pillar 4: Statistical Normalization & Directional Bias
        # ----------------------------------------------------------------------
        self.net_dex_stats.update(net_writer_dex_cr)
        self.active_dex_stats.update(net_active_injection_cr)

        dex_z = self.net_dex_stats.z_score(net_writer_dex_cr)
        active_z = self.active_dex_stats.z_score(net_active_injection_cr)

        # Macro Directional Stance
        macro_bias = self._determine_macro_bias(
            net_writer_dex_cr=net_writer_dex_cr,
            dex_zscore=dex_z,
            active_injection_cr=net_active_injection_cr,
            absorption_regime=regime,
            capital_imbalance_ratio=capital_imbalance_ratio
        )

        # Telemetry summary
        telemetry = (
            f"WriterDEX=Rs. {net_writer_dex_cr:+,.0f} Cr (Z={dex_z:+.1f}) | "
            f"ActiveFlow=Rs. {net_active_injection_cr:+,.0f} Cr vs Passive=Rs. {total_passive_drift:+,.0f} Cr | "
            f"E_Abs={absorption_elasticity:+.1f} | Regime={regime} ({macro_bias})"
        )

        snapshot = MacroDEXSnapshot(
            timestamp=timestamp,
            spot_price=spot_price,
            delta_spot=round(delta_spot, 2),
            elapsed_seconds=elapsed_sec,
            total_call_dex_cr=round(total_call_dex, 2),
            total_put_dex_cr=round(total_put_dex, 2),
            net_writer_dex_cr=round(net_writer_dex_cr, 2),
            fortress_support_strike=fortress_supp_k,
            fortress_support_dex_cr=round(fortress_supp_dex, 2),
            fortress_resistance_strike=fortress_res_k,
            fortress_resistance_dex_cr=round(fortress_res_dex, 2),
            writer_capital_ratio=round(total_put_dex / max(total_call_dex, 0.1), 2),
            delta_total_dex_cr=round(delta_total_dex, 2),
            active_delta_injection_cr=round(net_active_injection_cr, 2),
            active_call_dex_injection_cr=round(total_active_ce_dex, 2),
            active_put_dex_injection_cr=round(total_active_pe_dex, 2),
            passive_gamma_drift_cr=round(total_passive_drift, 2),
            active_flow_percentage=round(
                abs(net_active_injection_cr) / (abs(net_active_injection_cr) + abs(total_passive_drift) + 1.0) * 100.0,
                1
            ),
            absorption_elasticity=round(absorption_elasticity, 2),
            absorption_regime=regime,
            absorption_confidence=round(confidence, 2),
            dex_zscore=round(dex_z, 2),
            active_dex_zscore=round(active_z, 2),
            macro_directional_bias=macro_bias,
            telemetry_summary=telemetry,
            strikes=strike_metrics
        )

        self.history.append(snapshot)
        self.prev_snapshot = snapshot
        return snapshot

    # --------------------------------------------------------------------------
    # Absorption Regime Classifier (Mathematical Logic)
    # --------------------------------------------------------------------------
    def _classify_absorption_regime(
        self,
        delta_spot: float,
        net_active_injection: float,
        elasticity: float,
        active_pe_injection: float,
        active_ce_injection: float
    ) -> Tuple[str, float]:
        """
        Classifies whether the market is absorbing, expanding, or capitulating.
        Returns: (regime_str, confidence_float)
        """
        thresh = self.active_injection_threshold_cr
        spot_thresh = self.absorption_spot_threshold_pts

        # 1. Bullish Absorption: Spot dropping or testing floor, but Put writers aggressively injecting capital
        if delta_spot <= -spot_thresh and net_active_injection >= thresh:
            conf = min(1.0, 0.60 + abs(net_active_injection) / (thresh * 4.0))
            return "BULLISH_ABSORPTION", conf

        # 2. Bearish Absorption (Bull Trap): Spot breaking high, but Call writers selling heavily into the spike
        if delta_spot >= spot_thresh and net_active_injection <= -thresh:
            conf = min(1.0, 0.60 + abs(net_active_injection) / (thresh * 4.0))
            return "BEARISH_ABSORPTION", conf

        # 3. True Bullish Expansion: Spot rising AND Put writers chasing/adding capital
        if delta_spot >= spot_thresh and net_active_injection >= thresh:
            conf = min(1.0, 0.60 + (net_active_injection / (thresh * 3.0)))
            return "TRUE_BULLISH_EXPANSION", conf

        # 4. True Bearish Expansion (Cascade): Spot collapsing AND Put writers capitulating/fleeing (dOI_PE < 0)
        if delta_spot <= -spot_thresh and net_active_injection <= -thresh:
            conf = min(1.0, 0.60 + (abs(net_active_injection) / (thresh * 3.0)))
            return "TRUE_BEARISH_EXPANSION", conf

        # 5. Balanced Chop: Passive drift dominates active capital flow
        return "BALANCED_CHOP", 0.50

    def _determine_macro_bias(
        self,
        net_writer_dex_cr: float,
        dex_zscore: float,
        active_injection_cr: float,
        absorption_regime: str,
        capital_imbalance_ratio: float = 0.0
    ) -> str:
        """Determines the prevailing institutional macro stance for the session."""
        if absorption_regime in ("BULLISH_ABSORPTION", "TRUE_BULLISH_EXPANSION"):
            return "BULLISH"
        if absorption_regime in ("BEARISH_ABSORPTION", "TRUE_BEARISH_EXPANSION"):
            return "BEARISH"

        # Statistical Welford Z-Score (active after >= 3 bars) or Relative Capital Imbalance (>67.5% dominance)
        if dex_zscore >= self.zscore_extreme or capital_imbalance_ratio >= 0.35:
            return "BULLISH"
        if dex_zscore <= -self.zscore_extreme or capital_imbalance_ratio <= -0.35:
            return "BEARISH"

        return "NEUTRAL"

    # --------------------------------------------------------------------------
    # Divergence Radar (Institutional Lie Detector)
    # --------------------------------------------------------------------------
    def detect_dex_divergence(self, lookback_bars: int = 5) -> Optional[Dict[str, Any]]:
        """
        Scans recent 3M snapshots for Peak/Trough divergences between Spot Price and Active DEX.
        Detects:
          - BEARISH_DIVERGENCE_BULL_TRAP: Spot High_2 > High_1, but Active_DEX_2 < Active_DEX_1
          - BULLISH_DIVERGENCE_BEAR_TRAP: Spot Low_2 < Low_1, but Active_DEX_2 > Active_DEX_1
        """
        if len(self.history) < lookback_bars:
            return None

        window = self.history[-lookback_bars:]
        spot_series = [s.spot_price for s in window]
        active_dex_series = [s.active_delta_injection_cr for s in window]
        net_dex_series = [s.net_writer_dex_cr for s in window]

        curr = window[-1]
        prev_max_spot = max(spot_series[:-1])
        prev_min_spot = min(spot_series[:-1])

        # Bearish Divergence: Current Spot is making a new high, but Active DEX is deeply negative
        if curr.spot_price >= prev_max_spot and curr.active_delta_injection_cr < -self.active_injection_threshold_cr:
            return {
                "type": "BEARISH_DIVERGENCE_BULL_TRAP",
                "spot": curr.spot_price,
                "prev_max_spot": prev_max_spot,
                "active_injection_cr": curr.active_delta_injection_cr,
                "reason": (
                    f"Spot pushed to new high {curr.spot_price:.1f} >= {prev_max_spot:.1f}, "
                    f"but institutional capital dumped Rs. {curr.active_delta_injection_cr:,.0f} Cr into Call Writing."
                ),
                "suggested_action": "VETO_CALL_BUY_PREPARE_PUTS"
            }

        # Bullish Divergence: Current Spot is making a new low, but Active DEX is deeply positive
        if curr.spot_price <= prev_min_spot and curr.active_delta_injection_cr > self.active_injection_threshold_cr:
            return {
                "type": "BULLISH_DIVERGENCE_BEAR_TRAP",
                "spot": curr.spot_price,
                "prev_min_spot": prev_min_spot,
                "active_injection_cr": curr.active_delta_injection_cr,
                "reason": (
                    f"Spot broke to new low {curr.spot_price:.1f} <= {prev_min_spot:.1f}, "
                    f"but institutional capital injected Rs. +{curr.active_delta_injection_cr:,.0f} Cr in Put Writing absorption."
                ),
                "suggested_action": "VETO_PUT_BUY_PREPARE_CALLS"
            }

        return None

    def export_dataframe(self) -> pd.DataFrame:
        """Exports the intraday snapshot history as a structured pandas DataFrame."""
        if not self.history:
            return pd.DataFrame()

        rows = []
        for s in self.history:
            rows.append({
                "timestamp": s.timestamp,
                "spot_price": s.spot_price,
                "delta_spot": s.delta_spot,
                "total_call_dex_cr": s.total_call_dex_cr,
                "total_put_dex_cr": s.total_put_dex_cr,
                "net_writer_dex_cr": s.net_writer_dex_cr,
                "fortress_support_strike": s.fortress_support_strike,
                "fortress_support_dex_cr": s.fortress_support_dex_cr,
                "fortress_resistance_strike": s.fortress_resistance_strike,
                "fortress_resistance_dex_cr": s.fortress_resistance_dex_cr,
                "delta_total_dex_cr": s.delta_total_dex_cr,
                "active_delta_injection_cr": s.active_delta_injection_cr,
                "passive_gamma_drift_cr": s.passive_gamma_drift_cr,
                "active_flow_percentage": s.active_flow_percentage,
                "absorption_elasticity": s.absorption_elasticity,
                "absorption_regime": s.absorption_regime,
                "absorption_confidence": s.absorption_confidence,
                "dex_zscore": s.dex_zscore,
                "macro_directional_bias": s.macro_directional_bias
            })
        return pd.DataFrame(rows)

    def _build_empty_snapshot(self, timestamp: datetime, spot: float) -> MacroDEXSnapshot:
        return MacroDEXSnapshot(
            timestamp=timestamp,
            spot_price=spot,
            delta_spot=0.0
        )
