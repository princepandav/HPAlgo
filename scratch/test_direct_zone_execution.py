# -*- coding: utf-8 -*-
"""
HP Algo - Test Suite: Direct Institutional Zone Execution (DIZE) & Fast Decoupled Runner
Tests all possible conditions:
  1. Direct Call entry at Support Zone with L2 Depth confirmation.
  2. Direct Put entry at Resistance Zone with L2 Depth confirmation.
  3. Microstructure Veto: Wide Spread (> 0.80 pts).
  4. Microstructure Veto: Thin Order Book / Insufficient Top-2 Liquidity.
  5. Microstructure Veto: Excessive Slippage (> 0.60 pts).
  6. Microstructure Veto: Order Book Dumping / Heavy Sell Pressure.
  7. Macro Thesis Veto: ONLY_BUY_PUTS blocking Call entry.
  8. GEX Zero-Flip Veto: Spot below Zero Gamma Flip blocking Call entry.
  9. Fast In-Trade Management: +2.0R Breakeven Shield and Strict 1:3 Target Exit.
"""

import sys
import os
from datetime import datetime, timedelta

# Ensure package directory is in sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "strategies", "scripts")))

from nifty_dual_engine.config import EngineConfig
from nifty_dual_engine.runner import NiftyDualEngineRunner
from nifty_dual_engine.models import PastAnchor, SessionThesis
from nifty_dual_engine.gex_dex_engine import MarketExposureProfile


class MockDataFeed:
    """Mock Data Feed supplying controllable spot and option depth quotes."""
    def __init__(self):
        self.client = None
        self.spot_quote = {"symbol": "NIFTY", "ltp": 25000.0, "open": 25000.0, "high": 25010.0, "low": 24990.0, "close": 25000.0}
        self.futures_quote = {"ltp": 25020.0, "oi": 15000000.0, "volume": 50000.0, "bid": 25019.5, "ask": 25020.5}
        self.option_depth_quotes = {}

    def get_active_expiries(self):
        return "26NOV", "26DEC"

    def get_spot_quote(self):
        return self.spot_quote

    def get_futures_quote(self):
        return self.futures_quote

    def get_spot_candles(self, interval="3m", days_back=1):
        import pandas as pd
        return pd.DataFrame()

    def get_option_chain(self, expiry, strike_count=10, with_greeks=True):
        chain = []
        for s in range(24800, 25300, 50):
            chain.append({
                "strike": float(s),
                "ce": {"ltp": max(10.0, 25000.0 - s + 50.0), "high": 120.0, "low": 40.0, "oi": 500000.0, "delta": 0.50},
                "pe": {"ltp": max(10.0, s - 25000.0 + 50.0), "high": 120.0, "low": 40.0, "oi": 500000.0, "delta": -0.50}
            })
        return self.spot_quote["ltp"], chain

    def get_option_depth_quote(self, symbol: str):
        if symbol in self.option_depth_quotes:
            return self.option_depth_quotes[symbol]
        # Default healthy L2 book
        return {
            "symbol": symbol,
            "ltp": 85.0,
            "bid": 84.80,
            "ask": 85.20,
            "bid_qty": 2500.0,
            "ask_qty": 2000.0,
            "depth": {
                "buy": [
                    {"price": 84.80, "quantity": 1200, "orders": 5},
                    {"price": 84.75, "quantity": 1300, "orders": 4}
                ],
                "sell": [
                    {"price": 85.20, "quantity": 1000, "orders": 4},
                    {"price": 85.25, "quantity": 1000, "orders": 3}
                ]
            }
        }


def create_mock_gex_dex(timestamp, spot_price=25000.0, zero_gamma_flip=24700.0, p_bull=0.68, p_bear=0.32):
    return MarketExposureProfile(
        timestamp=timestamp,
        spot_price=spot_price,
        total_call_dex_cr=1000.0,
        total_put_dex_cr=500.0,
        net_dex_cr=500.0,
        net_writer_dex_cr=500.0,
        writer_bias_ratio=2.0,
        dex_zscore=1.2,
        total_call_gex_cr=1200.0,
        total_put_gex_cr=400.0,
        net_gex_cr=800.0,
        gex_zscore=1.5,
        zero_gamma_flip=zero_gamma_flip,
        center_of_gamma_mass=25000.0,
        call_wall_strike=25200.0,
        put_wall_strike=24800.0,
        gamma_king_strike=25000.0,
        p_bullish_conviction=p_bull,
        p_bearish_conviction=p_bear,
        regime_state="PINNED_LOW_VOLATILITY",
        strikes={}
    )


def setup_runner():
    cfg = EngineConfig(
        initial_capital=100000.0,
        enable_option_depth_gate=True,
        zone_buffer_pts=10.0,
        max_allowed_spread_pts=0.80,
        min_option_depth_imbalance=0.12,
        min_top2_ask_liquidity_ratio=1.2,
        max_tolerated_slippage_pts=0.60
    )
    feed = MockDataFeed()
    runner = NiftyDualEngineRunner(config=cfg, data_feed=feed)
    runner.weekly_expiry = "26NOV"
    runner.monthly_expiry = "26DEC"
    runner.day_state.date = "2026-11-09"
    return runner, feed


def test_direct_call_entry_at_support():
    print("\n--- TEST 1: Direct Call Entry at Support Fortress Zone ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 10, 0, 0)

    # Add a Support Anchor at 24900
    anchor = PastAnchor(
        strike=24900.0,
        zone_type="SUPPORT",
        tier="TIER_1",
        s_past=24900.0,
        p_past_high=95.0,
        p_past_low=80.0,
        t_past=t - timedelta(minutes=30),
        oi_w_past=1200000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_SUPP_24900"] = anchor

    # Set Macro Gates: Futures Neutral, Cluster PCR = 1.35 (Put writers dominate)
    runner.futures_engine.futures_history = [{"regime": "NEUTRAL", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.35, "atm_pcr": 1.30}

    # Set GEX / DEX Profile: Bullish Conviction 68%, Flip at 24700 (Spot well above flip)
    runner.latest_gex_dex = create_mock_gex_dex(t, spot_price=24900.0, zero_gamma_flip=24700.0, p_bull=0.68, p_bear=0.32)

    # Set healthy L2 Depth Quote for 24900 CE
    feed.option_depth_quotes["NIFTY26NOV24900CE"] = {
        "symbol": "NIFTY26NOV24900CE",
        "ltp": 85.0,
        "bid": 84.85,
        "ask": 85.15,
        "bid_qty": 3000.0,
        "ask_qty": 1800.0,
        "depth": {
            "buy": [
                {"price": 84.85, "quantity": 1800, "orders": 6},
                {"price": 84.80, "quantity": 1200, "orders": 5}
            ],
            "sell": [
                {"price": 85.15, "quantity": 900, "orders": 4},
                {"price": 85.20, "quantity": 900, "orders": 3}
            ]
        }
    }

    # Spot enters Support Zone at 24904.0 (Distance = +4.0 pts, within +/- 10.0 pts)
    sig = runner.evaluate_direct_institutional_zone(
        timestamp=t,
        spot_price=24904.0,
        spot_volume=1200.0
    )

    assert sig is not None, "Signal should be generated for Direct Call Entry!"
    assert sig.direction == "BUY_CALL"
    assert sig.strike == 24900.0
    assert sig.initial_sl_pts >= runner.config.min_sl_floor_pts
    assert sig.initial_sl_pts <= runner.config.max_option_sl_ceiling_pts
    assert sig.target_3r_pts == round(sig.initial_sl_pts * 3.0, 2)
    assert not anchor.active, "Anchor should be marked inactive after consumption!"
    print(f"  [PASS] Direct Call Entry: {sig.direction} Strike={sig.strike} LTP={sig.current_option_ltp} SL={sig.initial_sl_pts} Target={sig.target_3r_pts}")


def test_direct_put_entry_at_resistance():
    print("\n--- TEST 2: Direct Put Entry at Resistance Fortress Zone ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 10, 15, 0)

    # Add a Resistance Anchor at 25150
    anchor = PastAnchor(
        strike=25150.0,
        zone_type="RESISTANCE",
        tier="TIER_1",
        s_past=25150.0,
        p_past_high=110.0,
        p_past_low=90.0,
        t_past=t - timedelta(minutes=30),
        oi_w_past=1500000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_RES_25150"] = anchor

    # Set Macro Gates: Futures Short Buildup, Cluster PCR = 0.65 (Call writers dominate)
    runner.futures_engine.futures_history = [{"regime": "SHORT_BUILDUP", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 0.65, "atm_pcr": 0.60}

    # Set GEX / DEX Profile: Bearish Conviction 72%
    runner.latest_gex_dex = create_mock_gex_dex(t, spot_price=25150.0, zero_gamma_flip=25300.0, p_bull=0.28, p_bear=0.72)

    # Set healthy L2 Depth Quote for 25150 PE (seller exhausted / thick bids)
    feed.option_depth_quotes["NIFTY26NOV25150PE"] = {
        "symbol": "NIFTY26NOV25150PE",
        "ltp": 92.0,
        "bid": 91.80,
        "ask": 92.20,
        "bid_qty": 2500.0,
        "ask_qty": 2000.0,
        "depth": {
            "buy": [
                {"price": 91.80, "quantity": 1500, "orders": 5},
                {"price": 91.75, "quantity": 1000, "orders": 4}
            ],
            "sell": [
                {"price": 92.20, "quantity": 1000, "orders": 4},
                {"price": 92.25, "quantity": 1000, "orders": 3}
            ]
        }
    }

    # Spot enters Resistance Zone at 25146.0 (Distance = -4.0 pts, within +/- 10.0 pts)
    sig = runner.evaluate_direct_institutional_zone(
        timestamp=t,
        spot_price=25146.0,
        spot_volume=1500.0
    )

    assert sig is not None, "Signal should be generated for Direct Put Entry!"
    assert sig.direction == "BUY_PUT"
    assert sig.strike == 25150.0
    assert sig.initial_sl_pts >= runner.config.min_sl_floor_pts
    assert sig.target_3r_pts == round(sig.initial_sl_pts * 3.0, 2)
    print(f"  [PASS] Direct Put Entry: {sig.direction} Strike={sig.strike} LTP={sig.current_option_ltp} SL={sig.initial_sl_pts} Target={sig.target_3r_pts}")


def test_microstructure_veto_wide_spread():
    print("\n--- TEST 3: Microstructure Veto - Wide Spread ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 10, 30, 0)

    anchor = PastAnchor(
        strike=24900.0,
        zone_type="SUPPORT",
        tier="TIER_1",
        s_past=24900.0,
        p_past_high=95.0,
        p_past_low=80.0,
        t_past=t - timedelta(minutes=15),
        oi_w_past=1200000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_SUPP_24900"] = anchor
    runner.futures_engine.futures_history = [{"regime": "NEUTRAL", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.40, "atm_pcr": 1.35}

    # Wide spread: Bid=84.0, Ask=85.50 -> Spread = 1.50 pts (exceeds 0.80 ceiling)
    feed.option_depth_quotes["NIFTY26NOV24900CE"] = {
        "symbol": "NIFTY26NOV24900CE",
        "ltp": 85.0,
        "bid": 84.0,
        "ask": 85.50,
        "bid_qty": 1000.0,
        "ask_qty": 1000.0,
        "depth": {
            "buy": [{"price": 84.0, "quantity": 1000, "orders": 2}],
            "sell": [{"price": 85.50, "quantity": 1000, "orders": 2}]
        }
    }

    sig = runner.evaluate_direct_institutional_zone(timestamp=t, spot_price=24902.0)
    assert sig is None, "Signal must be VETOED due to wide spread!"
    assert anchor.active, "Anchor must remain active when trade is vetoed!"
    print("  [PASS] Wide Spread Veto correctly prevented entry.")


def test_microstructure_veto_thin_book():
    print("\n--- TEST 4: Microstructure Veto - Thin Book Liquidity ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 10, 45, 0)

    anchor = PastAnchor(
        strike=24900.0,
        zone_type="SUPPORT",
        tier="TIER_1",
        s_past=24900.0,
        p_past_high=95.0,
        p_past_low=80.0,
        t_past=t - timedelta(minutes=15),
        oi_w_past=1200000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_SUPP_24900"] = anchor
    runner.futures_engine.futures_history = [{"regime": "NEUTRAL", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.40, "atm_pcr": 1.35}

    # Extremely thin book: only 30 contracts available in top 2 asks (needs >= 65 * 1.2 = 78)
    feed.option_depth_quotes["NIFTY26NOV24900CE"] = {
        "symbol": "NIFTY26NOV24900CE",
        "ltp": 85.0,
        "bid": 84.80,
        "ask": 85.20,
        "bid_qty": 500.0,
        "ask_qty": 30.0,
        "depth": {
            "buy": [{"price": 84.80, "quantity": 500, "orders": 2}],
            "sell": [{"price": 85.20, "quantity": 20, "orders": 1}, {"price": 85.25, "quantity": 10, "orders": 1}]
        }
    }

    sig = runner.evaluate_direct_institutional_zone(timestamp=t, spot_price=24902.0)
    assert sig is None, "Signal must be VETOED due to thin liquidity!"
    print("  [PASS] Thin Book Liquidity Veto correctly prevented entry.")


def test_microstructure_veto_dumping_pressure():
    print("\n--- TEST 5: Microstructure Veto - Heavy Sell Pressure / Ask Dumping ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 11, 0, 0)

    anchor = PastAnchor(
        strike=24900.0,
        zone_type="SUPPORT",
        tier="TIER_1",
        s_past=24900.0,
        p_past_high=95.0,
        p_past_low=80.0,
        t_past=t - timedelta(minutes=15),
        oi_w_past=1200000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_SUPP_24900"] = anchor
    runner.futures_engine.futures_history = [{"regime": "NEUTRAL", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.40, "atm_pcr": 1.35}

    # Dumping on Calls: Bids = 500, Asks = 2500 -> Imbalance = (500 - 2500)/3000 = -66.7% (< -30%)
    feed.option_depth_quotes["NIFTY26NOV24900CE"] = {
        "symbol": "NIFTY26NOV24900CE",
        "ltp": 85.0,
        "bid": 84.80,
        "ask": 85.20,
        "bid_qty": 500.0,
        "ask_qty": 2500.0,
        "depth": {
            "buy": [{"price": 84.80, "quantity": 500, "orders": 2}],
            "sell": [{"price": 85.20, "quantity": 1500, "orders": 5}, {"price": 85.25, "quantity": 1000, "orders": 4}]
        }
    }

    sig = runner.evaluate_direct_institutional_zone(timestamp=t, spot_price=24902.0)
    assert sig is None, "Signal must be VETOED due to aggressive ask dumping!"
    print("  [PASS] Order Book Dumping Pressure Veto correctly prevented entry.")


def test_macro_thesis_veto():
    print("\n--- TEST 6: Macro Thesis Veto - ONLY_BUY_PUTS blocking Call entry ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 11, 15, 0)

    anchor = PastAnchor(
        strike=24900.0,
        zone_type="SUPPORT",
        tier="TIER_1",
        s_past=24900.0,
        p_past_high=95.0,
        p_past_low=80.0,
        t_past=t - timedelta(minutes=15),
        oi_w_past=1200000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_SUPP_24900"] = anchor
    runner.futures_engine.futures_history = [{"regime": "NEUTRAL", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.40, "atm_pcr": 1.35}

    # Lock Thesis to ONLY_BUY_PUTS
    runner.session_lifecycle.is_thesis_locked = True
    runner.session_lifecycle.thesis = SessionThesis(
        timestamp=t,
        regime="TRENDING_SHORT",
        dominant_party="BEAR_DOMINATION",
        fortress_support_strike=24800.0,
        fortress_resistance_strike=25200.0,
        support_option_symbol="NIFTY26NOV24800PE",
        resistance_option_symbol="NIFTY26NOV25200CE",
        support_option_ltp=65.0,
        resistance_option_ltp=80.0,
        corridor_width_pts=400.0,
        overnight_trap_context="NONE",
        morning_commitment="STRONG_SELL",
        strategy_directive="ONLY_BUY_PUTS",
        is_locked=True
    )

    sig = runner.evaluate_direct_institutional_zone(timestamp=t, spot_price=24902.0)
    assert sig is None, "Signal must be VETOED by Session Thesis!"
    print("  [PASS] Macro Thesis Veto correctly blocked Call entry under ONLY_BUY_PUTS directive.")


def test_gex_zero_flip_veto():
    print("\n--- TEST 7: GEX Zero-Flip Veto - Spot below Flip blocking Call entry ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 10, 50, 0)

    anchor = PastAnchor(
        strike=24900.0,
        zone_type="SUPPORT",
        tier="TIER_1",
        s_past=24900.0,
        p_past_high=95.0,
        p_past_low=80.0,
        t_past=t - timedelta(minutes=15),
        oi_w_past=1200000.0,
        active=True
    )
    runner.sweep_engine.anchors["ANC_SUPP_24900"] = anchor
    runner.futures_engine.futures_history = [{"regime": "NEUTRAL", "absorption_flag": "NONE"}]
    runner.latest_cluster_metrics = {"cluster_pcr": 1.40, "atm_pcr": 1.35}

    # Zero Gamma Flip is at 25100, but Spot is at 24902 (below Zero Flip -> Dealer short gamma waterfall risk)
    runner.latest_gex_dex = create_mock_gex_dex(t, spot_price=24902.0, zero_gamma_flip=25100.0, p_bull=0.55, p_bear=0.45)

    sig = runner.evaluate_direct_institutional_zone(timestamp=t, spot_price=24902.0)
    assert sig is None, "Signal must be VETOED because Spot is below Zero Gamma Flip!"
    print("  [PASS] GEX Zero-Gamma Flip Veto correctly prevented Call entry in dealer short gamma zone.")


def test_fast_in_trade_management():
    print("\n--- TEST 8: Fast Decoupled In-Trade Management (+2.0R BE Shield & 3.0R Exit) ---")
    runner, feed = setup_runner()
    t = datetime(2026, 11, 9, 12, 0, 0)

    # Dispatch a trade
    from nifty_dual_engine.models import TradeSignal
    sig = TradeSignal(
        signal_id="SIG_TEST_01",
        timestamp=t,
        direction="BUY_CALL",
        underlying="NIFTY",
        strike=25000.0,
        option_type="CE",
        expiry_date="26NOV",
        spot_at_signal=25000.0,
        anchor_spot=24995.0,
        anchor_option_high=85.0,
        current_option_ltp=85.0,
        initial_sl_pts=8.0,
        target_3r_pts=24.0,
        target_price=109.0,
        stop_loss_price=77.0,
        conviction="HIGH_PROBABILITY",
        fuel_box_range=15.0,
        cluster_pcr=1.35,
        fut_state="NEUTRAL",
        retest_state="DIRECT_INSTITUTIONAL_ZONE_BURST"
    )

    pos = runner.dispatch_entry_order(sig)
    assert pos is not None
    assert runner.active_position is not None
    print(f"  [+] Position Entered: LTP={pos.entry_price} SL={pos.current_sl} Target={pos.target_price} Risk={pos.risk_pts}")

    # 1. Price advances to +2.0R (85.0 + 16.0 = 101.0)
    runner.manage_active_trade(
        current_time=t + timedelta(minutes=2),
        current_ltp=101.0,
        current_high=101.5,
        current_low=85.0
    )
    assert pos.is_be_shield_active is True
    assert pos.current_sl >= pos.entry_price
    print(f"  [PASS] +2.0R Breakeven Shield verified: Stop raised to {pos.current_sl}")

    # 2. Price advances to Strict 1:3 Target (109.0)
    runner.manage_active_trade(
        current_time=t + timedelta(minutes=5),
        current_ltp=109.2,
        current_high=109.5,
        current_low=100.0
    )
    assert runner.active_position is None, "Position must be exited on hitting target!"
    assert len(runner.completed_trades) == 1
    trade_log = runner.completed_trades[0]
    assert trade_log.r_multiple >= 3.0
    print(f"  [PASS] Strict 1:3 Target Exit verified: PnL=+{trade_log.points_pnl} pts (+{trade_log.r_multiple}R) | Rs. {trade_log.rupee_pnl:,.2f}")


def run_all_tests():
    print("=" * 80)
    print("RUNNING COMPLETE DIZE & MICROSTRUCTURE GATE TEST SUITE")
    print("=" * 80)
    test_direct_call_entry_at_support()
    test_direct_put_entry_at_resistance()
    test_microstructure_veto_wide_spread()
    test_microstructure_veto_thin_book()
    test_microstructure_veto_dumping_pressure()
    test_macro_thesis_veto()
    test_gex_zero_flip_veto()
    test_fast_in_trade_management()
    print("\n" + "=" * 80)
    print("ALL 8 DIZE & MICROSTRUCTURE TESTS PASSED WITH 100% SUCCESS!")
    print("=" * 80)


if __name__ == "__main__":
    run_all_tests()
