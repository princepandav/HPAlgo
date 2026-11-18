# -*- coding: utf-8 -*-
"""
Verification Suite for Module 20: Quantitative Implied Volatility (IV) & Premium Fear Absorption Engine
HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE (VERSION 3.6)
Lead Quant: Prince Pandav
"""

import sys
import os
from datetime import datetime, timedelta

# Ensure project root is in python path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.models import (
    StrikeZoneSnapshot,
    StrikeComparisonVerdict,
    StrikeMatrixSnapshot,
    InstitutionalConsensusVerdict,
    TradeSignal
)
from strategies.scripts.nifty_dual_engine.iv_fear_engine import OptionIVFearEngine, IVFearVerdict
from strategies.scripts.nifty_dual_engine.strike_memory_engine import StrikeMemoryEngine
from strategies.scripts.nifty_dual_engine.runner import NiftyDualEngineRunner


def test_iv_fear_engine_skew_and_atm():
    print("\n--- TEST 1: ATM IV & Skew Calculation ---")
    cfg = EngineConfig()
    engine = OptionIVFearEngine(config=cfg)

    mock_chain = [
        {
            "strike": 25200.0,
            "ce": {"ltp": 90.0, "iv": 13.8},
            "pe": {"ltp": 85.0, "iv": 15.6}
        },
        {
            "strike": 25250.0,
            "ce": {"ltp": 60.0, "iv": 13.5},
            "pe": {"ltp": 110.0, "iv": 16.0}
        }
    ]

    ce_iv, pe_iv, avg_atm, skew = engine.calculate_atm_iv_and_skew(25200.0, mock_chain)
    assert ce_iv == 13.8
    assert pe_iv == 15.6
    assert avg_atm == 14.7
    assert skew == 1.8  # 15.6 - 13.8 = +1.8% put skew
    print(f"  [PASS] 1: Correctly computed ATM CE IV={ce_iv}%, PE IV={pe_iv}%, Avg ATM={avg_atm}%, Skew={skew:+,.1f}%.")


def test_high_iv_seller_absorption_detection():
    print("\n--- TEST 2: High-IV Seller Absorption Detection ---")
    cfg = EngineConfig()
    mem_engine = StrikeMemoryEngine(config=cfg)

    # Visit 1: Spot at 25204.0, Adverse PE high = 120.0 with PE IV = 15.0%
    t1 = datetime(2026, 11, 18, 9, 31)
    snap1 = mem_engine.capture_snapshot(
        strike=25200.0,
        timestamp=t1,
        spot_price=25204.0,
        ce_depth_quote={"ltp": 70.0, "high": 75.0, "low": 60.0, "open": 65.0, "close": 70.0, "iv": 13.2},
        pe_depth_quote={"ltp": 110.0, "high": 120.0, "low": 95.0, "open": 100.0, "close": 110.0, "iv": 15.0},
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4000000.0, "doi": 500000.0}
    )
    assert snap1.pe_iv == 15.0
    assert snap1.ce_iv == 13.2

    # Visit 2: Spot retests 25202.0. Adverse PE surges to 121.0 (tested past high 120.0).
    # Market fear causes PE IV to expand to 16.2% (> prior 15.0%).
    # BUT PE faces severe upper rejection wick (75%) and collapses to 109.0 (-12 pts pullback)!
    # Target CE is at 62.0 (near low 60.0) with cheap IV (13.0%).
    t2 = t1 + timedelta(minutes=4)
    snap2 = mem_engine.capture_snapshot(
        strike=25200.0,
        timestamp=t2,
        spot_price=25202.0,
        ce_depth_quote={"ltp": 62.0, "high": 65.0, "low": 60.0, "open": 61.0, "close": 62.0, "iv": 13.0},
        pe_depth_quote={"ltp": 109.0, "high": 121.0, "low": 108.0, "open": 112.0, "close": 109.0, "iv": 16.2},
        ce_oi_data={"oi": 1520000.0, "doi": 70000.0},
        pe_oi_data={"oi": 4500000.0, "doi": 1000000.0},
        force_snapshot=True
    )

    verdict = mem_engine.compare_strike_snapshots(snap2)
    assert verdict.seller_high_iv_absorption is True
    assert verdict.adverse_iv == 16.2
    assert verdict.target_iv == 13.0
    assert verdict.adverse_iv_shift == 1.2
    print(f"  [PASS] 2A: StrikeMemoryEngine detected seller_high_iv_absorption={verdict.seller_high_iv_absorption} (PE IV tested 16.2%, rejected with {verdict.adverse_wick_ratio:.1%} wick).")

    # Evaluate via OptionIVFearEngine
    iv_engine = OptionIVFearEngine(config=cfg)
    iv_res = iv_engine.evaluate_iv_score(
        zone_type="SUPPORT",
        spot_price=25202.0,
        strike=25200.0,
        comp_verdict=verdict
    )
    assert iv_res.approved is True
    assert iv_res.score == 0.95
    assert iv_res.volatility_regime == "SELLER_ABSORPTION_HIGH_IV"
    print(f"  [PASS] 2B: OptionIVFearEngine scored {iv_res.score:.2f} under {iv_res.volatility_regime}!")


def test_panic_breakout_iv_veto():
    print("\n--- TEST 3: Volatility Panic Breakout Veto ---")
    cfg = EngineConfig()
    mem_engine = StrikeMemoryEngine(config=cfg)

    t1 = datetime(2026, 11, 18, 9, 31)
    mem_engine.capture_snapshot(
        strike=25200.0,
        timestamp=t1,
        spot_price=25204.0,
        ce_depth_quote={"ltp": 70.0, "high": 75.0, "low": 60.0, "iv": 13.5},
        pe_depth_quote={"ltp": 110.0, "high": 120.0, "low": 95.0, "iv": 15.0},
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4000000.0, "doi": 500000.0}
    )

    # Retest where adverse PE blows through high to 135.0 with zero wick (panic runaway crash)
    t2 = t1 + timedelta(minutes=3)
    snap2 = mem_engine.capture_snapshot(
        strike=25200.0,
        timestamp=t2,
        spot_price=25195.0,
        ce_depth_quote={"ltp": 45.0, "high": 50.0, "low": 42.0, "iv": 13.0},
        pe_depth_quote={"ltp": 134.5, "high": 135.0, "low": 115.0, "open": 118.0, "close": 134.5, "iv": 18.5},
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4050000.0, "doi": 550000.0},
        force_snapshot=True
    )
    verdict = mem_engine.compare_strike_snapshots(snap2)
    assert verdict.verdict == "TRUE_BREAKOUT_IN_PROGRESS"

    iv_engine = OptionIVFearEngine(config=cfg)
    iv_res = iv_engine.evaluate_iv_score(
        zone_type="SUPPORT",
        spot_price=25195.0,
        strike=25200.0,
        comp_verdict=verdict
    )
    assert iv_res.approved is False
    assert iv_res.score == 0.15
    assert iv_res.volatility_regime == "PANIC_BREAKOUT"
    print(f"  [PASS] 3: Panic Breakout correctly assigned low score ({iv_res.score:.2f}) and blocked counter-trade.")


def test_consensus_reconstruction_and_weights():
    print("\n--- TEST 4: Consensus Score Rebalancing & Zero Futures Dependence ---")
    cfg = EngineConfig(
        enable_unified_consensus_gate=True,
        consensus_qualification_threshold=0.75,
        high_conviction_consensus_threshold=0.80,
        consensus_dex_weight=0.30,
        consensus_iv_weight=0.25,
        consensus_cluster_weight=0.25,
        consensus_thesis_weight=0.20
    )
    runner = NiftyDualEngineRunner(config=cfg)
    runner.weekly_expiry = "19NOV26"
    runner.session_lifecycle.is_thesis_locked = True
    runner.session_lifecycle.thesis = None  # Neutral -> s_thesis = 0.80
    runner.latest_cluster_metrics = {"cluster_pcr": 1.65}  # Strong Put writing -> s_cluster = 1.0

    # Even if futures shows SHORT_BUILDUP (which previously gave s_fut=0.10 and hard vetoed Calls),
    # the new architecture must NOT use s_fut or hard veto!
    runner.futures_engine.futures_history = [{
        "regime": "SHORT_BUILDUP",
        "absorption_flag": "NONE",
        "volume": 70000.0
    }]

    # Populate Macro DEX
    class MockMacroDEX:
        net_writer_dex_cr = 2500.0
        dex_zscore = 0.85
        active_delta_injection_cr = 200.0
        absorption_regime = "BULLISH_ABSORPTION"
        macro_directional_bias = "BULLISH"
        absorption_elasticity = 0.01
        fortress_support_strike = 25200.0
        fortress_resistance_strike = 25500.0
        strikes = {}
    runner.latest_macro_dex = MockMacroDEX()

    # Pass comp_verdict with seller_high_iv_absorption
    mock_comp = StrikeComparisonVerdict(
        strike=25200.0,
        timestamp=datetime.now(),
        adverse_option_type="PE",
        adverse_tested_high=True,
        adverse_wick_ratio=0.70,
        adverse_pullback_pts=12.0,
        adverse_rejected=True,
        adverse_iv=16.5,
        target_iv=13.0,
        seller_high_iv_absorption=True,
        verdict="CONFIRMED_BULLISH_ABSORPTION",
        approved=True
    )

    consensus = runner.evaluate_institutional_consensus(
        zone_type="SUPPORT",
        spot_price=25202.0,
        strike=25200.0,
        comp_verdict=mock_comp
    )

    # Expected:
    # s_dex = 1.00 (BULLISH_ABSORPTION) -> 0.30 * 1.00 = 0.30
    # s_iv = 0.95 (High IV absorption) -> 0.25 * 0.95 = 0.2375
    # s_cluster = 1.00 (PCR 1.65) -> 0.25 * 1.00 = 0.25
    # s_thesis = 0.80 -> 0.20 * 0.80 = 0.16
    # Total Consensus = 0.30 + 0.2375 + 0.25 + 0.16 = 0.9475 (94.8%)
    assert consensus.approved is True
    assert consensus.conviction_tier == "HIGH_CONVICTION"
    assert consensus.consensus_score >= 0.85
    assert consensus.futures_score == 0.0  # Zero futures dependence
    assert "DEX" in consensus.telemetry_summary
    assert "IV" in consensus.telemetry_summary
    print(f"  [PASS] 4: Consensus successfully evaluated without Futures Compass: {consensus.telemetry_summary}")


if __name__ == "__main__":
    test_iv_fear_engine_skew_and_atm()
    test_high_iv_seller_absorption_detection()
    test_panic_breakout_iv_veto()
    test_consensus_reconstruction_and_weights()
    print("\n" + "=" * 75)
    print("ALL MODULE 20 IV & FEAR ABSORPTION TESTS PASSED (100% SUCCESS)!")
    print("=" * 75)
