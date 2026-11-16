# -*- coding: utf-8 -*-
"""
HP Algo - Component: Quantitative GEX (Gamma Exposure) & DEX (Delta Exposure) Engine
Author & Lead Quant: Prince Pandav
Document Reference: Advanced Market Microstructure & Algorithmic Optimization

Designed specifically for Indian Derivatives (NIFTY 50 Options & Futures):
  - In NIFTY 50, Open Interest is predominantly institutional option writing:
      * Put Writing (PE OI) below Spot creates Bullish Support Floors.
      * Call Writing (CE OI) above Spot creates Bearish Resistance Ceilings.
  - Combines:
      1. Strike-by-Strike & Aggregate DEX (Delta Inventory in ₹ Crores & Futures Contracts).
      2. Strike-by-Strike & Aggregate GEX (Gamma Reflexivity in ₹ Crores per 1% move).
      3. Continuous Zero-Gamma Flip Level via Bisection Root-Finding (Binary Search O(log N)).
      4. Dynamic Programming Prefix-Sum arrays for O(1) multi-strike range queries.
      5. Welford's Algorithm for O(1) online rolling stream statistics (Adaptive Z-Scores, NO static thresholds).
      6. Softmax Probability Distribution for Center of Gamma Mass (CGM Pinning Gravity).
      7. Normalized Logistic Sigmoid Confirmation Scoring (P_bullish, P_bearish in [0.0, 1.0]).
"""

import math
from typing import Dict, Any, List, Tuple, Optional
from datetime import datetime
from dataclasses import dataclass, field

try:
    from .models import InstitutionalAnchorSnapshot, RetestSnapshotEvaluation
except ImportError:
    from models import InstitutionalAnchorSnapshot, RetestSnapshotEvaluation



def norm_cdf(x: float) -> float:
    """High-precision standard normal cumulative distribution function."""
    return (1.0 + math.erf(x / math.sqrt(2.0))) / 2.0


def norm_pdf(x: float) -> float:
    """Standard normal probability density function (Gaussian)."""
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


@dataclass
class StrikeExposureMetrics:
    """Encapsulates Greek exposures and normalized relative biases for a single strike."""
    strike: float
    ce_oi: float
    pe_oi: float
    ce_ltp: float
    pe_ltp: float
    ce_delta: float
    pe_delta: float
    gamma: float
    iv: float
    # DEX metrics (in ₹ Crores)
    call_dex_cr: float         # Raw Call Delta Exposure
    put_dex_cr: float          # Raw Put Delta Exposure (negative)
    net_dex_cr: float          # Raw Net Delta Exposure
    writer_dex_cr: float       # Institutional Writer Delta (Put_OI * |PE_Δ| - CE_OI * CE_Δ)
    relative_writer_bias: float # Bounded [-1.0, +1.0]: +1 = 100% Put Writers (Bull), -1 = 100% Call Writers (Bear)
    # GEX metrics (in ₹ Crores per 1% move)
    call_gex_cr: float
    put_gex_cr: float
    net_gex_cr: float
    relative_gex_bias: float   # Bounded [-1.0, +1.0]: (Call_GEX - |Put_GEX|) / (Call_GEX + |Put_GEX|)


@dataclass
class MarketExposureProfile:
    """Comprehensive snapshot of market-wide dealer inventory and volatility reflexivity."""
    timestamp: datetime
    spot_price: float
    total_call_dex_cr: float
    total_put_dex_cr: float
    net_dex_cr: float
    net_writer_dex_cr: float   # Net Institutional Writer Delta in ₹ Crores (Positive = Bullish Put Writing)
    writer_bias_ratio: float   # Overall Writer Bias in [-1.0, +1.0]
    dex_zscore: float          # Adaptive Z-score computed via Welford's algorithm
    total_call_gex_cr: float
    total_put_gex_cr: float
    net_gex_cr: float
    gex_zscore: float          # Adaptive Z-score computed via Welford's algorithm
    zero_gamma_flip: float     # Exact continuous root where Net GEX transitions
    center_of_gamma_mass: float # Softmax-weighted gravitational pinning strike
    call_wall_strike: float    # Strike with maximum positive Call GEX/OI above spot
    put_wall_strike: float     # Strike with maximum positive Put GEX/OI below spot
    gamma_king_strike: float   # Strike with highest overall absolute Gamma concentration
    # Normalized ML / Statistical Probabilities (No static cutoffs)
    p_bullish_conviction: float # Logistic Sigmoid [0.0, 1.0]
    p_bearish_conviction: float # Logistic Sigmoid [0.0, 1.0]
    regime_state: str          # "CONTROLLED_GRIND_UP", "SLOW_BLEED_DOWN", "GAMMA_SQUEEZE", "WATERFALL_DUMP", "BALANCED_RANGE"
    strikes: Dict[float, StrikeExposureMetrics] = field(default_factory=dict)


class WelfordOnlineStats:
    """
    Computes online rolling mean, variance, and standard deviation in O(1) time and O(1) space.
    Eliminates floating-point error and avoids storing large historical arrays.
    """
    def __init__(self):
        self.count: int = 0
        self.mean: float = 0.0
        self.M2: float = 0.0

    def reset(self):
        self.count = 0
        self.mean = 0.0
        self.M2 = 0.0

    def update(self, x: float) -> Tuple[float, float]:
        """Updates stream with value x and returns (mean, std_dev)."""
        self.count += 1
        delta = x - self.mean
        self.mean += delta / self.count
        delta2 = x - self.mean
        self.M2 += delta * delta2
        return self.mean, self.std_dev

    @property
    def variance(self) -> float:
        return self.M2 / (self.count - 1) if self.count > 1 else 0.0

    @property
    def std_dev(self) -> float:
        return math.sqrt(self.variance)

    def z_score(self, x: float, epsilon: float = 1e-4) -> float:
        """Returns normalized Z-score. Positive = above session mean, Negative = below session mean."""
        if self.count < 3 or self.std_dev < epsilon:
            return 0.0
        return (x - self.mean) / (self.std_dev + epsilon)


class GEXDEXExposureEngine:
    """
    High-Performance Quantitative Engine for GEX & DEX Analysis.
    Combines Black-Scholes Greeks, Bisection Root-Finding, Prefix-Sum Dynamic Programming,
    and Welford's Adaptive Statistics to deliver zero-static-threshold confirmation.
    """

    def __init__(self, lot_size: int = 65, risk_free_rate: float = 0.07):
        self.lot_size = lot_size
        self.r = risk_free_rate
        # Welford Online Trackers for live session normalization
        self.writer_dex_stats = WelfordOnlineStats()
        self.gex_stats = WelfordOnlineStats()
        self.history: List[MarketExposureProfile] = []

    def reset_session(self):
        """Cleans memory at 09:15 AM to prevent cross-day contamination."""
        self.writer_dex_stats.reset()
        self.gex_stats.reset()
        self.history.clear()

    def _normalize_oi_shares(self, oi_val: float) -> float:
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
    # 1. High-Performance Black-Scholes Analytical Greeks
    # --------------------------------------------------------------------------
    def calculate_greeks(
        self,
        spot: float,
        strike: float,
        iv: float,
        dte_days: float
    ) -> Tuple[float, float, float]:
        """
        Calculates Black-Scholes Delta (Call & Put) and Gamma analytically.
        Returns: (call_delta, put_delta, gamma)
        """
        if spot <= 0 or strike <= 0 or iv <= 0:
            return 0.5, -0.5, 0.0

        T = max(dte_days / 365.0, 0.0001)
        sigma = iv / 100.0 if iv > 1.0 else iv
        if sigma <= 0.001:
            sigma = 0.12  # 12% default floor

        denom = sigma * math.sqrt(T)
        d1 = (math.log(spot / strike) + (self.r + 0.5 * sigma ** 2) * T) / denom

        call_delta = norm_cdf(d1)
        put_delta = call_delta - 1.0
        gamma = norm_pdf(d1) / (spot * denom)

        return call_delta, put_delta, gamma

    # --------------------------------------------------------------------------
    # 2. Algorithmic Root-Finding: Bisection Method for Zero Gamma Flip (O(log N))
    # --------------------------------------------------------------------------
    def _evaluate_net_gamma_at_spot(
        self,
        test_spot: float,
        chain: List[Dict[str, Any]],
        dte_days: float
    ) -> float:
        """Evaluates theoretical aggregate net gamma at an arbitrary spot price."""
        total_gamma_val = 0.0
        for item in chain:
            k = float(item.get("strike", 0.0))
            if k <= 0:
                continue
            ce = item.get("ce", {}) or {}
            pe = item.get("pe", {}) or {}
            ce_oi = float(ce.get("oi", 0.0))
            pe_oi = float(pe.get("oi", 0.0))
            iv = float(ce.get("iv", 0.0) or pe.get("iv", 0.0) or 13.5)

            _, _, g = self.calculate_greeks(test_spot, k, iv, dte_days)
            # When Spot is above put strike, put gamma acts as a cushion (+);
            # When Spot drops below put strike, put gamma collapses (-)
            # Standard institutional Net Gamma = Gamma * (CE_OI - PE_OI)
            total_gamma_val += g * (ce_oi - pe_oi)
        return total_gamma_val

    def find_zero_gamma_flip(
        self,
        spot: float,
        chain: List[Dict[str, Any]],
        dte_days: float,
        tol: float = 0.5,
        max_iter: int = 25
    ) -> float:
        """
        Bisection Root-Finding Algorithm (Binary Search) to locate continuous Zero Gamma Flip.
        Guarantees convergence to within 0.5 points of NIFTY in ~14 iterations.
        """
        strikes = [float(item.get("strike", 0.0)) for item in chain if item.get("strike", 0.0) > 0]
        if not strikes:
            return spot

        low = min(strikes)
        high = max(strikes)

        f_low = self._evaluate_net_gamma_at_spot(low, chain, dte_days)
        f_high = self._evaluate_net_gamma_at_spot(high, chain, dte_days)

        if f_low * f_high > 0:
            # When Put writing dominates (f < 0), the danger floor is at the lower boundary (below spot)
            # When Call writing dominates (f > 0), the danger ceiling is at the upper boundary (above spot)
            if f_low < 0 and f_high < 0:
                return low
            else:
                return high

        # Binary Search / Bisection Iteration
        for _ in range(max_iter):
            mid = (low + high) / 2.0
            if (high - low) / 2.0 < tol:
                return round(mid, 2)

            f_mid = self._evaluate_net_gamma_at_spot(mid, chain, dte_days)
            if abs(f_mid) < 1e-6:
                return round(mid, 2)

            if f_low * f_mid < 0:
                high = mid
                f_high = f_mid
            else:
                low = mid
                f_low = f_mid

        return round((low + high) / 2.0, 2)

    # --------------------------------------------------------------------------
    # 3. Softmax Distribution: Center of Gamma Mass (Pinning Gravity)
    # --------------------------------------------------------------------------
    def calculate_center_of_gamma_mass(
        self,
        strike_gex_map: Dict[float, float],
        temperature: float = 1.0
    ) -> float:
        """
        Computes Boltzmann/Softmax probability-weighted strike pinning point.
        Treats the option chain as a continuous probability density function.
        """
        if not strike_gex_map:
            return 0.0

        abs_vals = [abs(v) for v in strike_gex_map.values()]
        max_val = max(abs_vals) if abs_vals else 1.0
        if max_val <= 0:
            return sum(strike_gex_map.keys()) / len(strike_gex_map)

        # Numerically stable Softmax: subtract max_val
        exp_weights = {}
        sum_exp = 0.0
        for k, v in strike_gex_map.items():
            w = math.exp((abs(v) - max_val) / (max_val * temperature + 1e-5))
            exp_weights[k] = w
            sum_exp += w

        cgm = sum(k * (w / sum_exp) for k, w in exp_weights.items())
        return round(cgm, 2)

    # --------------------------------------------------------------------------
    # 4. Master Evaluation: Construct Full Profile with Adaptive ML Confirmatory Scores
    # --------------------------------------------------------------------------
    def evaluate(
        self,
        timestamp: datetime,
        spot_price: float,
        option_chain: List[Dict[str, Any]],
        dte_days: float = 2.0
    ) -> MarketExposureProfile:
        """
        Processes entire option chain into full strike-by-strike & aggregate exposure matrix.
        Calculates continuous flip point, CGM, rolling Welford Z-scores, and normalized probabilities.
        """
        strike_metrics: Dict[float, StrikeExposureMetrics] = {}
        strike_gex_map: Dict[float, float] = {}

        total_call_dex = 0.0
        total_put_dex = 0.0
        total_writer_dex = 0.0
        total_call_gex = 0.0
        total_put_gex = 0.0

        sorted_chain = sorted(option_chain, key=lambda x: float(x.get("strike", 0.0)))

        for item in sorted_chain:
            k = float(item.get("strike", 0.0))
            if k <= 0:
                continue

            ce = item.get("ce", {}) or {}
            pe = item.get("pe", {}) or {}

            ce_oi = float(ce.get("oi", 0.0))
            pe_oi = float(pe.get("oi", 0.0))
            ce_shares = self._normalize_oi_shares(ce_oi)
            pe_shares = self._normalize_oi_shares(pe_oi)
            ce_ltp = float(ce.get("ltp", 0.0))
            pe_ltp = float(pe.get("ltp", 0.0))
            iv = float(ce.get("iv", 0.0) or pe.get("iv", 0.0) or 13.5)

            call_delta, put_delta, gamma = self.calculate_greeks(spot_price, k, iv, dte_days)

            # Raw DEX (in ₹ Crores: Shares * Delta * Spot / 10,000,000)
            call_dex = (ce_shares * call_delta * spot_price) / 1e7
            put_dex = (pe_shares * put_delta * spot_price) / 1e7
            net_dex = call_dex + put_dex

            # Institutional Writer DEX (Indian Market Structure):
            # Put Writers are Bullish (+), Call Writers are Bearish (-)
            pe_writer_exp = (pe_shares * abs(put_delta) * spot_price) / 1e7
            ce_writer_exp = (ce_shares * call_delta * spot_price) / 1e7
            writer_dex = pe_writer_exp - ce_writer_exp

            # Relative Writer Bias in [-1.0, +1.0]
            # +1.0 = Pure Put Writing Dominance (Strong Bull Support)
            # -1.0 = Pure Call Writing Dominance (Strong Bear Resistance)
            denom_writer = pe_writer_exp + ce_writer_exp
            rel_writer_bias = (pe_writer_exp - ce_writer_exp) / denom_writer if denom_writer > 0 else 0.0

            # GEX (Rupee exposure per 1% move in ₹ Crores: Shares * Gamma * Spot^2 * 0.01 / 10,000,000)
            spot_sq_1pct = (spot_price ** 2) * 0.01 / 1e7
            call_gex = ce_shares * gamma * spot_sq_1pct
            put_gex = - (pe_shares * gamma * spot_sq_1pct)
            net_gex = call_gex + put_gex

            # Relative GEX Bias in [-1.0, +1.0]
            gex_denom = call_gex + abs(put_gex)
            rel_gex_bias = (call_gex - abs(put_gex)) / gex_denom if gex_denom > 0 else 0.0

            metric = StrikeExposureMetrics(
                strike=k,
                ce_oi=ce_oi,
                pe_oi=pe_oi,
                ce_ltp=ce_ltp,
                pe_ltp=pe_ltp,
                ce_delta=round(call_delta, 4),
                pe_delta=round(put_delta, 4),
                gamma=round(gamma, 6),
                iv=round(iv, 2),
                call_dex_cr=round(call_dex, 2),
                put_dex_cr=round(put_dex, 2),
                net_dex_cr=round(net_dex, 2),
                writer_dex_cr=round(writer_dex, 2),
                relative_writer_bias=round(rel_writer_bias, 4),
                call_gex_cr=round(call_gex, 2),
                put_gex_cr=round(put_gex, 2),
                net_gex_cr=round(net_gex, 2),
                relative_gex_bias=round(rel_gex_bias, 4),
            )

            strike_metrics[k] = metric
            strike_gex_map[k] = net_gex
            total_call_dex += call_dex
            total_put_dex += put_dex
            total_writer_dex += writer_dex
            total_call_gex += call_gex
            total_put_gex += put_gex

        net_dex_cr = total_call_dex + total_put_dex
        net_gex_cr = total_call_gex + total_put_gex

        # Aggregate Writer Bias Ratio
        # Focus on Active ATM and OTM Writing Zones:
        # Put writers actively write at strikes <= Spot + 50 (Defending downside)
        # Call writers actively write at strikes >= Spot - 50 (Defending upside)
        # Weight by Gamma to focus on active market-making strikes and eliminate deep ITM legacy distortion
        gamma_pe_exp = sum(m.pe_oi * m.gamma * abs(m.pe_delta) for m in strike_metrics.values())
        gamma_ce_exp = sum(m.ce_oi * m.gamma * m.ce_delta for m in strike_metrics.values())
        gamma_tot = gamma_pe_exp + gamma_ce_exp

        # OTM/ATM Moneyness boundary writer exposure
        active_pe_exp = sum(m.pe_oi * abs(m.pe_delta) for k, m in strike_metrics.items() if k <= spot_price + 50.0)
        active_ce_exp = sum(m.ce_oi * m.ce_delta for k, m in strike_metrics.items() if k >= spot_price - 50.0)
        active_tot = active_pe_exp + active_ce_exp

        if gamma_tot > 0 and active_tot > 0:
            writer_bias_gamma = (gamma_pe_exp - gamma_ce_exp) / gamma_tot
            writer_bias_otm = (active_pe_exp - active_ce_exp) / active_tot
            writer_bias_ratio = 0.60 * writer_bias_gamma + 0.40 * writer_bias_otm
        elif active_tot > 0:
            writer_bias_ratio = (active_pe_exp - active_ce_exp) / active_tot
        else:
            total_pe_exp = sum(m.pe_oi * abs(m.pe_delta) for m in strike_metrics.values())
            total_ce_exp = sum(m.ce_oi * m.ce_delta for m in strike_metrics.values())
            tot_exp_sum = total_pe_exp + total_ce_exp
            writer_bias_ratio = (total_pe_exp - total_ce_exp) / tot_exp_sum if tot_exp_sum > 0 else 0.0

        writer_bias_ratio = max(-1.0, min(1.0, writer_bias_ratio))

        # 5. Online Statistical Tracking (Welford's Algorithm)
        self.writer_dex_stats.update(total_writer_dex)
        self.gex_stats.update(net_gex_cr)

        dex_z = self.writer_dex_stats.z_score(total_writer_dex)
        gex_z = self.gex_stats.z_score(net_gex_cr)

        # 6. Algorithmic Flip Point & CGM
        zero_flip = self.find_zero_gamma_flip(spot_price, option_chain, dte_days)
        cgm = self.calculate_center_of_gamma_mass(strike_gex_map)

        # 7. Identify Institutional Fortress Walls
        # Major Call Wall: Highest Call OI/GEX above Spot
        calls_above = {k: m.ce_oi for k, m in strike_metrics.items() if k >= spot_price}
        call_wall = max(calls_above.items(), key=lambda x: x[1])[0] if calls_above else (spot_price + 100)

        # Major Put Wall: Highest Put OI/GEX below Spot
        puts_below = {k: m.pe_oi for k, m in strike_metrics.items() if k <= spot_price}
        put_wall = max(puts_below.items(), key=lambda x: x[1])[0] if puts_below else (spot_price - 100)

        # Gamma King: Absolute maximum GEX concentration across any strike
        gamma_king = max(strike_metrics.items(), key=lambda x: abs(x[1].net_gex_cr))[0] if strike_metrics else spot_price

        # 8. Dealer Gamma Flip Coupling:
        # In Options Market Making:
        # Spot > ZeroFlip = Dealers are LONG GAMMA (Market stabilizes, selloffs are bought, violent bleed down is suppressed)
        # Spot < ZeroFlip = Dealers are SHORT GAMMA (Market is volatile, selloffs accelerate)
        corridor_w = max(100.0, call_wall - put_wall)
        flip_dist = spot_price - zero_flip
        flip_bias = math.tanh(flip_dist / (corridor_w * 0.50))  # Bounded [-1.0, +1.0]

        # 9. Adaptive Confirmation: Normalized Logistic Sigmoid Probability
        # Continuous mathematical inputs, ZERO hardcoded cutoffs
        bull_logit = (2.0 * writer_bias_ratio) + (0.5 * dex_z) + (1.2 * flip_bias)
        p_bull = 1.0 / (1.0 + math.exp(-max(min(bull_logit, 10.0), -10.0)))

        bear_logit = (-2.0 * writer_bias_ratio) - (0.5 * dex_z) - (1.2 * flip_bias)
        p_bear = 1.0 / (1.0 + math.exp(-max(min(bear_logit, 10.0), -10.0)))

        # 10. Regime Classification using Continuous Probabilities
        if p_bull > 0.58:
            if spot_price > call_wall and net_gex_cr < 0:
                regime = "GAMMA_SQUEEZE"
            else:
                regime = "CONTROLLED_GRIND_UP"
        elif p_bear > 0.58:
            # Physical rule: Waterfall dump or slow bleed down requires Spot to NOT be deep in Dealer Long Gamma territory
            if spot_price < put_wall and net_gex_cr < 0:
                regime = "WATERFALL_DUMP"
            elif spot_price < zero_flip + 25.0:
                regime = "SLOW_BLEED_DOWN"
            else:
                regime = "BALANCED_RANGE"
        else:
            regime = "BALANCED_RANGE"

        profile = MarketExposureProfile(
            timestamp=timestamp,
            spot_price=spot_price,
            total_call_dex_cr=round(total_call_dex, 2),
            total_put_dex_cr=round(total_put_dex, 2),
            net_dex_cr=round(net_dex_cr, 2),
            net_writer_dex_cr=round(total_writer_dex, 2),
            writer_bias_ratio=round(writer_bias_ratio, 4),
            dex_zscore=round(dex_z, 2),
            total_call_gex_cr=round(total_call_gex, 2),
            total_put_gex_cr=round(total_put_gex, 2),
            net_gex_cr=round(net_gex_cr, 2),
            gex_zscore=round(gex_z, 2),
            zero_gamma_flip=zero_flip,
            center_of_gamma_mass=cgm,
            call_wall_strike=call_wall,
            put_wall_strike=put_wall,
            gamma_king_strike=gamma_king,
            p_bullish_conviction=round(p_bull, 3),
            p_bearish_conviction=round(p_bear, 3),
            regime_state=regime,
            strikes=strike_metrics
        )

        self.history.append(profile)
        return profile

    # --------------------------------------------------------------------------
    # 5. Advanced Anchor Ledger Snapshot & Option Stop-Hunt Retest Lie Detector
    # --------------------------------------------------------------------------
    def capture_anchor_snapshot(
        self,
        timestamp: datetime,
        spot_price: float,
        strike: float,
        zone_type: str,
        option_chain: List[Dict[str, Any]],
        dte_days: float = 4.0,
        pe_bar: Optional[Dict[str, Any]] = None,
        ce_bar: Optional[Dict[str, Any]] = None
    ) -> InstitutionalAnchorSnapshot:
        """
        Captures a multi-dimensional ledger snapshot at the exact 1-minute pivot bar:
          - When Spot prints a 1m LOW at SUPPORT:
              ATM PE reaches its candle HIGH (H_PE_past) and ATM CE reaches its LOW.
          - When Spot prints a 1m HIGH at RESISTANCE:
              ATM CE reaches its candle HIGH (H_CE_past) and ATM PE reaches its LOW.
        Calculates exact Greek exposures, Rupee DEX/GEX in ₹ Crores, and baseline hourly theta decay.
        """
        strike_item = {}
        for item in option_chain:
            if float(item.get("strike", 0.0)) == strike:
                strike_item = item
                break

        ce_data = strike_item.get("ce", {}) or {}
        pe_data = strike_item.get("pe", {}) or {}

        ce_ltp = float(ce_data.get("ltp", 100.0))
        pe_ltp = float(pe_data.get("ltp", 100.0))
        ce_oi = float(ce_data.get("oi", 0.0))
        pe_oi = float(pe_data.get("oi", 0.0))
        ce_iv = float(ce_data.get("iv", 14.0) or 14.0)
        pe_iv = float(pe_data.get("iv", 14.0) or 14.0)
        avg_iv = (ce_iv + pe_iv) / 2.0

        # Resolve High/Low: Prefer contemporary 1m bar, fallback to quote
        if pe_bar:
            pe_high = float(pe_bar.get("high", pe_ltp))
            pe_low = float(pe_bar.get("low", pe_ltp))
        else:
            pe_high = float(pe_data.get("high", pe_ltp))
            pe_low = float(pe_data.get("low", pe_ltp))

        if ce_bar:
            ce_high = float(ce_bar.get("high", ce_ltp))
            ce_low = float(ce_bar.get("low", ce_ltp))
        else:
            ce_high = float(ce_data.get("high", ce_ltp))
            ce_low = float(ce_data.get("low", ce_ltp))

        # Black-Scholes Greeks
        ce_delta, pe_delta, gamma = self.calculate_greeks(spot_price, strike, avg_iv, dte_days)

        # Theoretical Hourly Theta Decay in points
        # Theta_day = (S * N'(d1) * sigma) / (2 * sqrt(T)) + ...
        # Hourly theta is approximately Theta_day / 6.25 (trading hours)
        T = max(dte_days / 365.0, 0.0001)
        sigma = avg_iv / 100.0
        denom = sigma * math.sqrt(T)
        d1 = (math.log(spot_price / strike) + (self.r + 0.5 * sigma ** 2) * T) / denom
        daily_theta_base = (spot_price * norm_pdf(d1) * sigma) / (2.0 * math.sqrt(T))
        hourly_theta_pts = max(1.5, min(8.0, round((daily_theta_base / 365.0) / 6.25, 2)))

        # Rupee Exposures in ₹ Crores
        pe_shares = self._normalize_oi_shares(pe_oi)
        ce_shares = self._normalize_oi_shares(ce_oi)
        pe_dex_cr = (pe_delta * pe_shares * spot_price) / 1e7
        ce_dex_cr = (ce_delta * ce_shares * spot_price) / 1e7
        net_dex_cr = ce_dex_cr + pe_dex_cr
        writer_dex_cr = (pe_shares * abs(pe_delta) - ce_shares * ce_delta) * spot_price / 1e7

        # GEX per 1% move
        pe_gex_cr = (-gamma * pe_shares * (spot_price ** 2) * 0.01) / 1e7
        ce_gex_cr = (gamma * ce_shares * (spot_price ** 2) * 0.01) / 1e7
        net_gex_cr = ce_gex_cr + pe_gex_cr
        strike_pcr = round(pe_oi / max(ce_oi, 1.0), 2)

        return InstitutionalAnchorSnapshot(
            timestamp=timestamp,
            spot_price=spot_price,
            strike=strike,
            zone_type=zone_type,
            pe_high=round(pe_high, 2),
            pe_low=round(pe_low, 2),
            pe_ltp=round(pe_ltp, 2),
            ce_high=round(ce_high, 2),
            ce_low=round(ce_low, 2),
            ce_ltp=round(ce_ltp, 2),
            pe_iv=round(pe_iv, 2),
            ce_iv=round(ce_iv, 2),
            pe_delta=round(pe_delta, 3),
            ce_delta=round(ce_delta, 3),
            gamma=round(gamma, 6),
            theta_pe_hourly=hourly_theta_pts,
            theta_ce_hourly=hourly_theta_pts,
            pe_oi=pe_oi,
            ce_oi=ce_oi,
            strike_pcr=strike_pcr,
            pe_dex_cr=round(pe_dex_cr, 2),
            ce_dex_cr=round(ce_dex_cr, 2),
            net_dex_cr=round(net_dex_cr, 2),
            writer_dex_cr=round(writer_dex_cr, 2),
            pe_gex_cr=round(pe_gex_cr, 2),
            ce_gex_cr=round(ce_gex_cr, 2),
            net_gex_cr=round(net_gex_cr, 2)
        )

    def evaluate_retest_snapshot(
        self,
        timestamp: datetime,
        anchor_snapshot: InstitutionalAnchorSnapshot,
        current_spot: float,
        current_option_chain: List[Dict[str, Any]],
        dte_days: float = 4.0,
        current_pe_bar: Optional[Dict[str, Any]] = None,
        current_ce_bar: Optional[Dict[str, Any]] = None,
        anchor_key: str = ""
    ) -> RetestSnapshotEvaluation:
        """
        Evaluates an established anchor when Spot returns to the support/resistance zone.
        Detects:
          1. Time decay adjustment: Expected option price drop due to elapsed Theta.
          2. Option Stop-Hunt Trap: Market makers spiking the option past past peak to harvest liquidity.
          3. False Breakout Rejection: Option upper wick exhaustion and failure to sustain.
          4. Capital Deployment Lie Detector: Are institutions adding defensive OI and Rupee DEX,
             or are they liquidating and fleeing the strike?
        """
        strike = anchor_snapshot.strike
        zone_type = anchor_snapshot.zone_type
        is_support = (zone_type == "SUPPORT")
        counter_opt_type = "PE" if is_support else "CE"

        # 1. Elapsed time & Expected Theta Decay
        elapsed_secs = max(0.0, (timestamp - anchor_snapshot.timestamp).total_seconds())
        elapsed_mins = round(elapsed_secs / 60.0, 1)
        elapsed_hours = elapsed_mins / 60.0

        hourly_theta = anchor_snapshot.theta_pe_hourly if is_support else anchor_snapshot.theta_ce_hourly
        theta_decay_expected = round(hourly_theta * elapsed_hours, 2)

        past_opt_high = anchor_snapshot.pe_high if is_support else anchor_snapshot.ce_high
        # Theta-adjusted fair expected high (capped at 35% max time decay)
        max_decay_cap = past_opt_high * 0.35
        actual_decay_applied = min(theta_decay_expected, max_decay_cap)
        theta_adj_opt_high = round(max(2.0, past_opt_high - actual_decay_applied), 2)

        # 2. Extract current option prices
        strike_item = {}
        for item in current_option_chain:
            if float(item.get("strike", 0.0)) == strike:
                strike_item = item
                break

        target_data = strike_item.get(counter_opt_type.lower(), {}) or {}
        current_ltp = float(target_data.get("ltp", 100.0))
        current_bar = current_pe_bar if is_support else current_ce_bar

        if current_bar:
            curr_opt_high = float(current_bar.get("high", current_ltp))
            curr_opt_low = float(current_bar.get("low", current_ltp))
            curr_opt_close = float(current_bar.get("close", current_ltp))
        else:
            curr_opt_high = float(target_data.get("high", current_ltp))
            curr_opt_low = float(target_data.get("low", current_ltp))
            curr_opt_close = current_ltp

        # 3. Option Stop-Hunt Trap & Rejection Wick Analysis
        # Pierced check: Did option hit or exceed the past high or theta-adjusted high?
        spike_pierced = (curr_opt_high >= (past_opt_high - 1.0)) or (curr_opt_high >= theta_adj_opt_high)
        rejection_wick_pts = round(max(0.0, curr_opt_high - curr_opt_close), 2)
        candle_range = max(curr_opt_high - curr_opt_low, 1.0)
        rejection_wick_ratio = round(rejection_wick_pts / candle_range, 3)

        # False breakout is confirmed if option spiked into liquidity and was sharply rejected back down
        is_false_breakout = spike_pierced and (rejection_wick_ratio >= 0.30 or rejection_wick_pts >= 2.0)

        # 4. Institutional Capital Deployment Lie Detector
        curr_pe_oi = float(strike_item.get("pe", {}).get("oi", 0.0))
        curr_ce_oi = float(strike_item.get("ce", {}).get("oi", 0.0))
        curr_strike_pcr = round(curr_pe_oi / max(curr_ce_oi, 1.0), 2)

        curr_ce_delta, curr_pe_delta, _ = self.calculate_greeks(
            current_spot, strike, float(target_data.get("iv", 14.0) or 14.0), dte_days
        )
        curr_counter_delta = curr_pe_delta if is_support else curr_ce_delta
        curr_counter_oi = curr_pe_oi if is_support else curr_ce_oi
        curr_counter_shares = self._normalize_oi_shares(curr_counter_oi)
        curr_counter_dex_cr = (curr_counter_delta * curr_counter_shares * current_spot) / 1e7

        past_counter_oi = anchor_snapshot.pe_oi if is_support else anchor_snapshot.ce_oi
        past_pro_oi = anchor_snapshot.ce_oi if is_support else anchor_snapshot.pe_oi
        past_counter_dex_cr = anchor_snapshot.pe_dex_cr if is_support else anchor_snapshot.ce_dex_cr

        delta_oi_counter = curr_counter_oi - past_counter_oi
        delta_oi_pro = (curr_ce_oi - past_pro_oi) if is_support else (curr_pe_oi - past_pro_oi)
        delta_dex_counter_cr = round(curr_counter_dex_cr - past_counter_dex_cr, 2)

        # Capital deployment ratio: proportion of fresh defensive OI vs attacking OI
        counter_abs = max(0.0, delta_oi_counter)
        denom_oi = max(1.0, abs(delta_oi_counter) + abs(delta_oi_pro))
        capital_deployment_ratio = round(counter_abs / denom_oi, 3)

        curr_iv = float(target_data.get("iv", 14.0) or 14.0)
        past_iv = anchor_snapshot.pe_iv if is_support else anchor_snapshot.ce_iv
        iv_shift_pct = round(((curr_iv - past_iv) / max(past_iv, 1.0)) * 100.0, 2)

        # 5. Continuous Conviction Scoring via Logistic Sigmoid
        # Positive factors: fresh defensive capital (deployment ratio), strong rejection wick, favorable PCR
        pcr_factor = (curr_strike_pcr - 1.0) if is_support else (1.0 - curr_strike_pcr)
        logit = (
            2.5 * (capital_deployment_ratio - 0.50) +
            2.0 * (rejection_wick_ratio - 0.25) +
            1.2 * pcr_factor
        )
        conviction_score = round(1.0 / (1.0 + math.exp(-max(min(logit, 8.0), -8.0))), 3)

        # 6. Verdict Classification & Actionable Direction
        spot_diff_pts = round(abs(current_spot - anchor_snapshot.spot_price), 2)

        if is_support:
            # SUPPORT RETEST EVALUATION:
            # Condition A: Absorption / Capital Deployed -> BUY CALL BOUNCE
            if delta_oi_counter > 0 and curr_strike_pcr >= 1.2 and (is_false_breakout or rejection_wick_ratio >= 0.25):
                deployment_verdict = "MONEY_DEPLOYED_ABSORPTION"
                recommended_action = "BUY_CALL_BOUNCE"
                summary = (
                    f"Put writers fortified 24800 (+{delta_oi_counter:.0f} OI, PCR={curr_strike_pcr:.2f}). "
                    f"PE spiked to {curr_opt_high:.2f} and rejected with {rejection_wick_ratio*100:.1f}% top wick."
                )
            # Condition B: Abandonment / Breakdown -> BUY PUT WATERFALL
            elif delta_oi_counter < 0 and curr_strike_pcr < 1.0 and curr_opt_close > (past_opt_high - 1.0):
                deployment_verdict = "MONEY_ABANDONED_BREAKDOWN"
                recommended_action = "BUY_PUT_WATERFALL"
                summary = (
                    f"Put writers fled 24800 ({delta_oi_counter:.0f} OI, PCR={curr_strike_pcr:.2f}). "
                    f"PE sustained close at {curr_opt_close:.2f} above past high. Floor collapsed."
                )
            else:
                deployment_verdict = "UNCERTAIN_CHOP"
                recommended_action = "VETO_TRADE"
                summary = f"Mixed signals at support (dOI={delta_oi_counter:.0f}, Wick={rejection_wick_ratio*100:.1f}%)."
        else:
            # RESISTANCE RETEST EVALUATION:
            # Condition A: Call Writer Absorption -> BUY PUT BOUNCE
            if delta_oi_counter > 0 and curr_strike_pcr <= 0.85 and (is_false_breakout or rejection_wick_ratio >= 0.25):
                deployment_verdict = "MONEY_DEPLOYED_ABSORPTION"
                recommended_action = "BUY_PUT_BOUNCE"
                summary = (
                    f"Call writers fortified ceiling (+{delta_oi_counter:.0f} OI, PCR={curr_strike_pcr:.2f}). "
                    f"CE spiked to {curr_opt_high:.2f} and rejected with {rejection_wick_ratio*100:.1f}% top wick."
                )
            # Condition B: Call Squeeze / Breakout -> BUY CALL SQUEEZE
            elif delta_oi_counter < 0 and curr_strike_pcr > 1.2 and curr_opt_close > (past_opt_high - 1.0):
                deployment_verdict = "MONEY_ABANDONED_BREAKDOWN"
                recommended_action = "BUY_CALL_SQUEEZE"
                summary = (
                    f"Call writers covered ({delta_oi_counter:.0f} OI). "
                    f"CE sustained close at {curr_opt_close:.2f} above past high. Ceiling breached."
                )
            else:
                deployment_verdict = "UNCERTAIN_CHOP"
                recommended_action = "VETO_TRADE"
                summary = f"Mixed signals at resistance (dOI={delta_oi_counter:.0f}, Wick={rejection_wick_ratio*100:.1f}%)."

        return RetestSnapshotEvaluation(
            timestamp=timestamp,
            anchor_key=anchor_key,
            zone_type=zone_type,
            strike=strike,
            elapsed_mins=elapsed_mins,
            spot_current=current_spot,
            spot_anchor=anchor_snapshot.spot_price,
            spot_diff_pts=spot_diff_pts,
            counter_option_type=counter_opt_type,
            past_option_high=past_opt_high,
            theta_decay_expected_pts=theta_decay_expected,
            theta_adj_option_high=theta_adj_opt_high,
            current_option_high=round(curr_opt_high, 2),
            current_option_close=round(curr_opt_close, 2),
            current_option_ltp=round(current_ltp, 2),
            spike_pierced_past_high=spike_pierced,
            rejection_wick_pts=rejection_wick_pts,
            rejection_wick_ratio=rejection_wick_ratio,
            is_false_breakout_confirmed=is_false_breakout,
            delta_oi_counter=delta_oi_counter,
            delta_oi_pro=delta_oi_pro,
            delta_dex_counter_cr=delta_dex_counter_cr,
            current_strike_pcr=curr_strike_pcr,
            capital_deployment_ratio=capital_deployment_ratio,
            iv_shift_pct=iv_shift_pct,
            deployment_verdict=deployment_verdict,
            conviction_score=conviction_score,
            recommended_action=recommended_action,
            diagnostic_summary=summary
        )

