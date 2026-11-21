# -*- coding: utf-8 -*-
"""
HP Algo - Test Suite: Multi-Day Spot & Option Swing Matching, Fake Trap Filter, and OI Timeline Engine
Author & Lead Quant: Prince Pandav
"""

import sys
import os
from datetime import datetime, timedelta

# Ensure local strategy directory is on path
current_dir = os.path.dirname(os.path.abspath(__file__))
if current_dir not in sys.path:
    sys.path.insert(0, current_dir)

from config import EngineConfig
from models import PastAnchor, StrikeProfile, StrikeMatrixSnapshot, MultiDayStrikeExtreme, OITimelineEvent
from sweep_engine import RetestSweepEngine
from strike_matrix_engine import StrikeMatrixEngine


def run_tests():
    print("=" * 75)
    print("HP ALGO: MULTI-DAY SWINGS, FAKE TRAP FILTER & OI TIMELINE TEST SUITE")
    print("=" * 75)

    config = EngineConfig()
    sweep_engine = RetestSweepEngine(config=config)
    matrix_engine = StrikeMatrixEngine(config=config)

    # --------------------------------------------------------------------------
    # TEST 1: Multi-Day Historical Swing Discovery & Strike Extremes
    # --------------------------------------------------------------------------
    print("\n--- TEST 1: Multi-Day Historical Swing Discovery & Strike Extremes ---")
    sweep_engine.reset_session()
    base_time = datetime(2026, 11, 18, 10, 0, 0)
    
    # Mock Option Chain at 25000
    chain_25000 = [
        {
            "strike": 25000.0,
            "ce": {"ltp": 95.0, "high": 110.0, "low": 85.0, "oi": 80000.0},
            "pe": {"ltp": 135.0, "high": 165.0, "low": 120.0, "oi": 150000.0}
        }
    ]

    # Feed 3 bars simulating a multi-day swing low (support) formed 2 days ago at 25000
    t1 = base_time
    t2 = base_time + timedelta(minutes=3)
    t3 = base_time + timedelta(minutes=6)

    # Bar 1: Spot 25020 -> 25040 -> 25010 -> 25030
    sweep_engine.update_3m_anchor_scan(t1, 25020.0, 25040.0, 25010.0, 25030.0, chain_25000)
    # Bar 2 (Pivot Low): Spot 25020 -> 25025 -> 24985.0 (Lowest) -> 24995.0
    sweep_engine.update_3m_anchor_scan(t2, 25020.0, 25025.0, 24985.0, 24995.0, chain_25000)
    # Bar 3: Spot 24995 -> 25035 -> 24990 -> 25030.0
    now_time = datetime(2026, 11, 20, 10, 0, 0)
    anchor = sweep_engine.update_3m_anchor_scan(t3, 24995.0, 25035.0, 24990.0, 25030.0, chain_25000)

    assert anchor is not None, "Failed to discover confirmed swing pivot"
    assert anchor.zone_type == "SUPPORT", f"Expected SUPPORT, got {anchor.zone_type}"
    assert anchor.strike == 25000.0, f"Expected round strike 25000, got {anchor.strike}"
    assert anchor.s_past == 24985.0, f"Expected swing low 24985.0, got {anchor.s_past}"
    assert anchor.pe_past_high == 165.0, f"Expected PE peak 165.0, got {anchor.pe_past_high}"

    # Check multi-day strike extremes
    assert 25000.0 in sweep_engine.strike_extremes, "Expected 25000 in strike_extremes"
    ext = sweep_engine.strike_extremes[25000.0]
    assert ext.lowest_spot == 24985.0, f"Expected lowest spot 24985.0, got {ext.lowest_spot}"
    assert ext.pe_high_at_lowest == 165.0, f"Expected PE high 165.0 at lowest spot, got {ext.pe_high_at_lowest}"
    print(f"  [PASS] Test 1: Multi-Day Swing Low captured at 24985.0 | Strike=25000 | PE High={ext.pe_high_at_lowest:.2f}")

    # --------------------------------------------------------------------------
    # TEST 2: Contextual Fake Swing Trap Filter
    # --------------------------------------------------------------------------
    print("\n--- TEST 2: Contextual Fake Swing Trap Filter ---")
    # Build a mock StrikeMatrixSnapshot with 25000 as Fortress Support and 25500 as Fortress Resistance
    mock_matrix = StrikeMatrixSnapshot(
        timestamp=now_time,
        spot_price=25020.0,
        tactical_support_s1=25000.0,
        tactical_support_s2=24900.0,
        fortress_support=25000.0,
        tactical_resistance_r1=25500.0,
        tactical_resistance_r2=25600.0,
        fortress_resistance=25500.0,
        strikes={
            25000.0: StrikeProfile(strike=25000.0, pe_oi=200000, ce_oi=50000, role="BULLISH_DEFENSE_FLOOR", strike_pcr=4.0),
            25500.0: StrikeProfile(strike=25500.0, pe_oi=30000, ce_oi=250000, role="RESISTANCE_CEILING", strike_pcr=0.12)
        }
    )

    # Case 2A: Minor Resistance swing formed at 25020 (Inside Support Zone) -> Must be flagged FAKE!
    fake_res_anchor = PastAnchor(
        strike=25000.0,
        zone_type="RESISTANCE",
        tier="TIER_1_FORTRESS",
        s_past=25020.0,
        p_past_high=50.0,
        p_past_low=40.0,
        t_past=t2,
        active=True
    )
    is_fake, trap_reason = sweep_engine.evaluate_fake_swing_trap(fake_res_anchor, mock_matrix)
    assert is_fake is True, "Failed to flag fake resistance inside support zone"
    assert fake_res_anchor.trap_type == "FAKE_RESISTANCE_IN_SUPPORT", f"Unexpected trap type: {fake_res_anchor.trap_type}"
    print(f"  [PASS] 2A: Fake Resistance in Support successfully trapped: {trap_reason}")

    # Case 2B: Authentic Support swing at 25000 (Inside Support Zone) -> Must be AUTHENTIC!
    auth_sup_anchor = PastAnchor(
        strike=25000.0,
        zone_type="SUPPORT",
        tier="TIER_1_FORTRESS",
        s_past=24985.0,
        p_past_high=165.0,
        p_past_low=135.0,
        t_past=t2,
        active=True
    )
    is_fake_sup, auth_reason = sweep_engine.evaluate_fake_swing_trap(auth_sup_anchor, mock_matrix)
    assert is_fake_sup is False, "Authentic support anchor was falsely flagged as fake"
    print(f"  [PASS] 2B: Authentic Support Anchor verified: {auth_reason}")

    # Case 2C: Minor Support swing formed at 25510 (Inside Resistance Zone) -> Must be flagged FAKE!
    fake_sup_anchor = PastAnchor(
        strike=25500.0,
        zone_type="SUPPORT",
        tier="TIER_1_FORTRESS",
        s_past=25510.0,
        p_past_high=45.0,
        p_past_low=35.0,
        t_past=t2,
        active=True
    )
    is_fake_res, trap_res_reason = sweep_engine.evaluate_fake_swing_trap(fake_sup_anchor, mock_matrix)
    assert is_fake_res is True, "Failed to flag fake support inside resistance zone"
    assert fake_sup_anchor.trap_type == "FAKE_SUPPORT_IN_RESISTANCE", f"Unexpected trap type: {fake_sup_anchor.trap_type}"
    print(f"  [PASS] 2C: Fake Support in Resistance successfully trapped: {trap_res_reason}")

    # --------------------------------------------------------------------------
    # TEST 3: Continuous Strike Matrix OI Flow Timeline Ledger
    # --------------------------------------------------------------------------
    print("\n--- TEST 3: Continuous Strike Matrix OI Flow Timeline Ledger ---")
    matrix_engine.reset_session()
    
    # Snapshot 1: Opening baselines (09:15)
    chain_t1 = [
        {
            "strike": 25000.0,
            "ce": {"ltp": 120.0, "oi": 50000.0},
            "pe": {"ltp": 90.0, "oi": 80000.0}
        },
        {
            "strike": 25300.0,
            "ce": {"ltp": 40.0, "oi": 60000.0},
            "pe": {"ltp": 180.0, "oi": 40000.0}
        }
    ]
    matrix_engine.evaluate_chain(datetime(2026, 11, 20, 9, 15), 25100.0, chain_t1)

    # Snapshot 2: 09:45 - Aggressive Put writing at 25000 (+60k PE OI, PE price drops to 75)
    #                   Put unwinding / breakdown at 25300 (-15k PE OI, PE price surges to 220)
    chain_t2 = [
        {
            "strike": 25000.0,
            "ce": {"ltp": 135.0, "oi": 52000.0},
            "pe": {"ltp": 75.0, "oi": 140000.0}  # +60k PE writing
        },
        {
            "strike": 25300.0,
            "ce": {"ltp": 30.0, "oi": 65000.0},
            "pe": {"ltp": 220.0, "oi": 25000.0}  # -15k PE unwinding
        }
    ]
    snap2 = matrix_engine.evaluate_chain(datetime(2026, 11, 20, 9, 45), 25150.0, chain_t2)
    assert len(snap2.timeline_events) > 0, "No timeline events generated"
    
    intent_25000 = matrix_engine.get_strike_oi_intent(25000.0)
    assert intent_25000["classification"] == "AGGRESSIVE_PUT_WRITING", f"Expected AGGRESSIVE_PUT_WRITING, got {intent_25000['classification']}"
    assert intent_25000["pe_delta_oi"] == 60000.0, f"Expected +60,000 PE ΔOI, got {intent_25000['pe_delta_oi']}"
    print(f"  [PASS] 3A: 25000 Strike Intent = {intent_25000['classification']} (ΔPE_OI=+{intent_25000['pe_delta_oi']:,.0f})")

    intent_25300 = matrix_engine.get_strike_oi_intent(25300.0)
    assert intent_25300["classification"] == "PUT_UNWINDING_BREAKDOWN", f"Expected PUT_UNWINDING_BREAKDOWN, got {intent_25300['classification']}"
    assert intent_25300["pe_delta_oi"] == -15000.0, f"Expected -15,000 PE ΔOI, got {intent_25300['pe_delta_oi']}"
    print(f"  [PASS] 3B: 25300 Strike Intent = {intent_25300['classification']} (ΔPE_OI={intent_25300['pe_delta_oi']:,.0f})")

    # --------------------------------------------------------------------------
    # TEST 4: Option Price Matching with Multi-Day Strike Extreme
    # --------------------------------------------------------------------------
    print("\n--- TEST 4: Option Price Matching with Multi-Day Strike Extreme ---")
    # At 25000 Support, benchmark PE high is 165.00
    # Case 4A: Current PE only reached 150.00 (Benchmark not tested) -> Awaiting Match
    bar_untested = {"open": 142.0, "high": 150.0, "low": 140.0, "close": 144.0}
    verdict_untested = matrix_engine.verify_1m_option_high_rejection(
        strike=25000.0,
        zone_type="SUPPORT",
        opt_1m_bar=bar_untested,
        past_high_benchmark=165.0
    )
    assert verdict_untested.verdict == "HIGH_NOT_TESTED", f"Expected HIGH_NOT_TESTED, got {verdict_untested.verdict}"
    print(f"  [PASS] 4A: Adverse option not at benchmark price -> Successfully paused: {verdict_untested.verdict}")

    # Case 4B: Current PE reached 166.00 and was heavily rejected down to 142.00 (Pullback=24 pts, Wick=92%) -> Confirmed Reversal!
    bar_reversal = {"open": 145.0, "high": 166.0, "low": 140.0, "close": 142.0}
    verdict_reversal = matrix_engine.verify_1m_option_high_rejection(
        strike=25000.0,
        zone_type="SUPPORT",
        opt_1m_bar=bar_reversal,
        past_high_benchmark=165.0
    )
    assert verdict_reversal.verdict == "CONFIRMED_ABSORPTION_REVERSAL", f"Expected CONFIRMED_ABSORPTION_REVERSAL, got {verdict_reversal.verdict}"
    assert verdict_reversal.verified is True, "Expected verified to be True"
    print(f"  [PASS] 4B: Adverse option tested past benchmark with seller rejection -> {verdict_reversal.verdict}")

    print("\n" + "=" * 75)
    print("ALL 4 ADVANCED ARCHITECTURE TESTS PASSED WITH 100% PRECISION!")
    print("=" * 75)


if __name__ == "__main__":
    run_tests()
