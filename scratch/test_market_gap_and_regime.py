import os
import sys
from datetime import datetime, date, time
from typing import List, Dict, Any

# Ensure project root is on path
HP_ALGO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if HP_ALGO_ROOT not in sys.path:
    sys.path.insert(0, HP_ALGO_ROOT)
STRATEGY_DIR = os.path.join(HP_ALGO_ROOT, "strategies", "scripts", "nifty_dual_engine")
if STRATEGY_DIR not in sys.path:
    sys.path.insert(0, STRATEGY_DIR)

from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.models import DayState
from strategies.scripts.nifty_dual_engine.data_feed import DualEngineDataFeed
from strategies.scripts.nifty_dual_engine.overnight_inventory import OvernightInventoryEngine
from strategies.scripts.nifty_dual_engine.gex_dex_engine import GEXDEXExposureEngine, MarketExposureProfile
from strategies.scripts.nifty_dual_engine.session_lifecycle import SessionLifecycleEngine
from strategies.scripts.nifty_dual_engine.runner import NiftyDualEngineRunner

def create_mock_chain(spot: float, base_strike: float, strike_count: int = 15) -> List[Dict[str, Any]]:
    chain = []
    for i in range(-strike_count, strike_count + 1):
        k = spot + (i * 50.0)
        # Call OI is heavy around base_strike (e.g. yesterday's close), Put OI is building
        ce_oi = 250000 + max(0, int(200000 - abs(k - base_strike) * 500))
        pe_oi = 220000 + max(0, int(220000 - abs(k - spot) * 400))
        chain.append({
            "strike": k,
            "ce": {
                "symbol": f"NIFTY{int(k)}CE",
                "ltp": max(5.0, spot - k + 40.0) if spot > k else max(5.0, 40.0 - (k - spot) * 0.3),
                "oi": ce_oi,
                "volume": 50000,
                "iv": 13.5
            },
            "pe": {
                "symbol": f"NIFTY{int(k)}PE",
                "ltp": max(5.0, k - spot + 40.0) if k > spot else max(5.0, 40.0 - (spot - k) * 0.3),
                "oi": pe_oi,
                "volume": 45000,
                "iv": 14.0
            }
        })
    return chain

def test_overnight_gap_and_trap():
    print("--- TEST 1: Overnight Gap & Trapped Inventory Calculation ---")
    engine = OvernightInventoryEngine()
    
    # Scenario 1A: 2026-11-11 Market Gap Up (+278.8 pts)
    open_spot = 25378.8
    prev_close = 25100.0
    chain = create_mock_chain(spot=25400.0, base_strike=25150.0, strike_count=15)
    
    prof = engine.analyze_opening_inventory(datetime.now(), open_spot, prev_close, chain)
    print(f"  Result 1A: Gap={prof.gap_pts:+.1f} pts ({prof.gap_pct:+.2f}%) | MaxPain={prof.max_pain_strike:.0f} | Bias={prof.overnight_bias} | TrapScore={prof.normalized_trap_score:+.2f}")
    assert prof.gap_pts > 200.0, f"Expected gap > 200 pts, got {prof.gap_pts}"
    assert prof.overnight_bias == "CALLS_TRAPPED", f"Expected CALLS_TRAPPED, got {prof.overnight_bias}"
    assert prof.normalized_trap_score >= 0.80, f"Expected trap score >= 0.80, got {prof.normalized_trap_score}"
    assert prof.trapped_ce_pressure > 0.0, "Trapped Call pressure must be positive on gap up"
    assert prof.trapped_pe_pressure == 0.0, "Trapped Put pressure must be zero on gap up"
    print("  [PASS] 1A: Bullish +278.8 pt Gap Up correctly flagged CALLS_TRAPPED with maximum squeeze score.")

    # Scenario 1B: Massive Gap Down (-250 pts)
    open_down = 24850.0
    prev_close_down = 25100.0
    chain_down = create_mock_chain(spot=24850.0, base_strike=25100.0, strike_count=15)
    prof_down = engine.analyze_opening_inventory(datetime.now(), open_down, prev_close_down, chain_down)
    print(f"  Result 1B: Gap={prof_down.gap_pts:+.1f} pts | Bias={prof_down.overnight_bias} | TrapScore={prof_down.normalized_trap_score:+.2f}")
    assert prof_down.gap_pts < -200.0
    assert prof_down.overnight_bias == "PUTS_TRAPPED"
    assert prof_down.normalized_trap_score <= -0.80
    assert prof_down.trapped_pe_pressure > 0.0
    print("  [PASS] 1B: Bearish -250 pt Gap Down correctly flagged PUTS_TRAPPED.")

def test_gex_dex_long_gamma_stability():
    print("\n--- TEST 2: GEX/DEX Dealer Long Gamma Coupling ---")
    gex_engine = GEXDEXExposureEngine(lot_size=65)
    spot = 25370.0
    chain = create_mock_chain(spot=spot, base_strike=25150.0, strike_count=15)
    
    prof = gex_engine.evaluate(
        timestamp=datetime.now(),
        spot_price=spot,
        option_chain=chain,
        dte_days=6.0
    )
    print(f"  Result 2: Spot={spot:.1f} | Flip={prof.zero_gamma_flip:.1f} | NetGEX={prof.net_gex_cr:+.0f} Cr | Prob=[Bull: {prof.p_bullish_conviction*100:.1f}% / Bear: {prof.p_bearish_conviction*100:.1f}%] | Regime={prof.regime_state}")
    
    # When Spot is 300+ pts above Zero Gamma Flip, regime CANNOT be SLOW_BLEED_DOWN
    assert prof.regime_state != "SLOW_BLEED_DOWN", f"Regime must not be SLOW_BLEED_DOWN when Spot is above Flip! Got {prof.regime_state}"
    assert prof.regime_state in ("CONTROLLED_GRIND_UP", "BALANCED_RANGE", "GAMMA_SQUEEZE")
    print(f"  [PASS] 2: Long Gamma regime verified: Spot above Zero Flip protected against false SLOW_BLEED_DOWN.")

def test_morning_thesis_lockout():
    print("\n--- TEST 3: Morning Thesis Lockout on Gap Up ---")
    config = EngineConfig()
    lifecycle = SessionLifecycleEngine(config=config)
    gex_engine = GEXDEXExposureEngine(lot_size=65)
    
    # 09:15 Ingest Opening Baseline with Gap Up
    open_spot = 25378.8
    prev_close = 25100.0
    chain = create_mock_chain(spot=25380.0, base_strike=25150.0, strike_count=15)
    lifecycle.ingest_opening_baseline(datetime.now(), open_spot, prev_close, chain)
    
    gex_prof = gex_engine.evaluate(
        timestamp=datetime.now(),
        spot_price=open_spot,
        option_chain=chain,
        dte_days=6.0
    )
    
    thesis = lifecycle.lock_institutional_thesis(
        timestamp=datetime.now(),
        spot_price=open_spot,
        option_chain=chain,
        gex_dex_profile=gex_prof,
        expiry_str="17NOV26"
    )
    print(f"  Result 3: Regime={thesis.regime} | Directive={thesis.strategy_directive} | Dominant={thesis.dominant_party}")
    assert thesis.strategy_directive != "ONLY_BUY_PUTS", "On gap up above Flip, ONLY_BUY_PUTS is strictly prohibited!"
    assert thesis.strategy_directive in ("ONLY_BUY_CALLS", "RANGE_BOUND_FADE")
    
    # Check trade allowance
    call_allowed, call_reason = lifecycle.is_trade_allowed_by_thesis("BUY_CALL")
    print(f"  BUY_CALL check: Allowed={call_allowed} | Reason={call_reason}")
    assert call_allowed is True, "BUY_CALL must be allowed on a gap-up day!"
    print("  [PASS] 3: Morning thesis lockout verified: CALL buying is approved and protected.")

def test_data_feed_helpers():
    print("\n--- TEST 4: Data Feed Official Close and Day Open Helpers ---")
    feed = DualEngineDataFeed(api_key="")  # Offline mode for sandbox safety
    prev_close = feed.get_previous_day_close()
    day_open = feed.get_day_open_price()
    print(f"  Result 4: PrevClose={prev_close} | DayOpen={day_open}")
    assert prev_close > 1000.0, f"Expected valid prev_close > 1000, got {prev_close}"
    assert day_open > 1000.0, f"Expected valid day_open > 1000, got {day_open}"
    print("  [PASS] 4: Data feed ground truth helpers verified.")

if __name__ == "__main__":
    test_overnight_gap_and_trap()
    test_gex_dex_long_gamma_stability()
    test_morning_thesis_lockout()
    test_data_feed_helpers()
    print("\n" + "=" * 80)
    print("ALL MARKET GAP & REGIME BUG FIX TESTS PASSED WITH 100% SUCCESS!")
    print("=" * 80)
