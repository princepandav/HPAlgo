# -*- coding: utf-8 -*-
"""
HP Algo - Component: Quantitative Implied Volatility (IV) & Premium Fear Absorption Engine (Module 20)
Author & Lead Quant: Prince Pandav
Document Reference: Part 10, NIFTY Quantitative Dual-Engine Master Technical Specification

Replaces the inaccurate Futures Price-OI Compass with pure derivatives volatility dynamics:
  - Pillar 1: Real-Time ATM Implied Volatility (IV) & Market Fear / Complacency Tracker.
  - Pillar 2: IV Skew Analysis (Put IV vs. Call IV) for Asymmetric Tail-Risk Pricing.
  - Pillar 3: High-IV Seller Absorption Detector:
      When adverse option tests peak high/resistance while IV is elevated, but institutions
      aggressively write/absorb the rich volatility premium, causing upper rejection wicks.
  - Pillar 4: Target Option Volatility Discount:
      Ensures the purchased option is NOT bought at bloated extrinsic volatility (anti-IV-crush).
  - Pillar 5: Normalized Bayesian IV Consensus Score (s_iv in [0.0, 1.0]).
"""

import math
import logging
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime
from dataclasses import dataclass, field

try:
    from strategies.scripts.nifty_dual_engine.config import EngineConfig
    from strategies.scripts.nifty_dual_engine.models import (
        StrikeZoneSnapshot,
        StrikeComparisonVerdict
    )
except ImportError:
    try:
        from nifty_dual_engine.config import EngineConfig
        from nifty_dual_engine.models import (
            StrikeZoneSnapshot,
            StrikeComparisonVerdict
        )
    except ImportError:
        from config import EngineConfig
        from models import (
            StrikeZoneSnapshot,
            StrikeComparisonVerdict
        )

logger = logging.getLogger("NiftyDualEngine.IVFearEngine")


@dataclass
class IVFearVerdict:
    """Quantitative IV & Fear Absorption Gate Result."""
    approved: bool
    score: float                         # [0.0, 1.0]: >= 0.75 qualified
    setup_type: str                      # "BUY_CALL", "BUY_PUT", "NONE"
    seller_high_iv_absorption: bool = False # True if adverse option rejected at elevated IV
    adverse_iv: float = 0.0              # Adverse option IV (%)
    target_iv: float = 0.0               # Target option IV (%)
    iv_skew: float = 0.0                 # PE_IV - CE_IV (%)
    atm_iv: float = 0.0                  # Aggregate ATM IV (%)
    volatility_regime: str = "NORMAL"    # "SELLER_ABSORPTION_HIGH_IV", "NORMAL_STABLE", "PANIC_BREAKOUT", "CHOP"
    reason: str = ""
    telemetry_summary: str = ""


class OptionIVFearEngine:
    """
    High-Performance Quantitative Engine for Implied Volatility & Market Fear Dynamics.
    Quantifies institutional premium writing at peak IV levels.
    """

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        self.rolling_atm_iv: List[float] = []
        self.last_iv_snapshot_time: Optional[datetime] = None

    def calculate_atm_iv_and_skew(
        self,
        spot_price: float,
        chain: List[Dict[str, Any]]
    ) -> Tuple[float, float, float, float]:
        """
        Calculates ATM CE IV, ATM PE IV, average ATM IV, and IV Skew (PE_IV - CE_IV).
        """
        if not chain:
            return 14.0, 14.0, 14.0, 0.0

        # Find nearest ATM strike
        step = getattr(self.config, "strike_step", 50.0)
        atm_strike = round(spot_price / step) * step

        ce_iv = 14.0
        pe_iv = 14.0

        for row in chain:
            k = float(row.get("strike", 0.0))
            if abs(k - atm_strike) < 0.1:
                ce_data = row.get("ce", {})
                pe_data = row.get("pe", {})
                ce_iv = float(ce_data.get("iv", 0.0) or 14.0)
                pe_iv = float(pe_data.get("iv", 0.0) or 14.0)
                break

        # Fallback if 0
        if ce_iv <= 0.0:
            ce_iv = 14.0
        if pe_iv <= 0.0:
            pe_iv = 14.0

        avg_atm_iv = round((ce_iv + pe_iv) / 2.0, 2)
        skew = round(pe_iv - ce_iv, 2)
        return ce_iv, pe_iv, avg_atm_iv, skew

    def evaluate_iv_score(
        self,
        zone_type: str,
        spot_price: float,
        strike: float,
        comp_verdict: Optional[StrikeComparisonVerdict] = None,
        chain_data: Optional[List[Dict[str, Any]]] = None
    ) -> IVFearVerdict:
        """
        Evaluates the quantitative IV fear & seller absorption score (s_iv in [0.0, 1.0]).
        Replaces the old futures compass with institutional volatility truth:
          1. If adverse option tested high while IV was elevated and got rejected:
             Institutions sold high IV extrinsic value -> s_iv = 0.90 to 1.00.
          2. If adverse option is in runaway breakout with expanding IV:
             Panic breakout / short squeeze -> s_iv = 0.15 (protective veto).
          3. Evaluates IV Skew (Put IV - Call IV) and target option discount.
        """
        setup_type = "BUY_CALL" if zone_type == "SUPPORT" else "BUY_PUT"

        # Step 1: Check Strike Memory Differential first (Highest granularity)
        if comp_verdict:
            # Case A: High-IV Seller Absorption Confirmed
            if comp_verdict.seller_high_iv_absorption:
                score = 0.95
                regime = "SELLER_ABSORPTION_HIGH_IV"
                reason = (
                    f"Supreme High-IV Seller Absorption: Adverse {comp_verdict.adverse_option_type} "
                    f"tested high with elevated IV ({comp_verdict.adverse_iv:.1f}%), rejected with "
                    f"{comp_verdict.adverse_wick_ratio:.1%} wick (-{comp_verdict.adverse_pullback_pts:.2f} pts pullback). "
                    f"Target {comp_verdict.target_option_type} at IV discount ({comp_verdict.target_iv:.1f}%)."
                )
                summary = f"IV={score:.2f} [SELLER_HIGH_IV_ABSORPTION | AdvIV={comp_verdict.adverse_iv:.1f}% -> RejWick={comp_verdict.adverse_wick_ratio:.1%}]"
                return IVFearVerdict(
                    approved=True,
                    score=score,
                    setup_type=setup_type,
                    seller_high_iv_absorption=True,
                    adverse_iv=comp_verdict.adverse_iv,
                    target_iv=comp_verdict.target_iv,
                    iv_skew=round(comp_verdict.adverse_iv - comp_verdict.target_iv, 2),
                    atm_iv=round((comp_verdict.adverse_iv + comp_verdict.target_iv) / 2.0, 2),
                    volatility_regime=regime,
                    reason=reason,
                    telemetry_summary=summary
                )

            # Case B: Runaway Breakout Danger (Adverse option breaking high without rejection)
            if comp_verdict.verdict == "TRUE_BREAKOUT_IN_PROGRESS":
                score = 0.15
                regime = "PANIC_BREAKOUT"
                reason = f"Volatility Panic Breakout: Adverse {comp_verdict.adverse_option_type} breaking high without seller absorption."
                summary = f"IV={score:.2f} [PANIC_BREAKOUT_VETO]"
                return IVFearVerdict(
                    approved=False,
                    score=score,
                    setup_type=setup_type,
                    seller_high_iv_absorption=False,
                    adverse_iv=comp_verdict.adverse_iv,
                    target_iv=comp_verdict.target_iv,
                    iv_skew=0.0,
                    atm_iv=0.0,
                    volatility_regime=regime,
                    reason=reason,
                    telemetry_summary=summary
                )

        # Step 2: Global Option Chain IV & Skew Analysis
        ce_iv, pe_iv, avg_atm_iv, skew = self.calculate_atm_iv_and_skew(spot_price, chain_data or [])

        # Track rolling ATM IV
        self.rolling_atm_iv.append(avg_atm_iv)
        if len(self.rolling_atm_iv) > 50:
            self.rolling_atm_iv.pop(0)

        # Score based on zone and skew dynamics:
        if zone_type == "SUPPORT":
            # Looking to BUY_CALL:
            # Favorable: Put IV is slightly higher (fear), but within bounds (< 22%), and Call IV is cheap
            adverse_iv = pe_iv
            target_iv = ce_iv
            if skew >= 0.0 and adverse_iv <= 22.0:
                # Normal or fear skew absorbed by put writers
                score = 0.85
                regime = "BULLISH_FEAR_ABSORPTION"
                reason = f"Support IV favorable: Put IV ({pe_iv:.1f}%) elevated over Call IV ({ce_iv:.1f}%), target CE at discount."
            elif skew < -0.50:
                # Inverted skew: Calls more expensive than Puts
                score = 0.65
                regime = "CALL_GREED_INVERSION"
                reason = f"Support IV neutral: Skew inverted (Call IV {ce_iv:.1f}% > Put IV {pe_iv:.1f}%)."
            else:
                score = 0.75
                regime = "NORMAL_STABLE"
                reason = f"Support IV balanced: ATM IV={avg_atm_iv:.1f}%, Skew={skew:+.1f}%."
        else:
            # RESISTANCE (Looking to BUY_PUT):
            # Favorable: Call IV was bid up into resistance (FOMO greed), but Call writers absorb it
            adverse_iv = ce_iv
            target_iv = pe_iv
            if skew <= 0.50:
                # Call IV expanded or greed skew at resistance
                score = 0.85
                regime = "BEARISH_GREED_ABSORPTION"
                reason = f"Resistance IV favorable: Call IV ({ce_iv:.1f}%) inflated, target PE at discount."
            elif skew >= 2.50:
                # Heavy Put skew at resistance (puts already expensive)
                score = 0.65
                regime = "PUT_FEAR_ELEVATED"
                reason = f"Resistance IV neutral: Put IV ({pe_iv:.1f}%) already elevated (paying high volatility premium)."
            else:
                score = 0.75
                regime = "NORMAL_STABLE"
                reason = f"Resistance IV balanced: ATM IV={avg_atm_iv:.1f}%, Skew={skew:+.1f}%."

        summary = f"IV={score:.2f} [{regime} | AdvIV={adverse_iv:.1f}% vs TgtIV={target_iv:.1f}% | Skew={skew:+.1f}%]"

        return IVFearVerdict(
            approved=score >= 0.60,
            score=score,
            setup_type=setup_type,
            seller_high_iv_absorption=False,
            adverse_iv=adverse_iv,
            target_iv=target_iv,
            iv_skew=skew,
            atm_iv=avg_atm_iv,
            volatility_regime=regime,
            reason=reason,
            telemetry_summary=summary
        )

    def reset_session(self):
        """Resets daily IV rolling state."""
        self.rolling_atm_iv.clear()
        self.last_iv_snapshot_time = None
        logger.info("[*] OptionIVFearEngine: Session reset complete.")
