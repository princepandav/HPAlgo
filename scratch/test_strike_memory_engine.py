"""
Comprehensive Verification Suite for Module 19: Unified Strike-Centric Memory Architecture (SCMA)
HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE (VERSION 3.5)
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
    TradeSignal
)
from strategies.scripts.nifty_dual_engine.strike_memory_engine import StrikeMemoryEngine
from strategies.scripts.nifty_dual_engine.runner import NiftyDualEngineRunner


def test_initialization_and_buffer_filtering():
    print("\n--- TEST 1: Strike Memory Initialization & Buffer Filtering ---")
    cfg = EngineConfig(strike_zone_buffer_pts=10.0)
    engine = StrikeMemoryEngine(config=cfg)

    # 1A: Spot inside 10-point buffer of 25250 (Spot = 25253.5)
    near_k, dist, in_zone = engine.find_active_strike_node(25253.5)
    assert in_zone is True
    assert near_k == 25250.0
    assert round(dist, 1) == 3.5
    print("  [PASS] 1A: Spot at 25253.5 correctly detected inside 25250 Strike Zone (+3.5 pts).")

    # 1B: Spot in Fairway (Spot = 25275.0, exactly midway between 25250 and 25300)
    near_k_fw, dist_fw, in_zone_fw = engine.find_active_strike_node(25275.0)
    assert in_zone_fw is False
    assert near_k_fw is None
    assert round(dist_fw, 1) == -25.0
    print("  [PASS] 1B: Spot at 25275.0 correctly identified in Fairway (no active strike node).")

    # 1C: Session reset
    t0 = datetime(2026, 11, 18, 9, 30)
    engine.capture_snapshot(
        strike=25250.0,
        timestamp=t0,
        spot_price=25252.0,
        ce_depth_quote={"ltp": 80.0, "high": 85.0, "low": 75.0},
        pe_depth_quote={"ltp": 95.0, "high": 110.0, "low": 90.0},
        ce_oi_data={"oi": 2000000.0, "doi": 100000.0},
        pe_oi_data={"oi": 3000000.0, "doi": 250000.0}
    )
    assert engine.get_visit_count(25250.0) == 1
    engine.reset_session()
    assert engine.get_visit_count(25250.0) == 0
    assert len(engine.strike_history) == 0
    print("  [PASS] 1C: Session reset successfully wiped all strike memory.")


def test_snapshot_capture_and_first_touch():
    print("\n--- TEST 2: Snapshot Capture & First Touch Baseline ---")
    cfg = EngineConfig(strike_zone_buffer_pts=10.0)
    engine = StrikeMemoryEngine(config=cfg)
    t1 = datetime(2026, 11, 18, 9, 35)

    ce_q = {
        "ltp": 70.0,
        "high": 75.0,
        "low": 60.0,
        "open": 65.0,
        "close": 70.0,
        "depth": {"buy": [{"price": 69.95, "quantity": 1500}], "sell": [{"price": 70.0, "quantity": 1200}]}
    }
    pe_q = {
        "ltp": 115.0,
        "high": 125.0,
        "low": 100.0,
        "open": 105.0,
        "close": 115.0,
        "depth": {"buy": [{"price": 114.9, "quantity": 1000}], "sell": [{"price": 115.0, "quantity": 1100}]}
    }

    snap_1 = engine.capture_snapshot(
        strike=25200.0,
        timestamp=t1,
        spot_price=25204.0,
        ce_depth_quote=ce_q,
        pe_depth_quote=pe_q,
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4500000.0, "doi": 600000.0},
        strike_call_dex_cr=500.0,
        strike_put_dex_cr=2200.0,
        futures_regime="LONG_BUILDUP",
        futures_abs_flag="BULLISH_ABSORPTION"
    )

    assert snap_1.strike == 25200.0
    assert snap_1.visit_index == 1
    assert snap_1.ce_high == 75.0
    assert snap_1.ce_low == 60.0
    assert snap_1.pe_high == 125.0
    assert snap_1.pe_low == 100.0
    assert snap_1.role == "BULLISH_DEFENSE_FLOOR"
    assert snap_1.strike_net_dex_cr == 1700.0

    # Comparative differential on visit 1
    verdict_v1 = engine.compare_strike_snapshots(snap_1)
    assert verdict_v1.verdict == "FIRST_TOUCH_BENCHMARK"
    assert verdict_v1.approved is False
    print("  [PASS] 2: Snapshot #1 captured with high fidelity; First touch correctly paused awaiting retest.")


def test_comparative_differentials_and_absorption():
    print("\n--- TEST 3: 4-Vector Comparative Differential & Absorption Scenarios ---")
    cfg = EngineConfig(
        strike_zone_buffer_pts=10.0,
        strike_revisit_min_elapsed_sec=25.0,
        option_rejection_min_wick_ratio=0.45,
        option_rejection_min_pullback_pts=2.0
    )
    engine = StrikeMemoryEngine(config=cfg)
    t1 = datetime(2026, 11, 18, 9, 35)

    # Establish t1 benchmark at 25200
    engine.capture_snapshot(
        strike=25200.0,
        timestamp=t1,
        spot_price=25204.0,
        ce_depth_quote={"ltp": 70.0, "high": 75.0, "low": 60.0, "open": 65.0, "close": 70.0},
        pe_depth_quote={"ltp": 115.0, "high": 125.0, "low": 100.0, "open": 105.0, "close": 115.0},
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4500000.0, "doi": 600000.0}
    )

    # -------------------------------------------------------------------------
    # Scenario 3A: Adverse PE in Runaway Breakout at Retest
    # At t2 (9:42), Spot tests 25200. Adverse PE surges to 135.0 (>> 125.0),
    # closes at 134.5 with upper wick = 3.8% (< 20%). Support is broken!
    # -------------------------------------------------------------------------
    t2_breakout = t1 + timedelta(minutes=7)
    pe_breakout_q = {
        "ltp": 134.5,
        "high": 135.0,
        "low": 122.0,
        "open": 124.0,
        "close": 134.5,
        "depth": {"buy": [{"price": 134.4, "quantity": 1000}], "sell": [{"price": 134.5, "quantity": 1000}]}
    }
    ce_breakout_q = {
        "ltp": 50.0,
        "high": 55.0,
        "low": 48.0,
        "open": 55.0,
        "close": 50.0,
        "depth": {"buy": [{"price": 49.9, "quantity": 1000}], "sell": [{"price": 50.0, "quantity": 1000}]}
    }
    snap_breakout = engine.capture_snapshot(
        strike=25200.0,
        timestamp=t2_breakout,
        spot_price=25198.0,
        ce_depth_quote=ce_breakout_q,
        pe_depth_quote=pe_breakout_q,
        ce_oi_data={"oi": 2500000.0, "doi": 1050000.0},
        pe_oi_data={"oi": 4200000.0, "doi": 300000.0},
        force_snapshot=True
    )
    verdict_breakout = engine.compare_strike_snapshots(snap_breakout)
    assert verdict_breakout.verdict == "TRUE_BREAKOUT_IN_PROGRESS"
    assert verdict_breakout.approved is False
    print("  [PASS] 3A: TRUE_BREAKOUT_IN_PROGRESS correctly vetoes counter-trade when adverse PE breaks high.")

    # -------------------------------------------------------------------------
    # Scenario 3B: Confirmed Bullish Absorption Reversal
    # Reset and establish fresh scenario:
    # Benchmark t1 at 25200: PE high = 125.0, CE low = 60.0
    # At t2: Spot retests 25202. Adverse PE spikes to 126.5 (tested 125.0),
    # gets violently rejected by institutional Put writers, closes down at 116.0.
    # Open=118.0, Close=116.0, High=126.5, Low=115.0 -> Range=11.5.
    # Upper wick = 126.5 - 118.0 = 8.5 pts (73.9% wick >= 45%).
    # Pullback = 126.5 - 116.0 = 10.5 pts (>= 2.0 pts).
    # Target CE is at 62.0 (near zone low 60.0, expansion = 2.0 <= 2.5 pts).
    # Put writers injected +150,000 fresh PE OI.
    # -------------------------------------------------------------------------
    engine.reset_session()
    engine.capture_snapshot(
        strike=25200.0,
        timestamp=t1,
        spot_price=25204.0,
        ce_depth_quote={"ltp": 68.0, "high": 75.0, "low": 60.0, "open": 65.0, "close": 68.0},
        pe_depth_quote={"ltp": 115.0, "high": 125.0, "low": 100.0, "open": 105.0, "close": 115.0},
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4500000.0, "doi": 600000.0}
    )

    t2_reversal = t1 + timedelta(minutes=5)
    pe_reversal_q = {
        "ltp": 116.0,
        "high": 126.5,
        "low": 115.0,
        "open": 118.0,
        "close": 116.0,
        "depth": {"buy": [{"price": 115.9, "quantity": 1000}], "sell": [{"price": 116.0, "quantity": 1000}]}
    }
    ce_reversal_q = {
        "ltp": 62.0,
        "high": 66.0,
        "low": 60.5,
        "open": 61.0,
        "close": 62.0,
        "depth": {"buy": [{"price": 61.9, "quantity": 1000}], "sell": [{"price": 62.0, "quantity": 1000}]}
    }
    snap_reversal = engine.capture_snapshot(
        strike=25200.0,
        timestamp=t2_reversal,
        spot_price=25202.0,
        ce_depth_quote=ce_reversal_q,
        pe_depth_quote=pe_reversal_q,
        ce_oi_data={"oi": 1520000.0, "doi": 70000.0},
        pe_oi_data={"oi": 4850000.0, "doi": 950000.0},  # +350k PE OI added!
        strike_call_dex_cr=400.0,
        strike_put_dex_cr=2600.0,
        futures_regime="LONG_BUILDUP",
        futures_abs_flag="BULLISH_ABSORPTION",
        force_snapshot=True
    )
    verdict_reversal = engine.compare_strike_snapshots(snap_reversal)
    assert verdict_reversal.verdict == "CONFIRMED_BULLISH_ABSORPTION"
    assert verdict_reversal.approved is True
    assert verdict_reversal.setup_type == "BUY_CALL"
    assert verdict_reversal.adverse_rejected is True
    assert verdict_reversal.target_retest_valid is True
    assert verdict_reversal.confidence_score >= 0.85
    print("  [PASS] 3B: CONFIRMED_BULLISH_ABSORPTION successfully verified with 4-vector alignment!")

    # -------------------------------------------------------------------------
    # Scenario 3C: Confirmed Bearish Absorption Reversal at Resistance (25350)
    # Benchmark t1 at 25350: CE high = 110.0, PE low = 55.0
    # At t2: Spot retests 25348. Adverse CE spikes to 111.0 (tested 110.0),
    # prints 65% rejection wick, collapses to 98.0. Call writers add +200k OI.
    # Target PE is at 56.5 (near low 55.0).
    # -------------------------------------------------------------------------
    t1_res = datetime(2026, 11, 18, 10, 0)
    engine.capture_snapshot(
        strike=25350.0,
        timestamp=t1_res,
        spot_price=25348.0,
        ce_depth_quote={"ltp": 105.0, "high": 110.0, "low": 90.0, "open": 95.0, "close": 105.0},
        pe_depth_quote={"ltp": 60.0, "high": 75.0, "low": 55.0, "open": 70.0, "close": 60.0},
        ce_oi_data={"oi": 5000000.0, "doi": 800000.0},
        pe_oi_data={"oi": 1500000.0, "doi": 50000.0}
    )

    t2_res = t1_res + timedelta(minutes=4)
    ce_res_q = {
        "ltp": 98.0,
        "high": 111.0,
        "low": 96.0,
        "open": 102.0,
        "close": 98.0,
        "depth": {"buy": [{"price": 97.9, "quantity": 1000}], "sell": [{"price": 98.0, "quantity": 1000}]}
    }
    pe_res_q = {
        "ltp": 56.5,
        "high": 62.0,
        "low": 55.5,
        "open": 56.0,
        "close": 56.5,
        "depth": {"buy": [{"price": 56.4, "quantity": 1000}], "sell": [{"price": 56.5, "quantity": 1000}]}
    }
    snap_res_rev = engine.capture_snapshot(
        strike=25350.0,
        timestamp=t2_res,
        spot_price=25349.0,
        ce_depth_quote=ce_res_q,
        pe_depth_quote=pe_res_q,
        ce_oi_data={"oi": 5300000.0, "doi": 1100000.0},  # +300k CE OI
        pe_oi_data={"oi": 1520000.0, "doi": 70000.0},
        strike_call_dex_cr=3100.0,
        strike_put_dex_cr=500.0,
        futures_regime="SHORT_BUILDUP",
        futures_abs_flag="BEARISH_ABSORPTION",
        force_snapshot=True
    )
    verdict_res_rev = engine.compare_strike_snapshots(snap_res_rev)
    assert verdict_res_rev.verdict == "CONFIRMED_BEARISH_ABSORPTION"
    assert verdict_res_rev.approved is True
    assert verdict_res_rev.setup_type == "BUY_PUT"
    assert verdict_res_rev.adverse_rejected is True
    print("  [PASS] 3C: CONFIRMED_BEARISH_ABSORPTION successfully verified at Resistance!")


def test_runner_end_to_end_scma_integration():
    print("\n--- TEST 4: Runner End-to-End SCMA Integration ---")
    cfg = EngineConfig(
        enable_unified_consensus_gate=True,
        enable_strike_matrix_engine=True,
        enable_strike_memory_engine=True,
        enable_option_high_rejection_gate=True,
        require_thesis_lock_for_entry=True,
        strike_zone_buffer_pts=10.0,
        consensus_qualification_threshold=0.75,
        high_conviction_consensus_threshold=0.80
    )
    runner = NiftyDualEngineRunner(config=cfg)
    t_start = datetime(2026, 11, 18, 9, 30, 20)
    runner.reset_daily_session(datetime(2026, 11, 18, 9, 15))
    runner.session_lifecycle.is_thesis_locked = True
    runner.session_lifecycle.thesis = None  # Neutral baseline
    runner.weekly_expiry = "19NOV26"
    runner.rolling_1m_atr = 15.0

    # Populate Strike Matrix Snapshot
    runner.latest_strike_matrix = StrikeMatrixSnapshot(
        timestamp=t_start,
        spot_price=25250.0,
        active_corridor="25200 <-> 25300",
        monthly_support_strike=25000.0,
        monthly_resistance_strike=25500.0,
        weekly_support_strike=25200.0,
        weekly_resistance_strike=25300.0,
        tactical_support_s1=25200.0,
        tactical_support_s2=25150.0,
        tactical_resistance_r1=25300.0,
        tactical_resistance_r2=25350.0,
        is_in_strike_zone=False,
        nearest_strike=25250.0,
        nearest_strike_role="CONTESTED_NEUTRAL",
        market_posture="FAIRWAY_RANGE"
    )

    # 4A: Spot in Fairway (25275.0) -> Zero candidates from strike memory
    near_k, _, in_zone = runner.strike_memory_engine.find_active_strike_node(25275.0)
    assert in_zone is False
    assert near_k is None
    print("  [PASS] 4A: Spot at 25275.0 in fairway correctly stayed in predictive standby.")

    # 4B: First visit at 25200 at 09:31:00 (Records initial benchmark)
    t_v1 = t_start + timedelta(minutes=1)
    runner.strike_memory_engine.capture_snapshot(
        strike=25200.0,
        timestamp=t_v1,
        spot_price=25203.0,
        ce_depth_quote={"ltp": 70.0, "high": 75.0, "low": 62.0, "open": 65.0, "close": 70.0},
        pe_depth_quote={"ltp": 115.0, "high": 124.0, "low": 100.0, "open": 105.0, "close": 115.0},
        ce_oi_data={"oi": 1500000.0, "doi": 50000.0},
        pe_oi_data={"oi": 4500000.0, "doi": 600000.0}
    )
    assert runner.strike_memory_engine.get_visit_count(25200.0) == 1
    print("  [PASS] 4B: Visit #1 at 25200 captured initial benchmark (PE High=124.0, CE Low=62.0).")

    # 4C: Retest visit at 25200 at 09:35:00 with Confirmed Reversal
    t_v2 = t_v1 + timedelta(minutes=4)
    runner.zone_entry_cooldowns.clear()
    runner.futures_engine.futures_history = [{
        "regime": "LONG_BUILDUP",
        "absorption_flag": "BULLISH_ABSORPTION",
        "volume": 60000.0
    }]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.70, "atm_pcr": 1.55}

    class MockSCMAFeed:
        def get_futures_quote(self):
            return {"volume": 60000.0, "ltp": 25215.0}
        def get_option_depth_quote(self, symbol):
            if "PE" in symbol:
                return {
                    "symbol": symbol,
                    "ltp": 114.0,
                    "open": 116.0,
                    "high": 125.0,   # Tested 124.0 past high!
                    "low": 113.0,
                    "close": 114.0,  # Rejection wick = (125-116)/(125-113) = 9/12 = 75%
                    "oi": 4800000.0,
                    "doi": 900000.0,
                    "depth": {"buy": [{"price": 113.9, "quantity": 1000}], "sell": [{"price": 114.0, "quantity": 1000}]}
                }
            return {
                "symbol": symbol,
                "ltp": 64.0,         # Near zone low (62.0 + 2.0 <= 2.5 pts)
                "open": 62.0,
                "high": 66.0,
                "low": 62.0,
                "close": 64.0,
                "oi": 1520000.0,
                "doi": 60000.0,
                "depth": {"buy": [{"price": 63.95, "quantity": 1200}], "sell": [{"price": 64.0, "quantity": 1500}]}
            }
    runner.data_feed = MockSCMAFeed()

    sig = runner.evaluate_direct_institutional_zone(
        timestamp=t_v2,
        spot_price=25203.0,
        spot_volume=50000.0,
        futures_volume=60000.0
    )

    assert sig is not None, "Retest at 25200 with confirmed absorption must trigger BUY_CALL!"
    assert sig.direction == "BUY_CALL"
    assert sig.current_option_ltp == 64.0
    assert sig.conviction == "HIGH_PROBABILITY"
    assert sig.target_price == round(64.0 + (sig.initial_sl_pts * 3.0), 2)
    print(f"  [PASS] 4C: Runner successfully executed BUY_CALL on 25200 retest! (LTP=64.0, Target={sig.target_price:.2f}, SL={sig.stop_loss_price:.2f}).")


if __name__ == "__main__":
    test_initialization_and_buffer_filtering()
    test_snapshot_capture_and_first_touch()
    test_comparative_differentials_and_absorption()
    test_runner_end_to_end_scma_integration()
    print("\n" + "=" * 75)
    print("ALL MODULE 19 STRIKE-CENTRIC MEMORY TESTS PASSED (100% SUCCESS)!")
    print("=" * 75)
