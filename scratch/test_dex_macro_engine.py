# -*- coding: utf-8 -*-
"""
HP Algo - Unit Tests for Macro DEX Structural Engine & Absorption Elasticity
Tests Pillars 1-4, Greeks calculation, Active vs Passive decomposition, and Divergence Radar.
"""

import sys
import os
from datetime import datetime, timedelta

# Ensure workspace root and strategy scripts are on path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../strategies/scripts/nifty_dual_engine")))

from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.dex_macro_engine import (
    MacroDEXEngine,
    MacroDEXSnapshot,
    StrikeMacroDEX,
    WelfordOnlineStats
)


def create_synthetic_chain(spot: float, base_ce_oi: float = 2000000.0, base_pe_oi: float = 2000000.0):
    """Generates synthetic option chain around spot with strikes in step of 50."""
    strikes = [spot - 200, spot - 150, spot - 100, spot - 50, spot, spot + 50, spot + 100, spot + 150, spot + 200]
    chain = []
    for k in strikes:
        # Distance from ATM
        dist = k - spot
        chain.append({
            "strike": k,
            "ce": {
                "oi": base_ce_oi if dist >= 0 else base_ce_oi * 0.5,
                "ltp": max(10.0, 150.0 - dist * 0.5),
                "iv": 14.0
            },
            "pe": {
                "oi": base_pe_oi if dist <= 0 else base_pe_oi * 0.5,
                "ltp": max(10.0, 150.0 + dist * 0.5),
                "iv": 14.0
            }
        })
    return chain


def test_analytical_greeks():
    print("[*] Testing Analytical Black-76 Greeks...")
    config = EngineConfig()
    engine = MacroDEXEngine(config)
    spot = 25000.0
    strike = 25000.0
    iv = 14.0
    dte = 4.0

    ce_delta, pe_delta, gamma, theta = engine.calculate_greeks(spot, strike, iv, dte)
    
    # Delta boundary checks
    assert 0.45 < ce_delta < 0.55, f"ATM CE Delta expected ~0.50, got {ce_delta}"
    assert -0.55 < pe_delta < -0.45, f"ATM PE Delta expected ~ -0.50, got {pe_delta}"
    assert gamma > 0.0, f"Gamma must be positive, got {gamma}"
    assert theta > 0.0, f"Theta must be positive, got {theta}"
    
    # Put-Call parity delta relation
    diff = abs(ce_delta - pe_delta - 1.0)
    assert diff < 0.05, f"Put-Call Parity violated: CE_Delta - PE_Delta = {ce_delta - pe_delta}, expected ~1.0"
    print("    [+] Analytical Greeks passed.")


def test_pillar_1_baseline_capital_map():
    print("[*] Testing Pillar 1: Baseline Capital Map & Fortress Levels...")
    config = EngineConfig()
    engine = MacroDEXEngine(config)
    spot = 25000.0
    now = datetime(2026, 11, 15, 9, 18, 0)
    chain = create_synthetic_chain(spot)

    # Make strike 24800 have extra Put OI, 25200 have extra Call OI
    for item in chain:
        if item["strike"] == 24800.0:
            item["pe"]["oi"] = 6000000.0
        if item["strike"] == 25200.0:
            item["ce"]["oi"] = 6000000.0

    snap = engine.update_3m_snapshot(now, spot, chain, dte_days=4.0)

    assert snap.total_call_dex_cr > 100.0, f"Total Call DEX too low: {snap.total_call_dex_cr}"
    assert snap.total_put_dex_cr > 100.0, f"Total Put DEX too low: {snap.total_put_dex_cr}"
    assert snap.fortress_support_strike == 24800.0 or snap.fortress_support_strike <= spot, (
        f"Unexpected Fortress Support strike: {snap.fortress_support_strike}"
    )
    assert snap.fortress_resistance_strike >= spot, (
        f"Unexpected Fortress Resistance strike: {snap.fortress_resistance_strike}"
    )
    assert snap.delta_spot == 0.0, "Initial snapshot delta_spot must be 0"
    print(f"    [+] Fortress Support: {snap.fortress_support_strike} (Rs. {snap.fortress_support_dex_cr:,.1f} Cr)")
    print(f"    [+] Fortress Resistance: {snap.fortress_resistance_strike} (Rs. {snap.fortress_resistance_dex_cr:,.1f} Cr)")
    print(f"    [+] Net Writer DEX: Rs. {snap.net_writer_dex_cr:,.1f} Cr")
    print("    [+] Pillar 1 Baseline Capital Map passed.")


def test_pillar_2_active_vs_passive_decomposition():
    print("[*] Testing Pillar 2: Active vs. Passive Delta Decomposition...")
    config = EngineConfig()
    engine = MacroDEXEngine(config)
    spot_1 = 25000.0
    t1 = datetime(2026, 11, 15, 9, 18, 0)
    chain_1 = create_synthetic_chain(spot_1)
    engine.update_3m_snapshot(t1, spot_1, chain_1, dte_days=4.0)

    # Subtest 2A: Spot moves +25 pts with ZERO OI change (Passive Gamma Drift Only)
    spot_2 = 25025.0
    t2 = t1 + timedelta(minutes=3)
    chain_2 = create_synthetic_chain(spot_1) # Same OI as chain_1
    snap_2 = engine.update_3m_snapshot(t2, spot_2, chain_2, dte_days=4.0)

    # Active injection must be exactly 0.0 because dOI = 0
    assert abs(snap_2.active_delta_injection_cr) < 0.01, (
        f"Active injection should be 0 on pure price move without OI change, got {snap_2.active_delta_injection_cr}"
    )
    print(f"    [+] Passive Move verified: Active Flow = Rs. {snap_2.active_delta_injection_cr} Cr | Active % = {snap_2.active_flow_percentage}%")

    # Subtest 2B: Spot drops -10 pts with Massive Put Writing (+1,000,000 PE OI at 24900, 24950, 25000)
    spot_3 = 25015.0
    t3 = t2 + timedelta(minutes=3)
    chain_3 = create_synthetic_chain(spot_1)
    for item in chain_3:
        if item["strike"] in [24900.0, 24950.0, 25000.0]:
            item["pe"]["oi"] += 1000000.0 # Heavy active injection

    snap_3 = engine.update_3m_snapshot(t3, spot_3, chain_3, dte_days=4.0)
    assert snap_3.active_delta_injection_cr > 200.0, (
        f"Active injection should be strongly positive, got {snap_3.active_delta_injection_cr}"
    )
    print(f"    [+] Active Injection verified: Rs. {snap_3.active_delta_injection_cr:,.1f} Cr Put writing")
    print("    [+] Pillar 2 Active vs Passive Decomposition passed.")


def test_pillar_3_absorption_elasticity_and_regimes():
    print("[*] Testing Pillar 3: Absorption Elasticity and Regimes...")
    config = EngineConfig()
    engine = MacroDEXEngine(config)
    spot_base = 25000.0
    t0 = datetime(2026, 11, 15, 9, 18, 0)
    chain_base = create_synthetic_chain(spot_base)
    engine.update_3m_snapshot(t0, spot_base, chain_base)

    # 1. Test BULLISH ABSORPTION: Spot drops -15 pts, but Put writers inject > +300 Cr
    spot_drop = spot_base - 15.0
    t1 = t0 + timedelta(minutes=3)
    chain_drop = create_synthetic_chain(spot_base)
    for item in chain_drop:
        if item["strike"] in [24850.0, 24900.0, 24950.0]:
            item["pe"]["oi"] += 1500000.0 # Massive Put defense
    
    snap_bullish_abs = engine.update_3m_snapshot(t1, spot_drop, chain_drop)
    print(f"    [+] Bullish Absorption Regime: {snap_bullish_abs.absorption_regime} (E_Abs={snap_bullish_abs.absorption_elasticity:+.1f})")
    assert snap_bullish_abs.absorption_regime == "BULLISH_ABSORPTION", (
        f"Expected BULLISH_ABSORPTION, got {snap_bullish_abs.absorption_regime}"
    )
    assert snap_bullish_abs.absorption_elasticity < 0, "E_Abs must be negative in absorption (dS < 0, dDEX > 0)"
    assert snap_bullish_abs.macro_directional_bias == "BULLISH"

    # 2. Test BEARISH ABSORPTION (Bull Trap): Spot rallies +20 pts, but Call writers dump > -300 Cr
    spot_rally = spot_drop + 20.0
    t2 = t1 + timedelta(minutes=3)
    chain_trap = [dict(x) for x in chain_drop]
    for item in chain_trap:
        if item["strike"] in [25000.0, 25050.0, 25100.0]:
            item["ce"]["oi"] += 1500000.0 # Heavy Call writing wall into rally
    
    snap_bearish_abs = engine.update_3m_snapshot(t2, spot_rally, chain_trap)
    print(f"    [+] Bearish Absorption Regime: {snap_bearish_abs.absorption_regime} (E_Abs={snap_bearish_abs.absorption_elasticity:+.1f})")
    assert snap_bearish_abs.absorption_regime == "BEARISH_ABSORPTION", (
        f"Expected BEARISH_ABSORPTION, got {snap_bearish_abs.absorption_regime}"
    )
    assert snap_bearish_abs.absorption_elasticity < 0, "E_Abs must be negative in bull trap (dS > 0, dDEX < 0)"
    assert snap_bearish_abs.macro_directional_bias == "BEARISH"

    # 3. Test TRUE BULLISH EXPANSION: Spot rallies +15 pts AND Put writers aggressively inject +350 Cr
    spot_exp = spot_rally + 15.0
    t3 = t2 + timedelta(minutes=3)
    chain_exp = [dict(x) for x in chain_trap]
    for item in chain_exp:
        if item["strike"] in [25050.0, 25100.0, 25150.0]:
            item["pe"]["oi"] += 1800000.0 # Put writers chase upwards
    
    snap_bullish_exp = engine.update_3m_snapshot(t3, spot_exp, chain_exp)
    print(f"    [+] True Bullish Expansion Regime: {snap_bullish_exp.absorption_regime} (E_Abs={snap_bullish_exp.absorption_elasticity:+.1f})")
    assert snap_bullish_exp.absorption_regime == "TRUE_BULLISH_EXPANSION", (
        f"Expected TRUE_BULLISH_EXPANSION, got {snap_bullish_exp.absorption_regime}"
    )
    assert snap_bullish_exp.absorption_elasticity > 0, "E_Abs must be positive in true expansion (dS > 0, dDEX > 0)"
    assert snap_bullish_exp.macro_directional_bias == "BULLISH"
    print("    [+] Pillar 3 Absorption Elasticity & Regimes passed.")


def test_divergence_radar():
    print("[*] Testing Divergence Radar (Institutional Lie Detector)...")
    config = EngineConfig()
    engine = MacroDEXEngine(config)
    t = datetime(2026, 11, 15, 9, 30, 0)
    spot = 25000.0

    # Build sequence of 5 snapshots
    chain = create_synthetic_chain(spot)
    for i in range(4):
        engine.update_3m_snapshot(t + timedelta(minutes=3*i), spot + i * 5.0, chain)

    # 5th snapshot: Spot surges to 25035 (new high), but Call writers aggressively inject -500 Cr
    chain_divergent = [dict(x) for x in chain]
    for item in chain_divergent:
        item["ce"]["oi"] += 2000000.0
    
    engine.update_3m_snapshot(t + timedelta(minutes=12), 25035.0, chain_divergent)

    div = engine.detect_dex_divergence(lookback_bars=5)
    assert div is not None, "Divergence radar should detect Bearish Bull-Trap divergence!"
    assert div["type"] == "BEARISH_DIVERGENCE_BULL_TRAP"
    assert div["suggested_action"] == "VETO_CALL_BUY_PREPARE_PUTS"
    print(f"    [+] Divergence successfully flagged: {div['type']} -> {div['reason']}")
    print("    [+] Divergence Radar passed.")


def test_dataframe_export():
    print("[*] Testing DataFrame Export...")
    config = EngineConfig()
    engine = MacroDEXEngine(config)
    spot = 25000.0
    now = datetime(2026, 11, 15, 9, 18, 0)
    chain = create_synthetic_chain(spot)

    engine.update_3m_snapshot(now, spot, chain)
    engine.update_3m_snapshot(now + timedelta(minutes=3), spot + 10.0, chain)

    df = engine.export_dataframe()
    assert not df.empty, "Exported DataFrame should not be empty"
    assert len(df) == 2, f"Expected 2 rows, got {len(df)}"
    assert "net_writer_dex_cr" in df.columns
    assert "active_delta_injection_cr" in df.columns
    assert "absorption_elasticity" in df.columns
    print(f"    [+] DataFrame exported successfully with shape {df.shape} and columns: {list(df.columns)[:5]}...")
    print("    [+] DataFrame Export passed.")


if __name__ == "__main__":
    print("================================================================================")
    print("STARTING UNIT TESTS: MACRO DEX STRUCTURAL ENGINE & ABSORPTION ELASTICITY")
    print("================================================================================")
    test_analytical_greeks()
    test_pillar_1_baseline_capital_map()
    test_pillar_2_active_vs_passive_decomposition()
    test_pillar_3_absorption_elasticity_and_regimes()
    test_divergence_radar()
    test_dataframe_export()
    print("================================================================================")
    print("ALL MACRO DEX UNIT TESTS PASSED (100% SUCCESS)")
    print("================================================================================")
