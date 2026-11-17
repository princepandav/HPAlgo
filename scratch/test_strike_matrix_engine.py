"""
Comprehensive Verification Suite for Module 18: Forward-Looking Predictive Option Chain Strike Matrix Engine
HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE (VERSION 3.0)
Lead Quant: Prince Pandav
"""

import sys
import os
from datetime import datetime, timedelta

# Ensure project root is in python path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.models import (
    PastAnchor,
    StrikeProfile,
    StrikeMatrixSnapshot,
    OptionRejectionVerdict,
    OptionDepthProfile
)
from strategies.scripts.nifty_dual_engine.strike_matrix_engine import StrikeMatrixEngine
from strategies.scripts.nifty_dual_engine.runner import NiftyDualEngineRunner


def test_initialization_and_session_reset():
    print("\n--- TEST 1: StrikeMatrixEngine Initialization & Session Reset ---")
    cfg = EngineConfig()
    engine = StrikeMatrixEngine(config=cfg)

    t0 = datetime(2026, 11, 16, 9, 15)
    engine.record_option_benchmark(25200.0, "PE", 125.0, t0)
    engine.record_option_benchmark(25300.0, "CE", 95.0, t0)
    engine.session_open_oi[(25200.0, "PE")] = 5000000.0

    assert engine.get_option_benchmark(25200.0, "PE") == 125.0
    assert engine.get_option_benchmark(25300.0, "CE") == 95.0
    assert engine.get_option_benchmark(25250.0, "PE") == 0.0

    engine.reset_session()
    assert len(engine.session_open_oi) == 0
    assert len(engine.strike_benchmarks) == 0
    print("  [PASS] Test 1: Initialization, benchmark querying, and session reset operate with 100% precision.")


def test_chain_evaluation_and_corridor_fairway():
    print("\n--- TEST 2: Multi-Tier Option Chain Evaluation, Corridors & Fairway Standby ---")
    cfg = EngineConfig(
        strike_matrix_radius=5,
        strike_dominance_min_ratio=1.35
    )
    engine = StrikeMatrixEngine(config=cfg)
    t_now = datetime(2026, 11, 16, 9, 30)

    # Weekly Chain Mock with Heavy Put Writing at 25200 and 25250, Heavy Call Writing at 25300 and 25350
    weekly_chain = [
        {
            "strike": 25100.0,
            "pe": {"oi": 3000000.0, "ltp": 45.0, "high": 50.0},
            "ce": {"oi": 500000.0, "ltp": 190.0, "high": 200.0}
        },
        {
            "strike": 25150.0,
            "pe": {"oi": 3500000.0, "ltp": 60.0, "high": 65.0},
            "ce": {"oi": 800000.0, "ltp": 150.0, "high": 160.0}
        },
        {
            "strike": 25200.0,
            "pe": {"oi": 7500000.0, "ltp": 82.0, "high": 120.0},  # Massive Bullish Defense Floor
            "ce": {"oi": 1200000.0, "ltp": 115.0, "high": 130.0}
        },
        {
            "strike": 25250.0,
            "pe": {"oi": 5500000.0, "ltp": 110.0, "high": 140.0},  # Bullish Defense Floor
            "ce": {"oi": 2100000.0, "ltp": 85.0, "high": 105.0}
        },
        {
            "strike": 25300.0,
            "pe": {"oi": 2000000.0, "ltp": 145.0, "high": 170.0},
            "ce": {"oi": 8000000.0, "ltp": 62.0, "high": 110.0}   # Resistance Ceiling
        },
        {
            "strike": 25350.0,
            "pe": {"oi": 800000.0, "ltp": 185.0, "high": 210.0},
            "ce": {"oi": 6000000.0, "ltp": 42.0, "high": 85.0}    # Resistance Ceiling
        }
    ]

    # Monthly Chain Mock (Macro Fortress Walls at 25000 Support and 25500 Resistance)
    monthly_chain = [
        {"strike": 25000.0, "pe": {"oi": 12000000.0}, "ce": {"oi": 1000000.0}},
        {"strike": 25200.0, "pe": {"oi": 6000000.0}, "ce": {"oi": 2000000.0}},
        {"strike": 25300.0, "pe": {"oi": 2500000.0}, "ce": {"oi": 7000000.0}},
        {"strike": 25500.0, "pe": {"oi": 1500000.0}, "ce": {"oi": 14000000.0}}
    ]

    # Scenario 2A: Spot in Fairway (25,275.0) - Midway between 25,250 and 25,300
    snap_fairway = engine.evaluate_chain(
        timestamp=t_now,
        spot_price=25275.0,
        weekly_chain=weekly_chain,
        monthly_chain=monthly_chain,
        zone_buffer=10.0
    )

    assert snap_fairway.monthly_support_strike == 25000.0
    assert snap_fairway.monthly_resistance_strike == 25500.0
    assert snap_fairway.tactical_support_s1 == 25250.0
    assert snap_fairway.tactical_support_s2 == 25200.0
    assert snap_fairway.tactical_resistance_r1 == 25300.0
    assert snap_fairway.tactical_resistance_r2 == 25350.0
    assert snap_fairway.is_in_strike_zone is False
    assert snap_fairway.market_posture == "FAIRWAY_RANGE"
    assert snap_fairway.active_corridor == "25250 <-> 25300"
    print("  [PASS] 2A: Fairway standby detected! Spot at 25,275.0 correctly flagged as FAIRWAY_RANGE with zero entry zone.")

    # Scenario 2B: Spot reaches Tactical Support S1 (25,252.0 - within +/-10.0 pts buffer of 25,250.0)
    snap_supp = engine.evaluate_chain(
        timestamp=t_now + timedelta(minutes=3),
        spot_price=25252.0,
        weekly_chain=weekly_chain,
        monthly_chain=monthly_chain,
        zone_buffer=10.0
    )
    assert snap_supp.is_in_strike_zone is True
    assert snap_supp.market_posture == "STRIKE_ZONE_SUPPORT"
    assert snap_supp.nearest_strike == 25250.0
    assert snap_supp.nearest_strike_role == "BULLISH_DEFENSE_FLOOR"
    print("  [PASS] 2B: Strike Zone Support reached! Spot at 25,252.0 engaged at 25250 (BULLISH_DEFENSE_FLOOR).")

    # Scenario 2C: Spot reaches Tactical Resistance R1 (25,298.5 - within +/-10.0 pts buffer of 25,300.0)
    snap_res = engine.evaluate_chain(
        timestamp=t_now + timedelta(minutes=6),
        spot_price=25298.5,
        weekly_chain=weekly_chain,
        monthly_chain=monthly_chain,
        zone_buffer=10.0
    )
    assert snap_res.is_in_strike_zone is True
    assert snap_res.market_posture == "STRIKE_ZONE_RESISTANCE"
    assert snap_res.nearest_strike == 25300.0
    assert snap_res.nearest_strike_role == "RESISTANCE_CEILING"
    print("  [PASS] 2C: Strike Zone Resistance reached! Spot at 25,298.5 engaged at 25300 (RESISTANCE_CEILING).")


def test_1m_option_high_rejection_layer():
    print("\n--- TEST 3: Layer 4: 1-Minute Option High Rejection & Absorption Verification ---")
    cfg = EngineConfig(
        enable_option_high_rejection_gate=True,
        option_rejection_min_wick_ratio=0.45,
        option_rejection_min_pullback_pts=2.0,
        option_high_test_tolerance_pts=1.5
    )
    engine = StrikeMatrixEngine(config=cfg)

    # -------------------------------------------------------------------------
    # Scenario 3A: Adverse PE High Not Tested
    # Benchmark past high = 125.0. 1m candle only reaches 115.0.
    # -------------------------------------------------------------------------
    bar_not_tested = {"open": 105.0, "high": 115.0, "low": 102.0, "close": 112.0}
    verdict_not_tested = engine.verify_1m_option_high_rejection(
        strike=25200.0,
        zone_type="SUPPORT",
        opt_1m_bar=bar_not_tested,
        past_high_benchmark=125.0,
        option_symbol="NIFTY26NOV25200PE"
    )
    assert verdict_not_tested.verified is False
    assert verdict_not_tested.verdict == "HIGH_NOT_TESTED"
    print("  [PASS] 3A: HIGH_NOT_TESTED correctly flagged when adverse option candle fails to reach benchmark.")

    # -------------------------------------------------------------------------
    # Scenario 3B: True Breakout In Progress (Strong Close Near High, No Rejection)
    # Benchmark past high = 125.0. Candle expands to 128.0 and closes at 127.8 (Wick < 20%).
    # -------------------------------------------------------------------------
    bar_breakout = {"open": 115.0, "high": 128.0, "low": 114.0, "close": 127.8}
    verdict_breakout = engine.verify_1m_option_high_rejection(
        strike=25200.0,
        zone_type="SUPPORT",
        opt_1m_bar=bar_breakout,
        past_high_benchmark=125.0,
        option_symbol="NIFTY26NOV25200PE"
    )
    assert verdict_breakout.verified is False
    assert verdict_breakout.verdict == "TRUE_BREAKOUT_IN_PROGRESS"
    print("  [PASS] 3B: TRUE_BREAKOUT_IN_PROGRESS correctly vetoes entry when adverse option powers through high.")

    # -------------------------------------------------------------------------
    # Scenario 3C: Confirmed Institutional Seller Absorption Reversal!
    # Benchmark past high = 125.0. Adverse PE surges to 126.0 (testing high),
    # gets violently rejected by institutional Put writers, closes down at 118.0.
    # Open=119.0, High=126.0, Low=117.0, Close=118.0.
    # Range = 9.0 pts. Upper wick = 126.0 - 119.0 = 7.0 pts (77.8% > 45%).
    # Pullback = 126.0 - 118.0 = 8.0 pts (> 2.0 pts).
    # -------------------------------------------------------------------------
    bar_rejection = {"open": 119.0, "high": 126.0, "low": 117.0, "close": 118.0}
    verdict_rejection = engine.verify_1m_option_high_rejection(
        strike=25200.0,
        zone_type="SUPPORT",
        opt_1m_bar=bar_rejection,
        past_high_benchmark=125.0,
        option_symbol="NIFTY26NOV25200PE"
    )
    assert verdict_rejection.verified is True
    assert verdict_rejection.verdict == "CONFIRMED_ABSORPTION_REVERSAL"
    assert verdict_rejection.rejection_wick_ratio >= 0.45
    assert verdict_rejection.pullback_pts >= 2.0
    print("  [PASS] 3C: CONFIRMED_ABSORPTION_REVERSAL successfully verified! Put rejection confirms institutional absorption.")

    # -------------------------------------------------------------------------
    # Scenario 3D: Insufficient Candle Range / Flat Tick
    # -------------------------------------------------------------------------
    bar_flat = {"open": 120.0, "high": 120.0, "low": 120.0, "close": 120.0}
    verdict_flat = engine.verify_1m_option_high_rejection(
        strike=25200.0,
        zone_type="SUPPORT",
        opt_1m_bar=bar_flat,
        past_high_benchmark=125.0,
        option_symbol="NIFTY26NOV25200PE"
    )
    assert verdict_flat.verified is False
    assert verdict_flat.verdict == "NO_DATA"
    print("  [PASS] 3D: Flat tick / unpopulated candle correctly returns NO_DATA without throwing exceptions.")


def test_runner_end_to_end_strike_matrix_integration():
    print("\n--- TEST 4: Runner End-to-End Predictive Strike Matrix & Gate 4C Integration ---")
    cfg = EngineConfig(
        enable_unified_consensus_gate=True,
        enable_strike_matrix_engine=True,
        enable_option_high_rejection_gate=True,
        require_thesis_lock_for_entry=True,
        consensus_qualification_threshold=0.75,
        high_conviction_consensus_threshold=0.80
    )
    runner = NiftyDualEngineRunner(config=cfg)
    t_start = datetime(2026, 11, 16, 9, 30, 20)
    runner.reset_daily_session(datetime(2026, 11, 16, 9, 15))
    runner.session_lifecycle.is_thesis_locked = True
    runner.session_lifecycle.thesis = None  # Neutral thesis baseline
    runner.weekly_expiry = "17NOV26"
    runner.rolling_1m_atr = 20.0  # Dynamic buffer +/- 12.0 pts

    # Populate Strike Matrix Snapshot in Runner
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

    # 4A: Spot in Fairway (25,260.0). |dist| to S1 (25200) = 60 pts > buffer.
    # Should produce NO signal from strike matrix.
    sig_fairway = runner.evaluate_direct_institutional_zone(
        timestamp=t_start,
        spot_price=25260.0,
        spot_volume=50000.0,
        futures_volume=50000.0
    )
    assert sig_fairway is None, "Spot in fairway between strikes must produce ZERO trades!"
    print("  [PASS] 4A: Spot at 25,260.0 in fairway correctly stayed in predictive standby.")

    # 4B: Spot arrives at Tactical Support S1 (25,203.0) - within +/-12.0 pts buffer of 25200.0
    runner.zone_entry_cooldowns.clear()
    runner.futures_engine.futures_history = [{
        "regime": "LONG_BUILDUP",
        "absorption_flag": "BULLISH_ABSORPTION",
        "volume": 50000.0
    }]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.65, "atm_pcr": 1.50}  # Heavy Put writer defense

    # Set historical benchmark for 25200 PE = 120.0
    runner.strike_matrix_engine.record_option_benchmark(25200.0, "PE", 120.0, t_start)

    # Subcase 4B-1: Adverse 25200 PE is in TRUE_BREAKOUT_IN_PROGRESS (High=126.0, Close=125.5, no wick)
    class MockBreakoutFeed:
        def get_futures_quote(self):
            return {"volume": 50000.0}
        def get_option_depth_quote(self, symbol):
            if "PE" in symbol:
                return {
                    "symbol": symbol,
                    "ltp": 125.5,
                    "open": 115.0,
                    "high": 126.0,
                    "low": 114.0,
                    "close": 125.5,
                    "depth": {
                        "buy": [{"price": 125.4, "quantity": 1000}],
                        "sell": [{"price": 125.5, "quantity": 1000}]
                    }
                }
            return {
                "symbol": symbol,
                "ltp": 85.0,
                "open": 85.0,
                "high": 88.0,
                "low": 82.0,
                "close": 85.0,
                "depth": {
                    "buy": [{"price": 84.9, "quantity": 1000}],
                    "sell": [{"price": 85.0, "quantity": 1000}]
                }
            }
    runner.data_feed = MockBreakoutFeed()

    sig_vetoed = runner.evaluate_direct_institutional_zone(
        timestamp=t_start + timedelta(seconds=1),
        spot_price=25203.0,
        spot_volume=50000.0,
        futures_volume=50000.0
    )
    assert sig_vetoed is None, "Gate 4C must veto BUY_CALL when adverse PE is breaking out without rejection!"
    print("  [PASS] 4B-1: Gate 4C successfully vetoed counter-trade when adverse PE was in runaway breakout.")

    # Subcase 4B-2: Adverse 25200 PE confirms INSTITUTIONAL ABSORPTION REVERSAL
    # High=121.0 (tested benchmark 120.0), Open=118.0, Close=112.0, Low=111.0
    # Range = 10.0 pts. Upper wick = 121 - 118 = 3.0 pts. Pullback = 121 - 112 = 9.0 pts (> 2.0 pts).
    # Wick ratio = 3 / 10 = 30%. Wait, let's make wick ratio >= 45%:
    # Open=114.0, Close=112.0, High=121.0, Low=110.0 -> Range = 11.0. Max(O,C) = 114.0.
    # Upper wick = 121 - 114 = 7.0 pts. Wick ratio = 7.0 / 11.0 = 63.6% (>= 45%).
    runner.zone_entry_cooldowns.clear()

    class MockReversalFeed:
        def get_futures_quote(self):
            return {"volume": 50000.0}
        def get_option_depth_quote(self, symbol):
            if "PE" in symbol:
                return {
                    "symbol": symbol,
                    "ltp": 112.0,
                    "open": 114.0,
                    "high": 121.0,
                    "low": 110.0,
                    "close": 112.0,
                    "depth": {
                        "buy": [{"price": 111.9, "quantity": 1000}],
                        "sell": [{"price": 112.0, "quantity": 1000}]
                    }
                }
            return {
                "symbol": symbol,
                "ltp": 90.0,
                "open": 85.0,
                "high": 92.0,
                "low": 85.0,
                "close": 90.0,
                "depth": {
                    "buy": [{"price": 89.9, "quantity": 1000}],
                    "sell": [{"price": 90.0, "quantity": 1000}]
                }
            }
    runner.data_feed = MockReversalFeed()

    sig_approved = runner.evaluate_direct_institutional_zone(
        timestamp=t_start + timedelta(seconds=35),
        spot_price=25203.0,
        spot_volume=50000.0,
        futures_volume=50000.0
    )
    assert sig_approved is not None, "Gate 4C must approve BUY_CALL when adverse PE rejection confirms absorption!"
    assert sig_approved.direction == "BUY_CALL"
    assert sig_approved.current_option_ltp == 90.0
    assert sig_approved.target_price == round(90.0 + (sig_approved.initial_sl_pts * 3.0), 2)
    print(f"  [PASS] 4B-2: Gate 4C APPROVED BUY_CALL! Pure 1:3 Target={sig_approved.target_price:.2f} (SL={sig_approved.initial_sl_pts:.2f} pts).")


if __name__ == "__main__":
    test_initialization_and_session_reset()
    test_chain_evaluation_and_corridor_fairway()
    test_1m_option_high_rejection_layer()
    test_runner_end_to_end_strike_matrix_integration()
    print("\n" + "=" * 75)
    print("ALL MODULE 18 FORWARD-LOOKING PREDICTIVE STRIKE ENGINE TESTS PASSED (100% SUCCESS)!")
    print("=" * 75)
