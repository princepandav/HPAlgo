# -*- coding: utf-8 -*-
"""
Unit Test Suite for NIFTY Quantitative Dual-Engine Core Modules
Author & Lead Quant: Prince Pandav
"""

import sys
from pathlib import Path
from datetime import datetime, time as dt_time, timedelta

# Ensure package directory is in sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from nifty_dual_engine import (
    EngineConfig,
    PriceOISnapshot,
    PastAnchor,
    ConsolidationBox,
    TradePosition,
    DayState,
    TradeSignal,
    FuturesPriceOIEngine,
    ConsolidationFuelEngine,
    MultiStrikeClusterEngine,
    RetestSweepEngine,
    InstitutionalRiskEngine,
    DualEngineDataFeed
)


def run_all_tests():
    print("=" * 70)
    print("HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE MODULES TEST SUITE")
    print("Author & Lead Quant: Prince Pandav")
    print("=" * 70)

    # 1. Test Config
    cfg = EngineConfig()
    assert cfg.symbol == "NIFTY"
    assert cfg.pure_strict_3r_mode is True
    assert cfg.trail_milestone_r == 3.0
    assert cfg.be_trigger_r == 2.0
    assert cfg.min_sl_floor_pts == 4.5
    assert cfg.max_option_sl_ceiling_pts == 16.0
    print("[PASS] 1. EngineConfig loaded with production parameters.")

    # 2. Test Futures Engine 4-Quadrant Matrix
    fut = FuturesPriceOIEngine()
    fut.reset_session(opening_price=24480.0, opening_oi=1000000.0)

    # Long Buildup: dP > 0 (24500 vs 24480), dOI > 0 (1050000 vs 1000000)
    s1 = fut.update(datetime(2026, 11, 3, 9, 18), 24500.0, 1050000.0)
    assert s1["regime"] == "LONG_BUILDUP"
    assert fut.is_support_qualified(s1["regime"]) is True

    # Long Unwinding: dP < 0, dOI < 0 (Collapsing Floor)
    s2 = fut.update(datetime(2026, 11, 3, 9, 21), 24450.0, 1020000.0)
    assert s2["regime"] == "LONG_UNWINDING"
    assert fut.is_support_qualified(s2["regime"]) is False, "Long Unwinding must VETO Call support!"
    print("[PASS] 2. FuturesPriceOIEngine 4-Quadrant & Collapsing Floor Veto verified.")

    # 3. Test Consolidation Fuel Engine
    fuel = ConsolidationFuelEngine(cfg)
    fuel.reset_session()
    t0 = datetime(2026, 11, 3, 9, 30)
    for i in range(5):
        # Coiling in 24480 - 24500 (range = 20 pts <= 25 pts)
        fuel.update(t0 + timedelta(minutes=3 * i), 24485.0, 24500.0, 24480.0, 24490.0, "SHORT_BUILDUP", 1000.0)

    box = fuel.current_box
    assert box.is_fuel_sufficient is True
    assert box.range_pts == 20.0
    assert box.short_buildup_count == 5
    chk = fuel.verify_sweep_fuel(24475.0, "SUPPORT")
    assert chk["approved"] is True
    print(f"[PASS] 3. ConsolidationFuelEngine verified (Range = {box.range_pts} pts, Sufficient = {box.is_fuel_sufficient}).")

    # 4. Test Multi-Strike Cluster Engine
    cluster = MultiStrikeClusterEngine(cfg)
    cluster.reset_session()
    # Baseline opening OI recorded at 09:15
    for s in [24400.0, 24450.0, 24500.0, 24550.0, 24600.0]:
        cluster.session_open_oi[(s, "PE")] = 250000.0
        cluster.session_open_oi[(s, "CE")] = 200000.0

    chain = [
        {"strike": 24400.0, "ce": {"ltp": 200.0, "oi": 100000.0}, "pe": {"ltp": 40.0, "oi": 300000.0}},
        {"strike": 24450.0, "ce": {"ltp": 160.0, "oi": 150000.0}, "pe": {"ltp": 60.0, "oi": 400000.0}},
        {"strike": 24500.0, "ce": {"ltp": 110.0, "oi": 200000.0}, "pe": {"ltp": 90.0, "oi": 500000.0}},  # ATM
        {"strike": 24550.0, "ce": {"ltp": 75.0, "oi": 250000.0}, "pe": {"ltp": 130.0, "oi": 350000.0}},
        {"strike": 24600.0, "ce": {"ltp": 50.0, "oi": 300000.0}, "pe": {"ltp": 180.0, "oi": 200000.0}},
    ]
    m = cluster.calculate_cluster_metrics(24500.0, chain)
    assert m["cluster_pcr"] > 1.25, f"Expected PCR > 1.25, got {m['cluster_pcr']}"
    assert m["cluster_pe_cum_doi"] > 0, "Expected positive Put dOI"
    val = cluster.validate_option_dominance("SUPPORT", m)
    assert val["approved"] is True
    assert val["conviction"] == "HIGH_PROBABILITY"
    print(f"[PASS] 4. MultiStrikeClusterEngine verified (Cluster PCR = {m['cluster_pcr']:.2f}, Conviction = {val['conviction']}).")

    # 5. Test Sweep & Dynamic Discount Engine
    sweep = RetestSweepEngine(cfg)
    sweep.reset_session()
    # Anchor formed at 9:30 AM
    sweep.anchors["09:30_24500"] = PastAnchor(
        strike=24500.0,
        zone_type="SUPPORT",
        tier="TIER_1_FORTRESS",
        s_past=24500.0,
        p_past_high=120.0,
        p_past_low=90.0,
        t_past=datetime(2026, 11, 3, 9, 30),
        active=True
    )
    # Retest at 11:00 AM (90 mins later -> 4.5% theta decay -> adj high = 114.6)
    # 1m bar sweeps past 24500 to 24497 (3.0 pts penetration >= 2.0 pts)
    # Option LTP = 100 (raw discount = 20 pts >= 4.5 pts)
    # Rejection wick = close(24501) - low(24497) = 4.0 pts >= 2.0 pts
    res = sweep.evaluate_1m_retest_sweep(
        timestamp=datetime(2026, 11, 3, 11, 0),
        spot_1m_open=24503.0,
        spot_1m_high=24504.0,
        spot_1m_low=24497.0,
        spot_1m_close=24501.0,
        option_ltp=100.0,
        option_high=102.0,
        option_low=92.0,
        option_type="CE",
        current_strike=24500.0
    )
    assert len(res) == 1
    assert 4.5 <= res[0]["clamped_sl_pts"] <= 16.0
    assert res[0]["target_3r_pts"] == round(res[0]["clamped_sl_pts"] * 3.0, 2)
    print(f"[PASS] 5. RetestSweepEngine verified (Clamped SL = {res[0]['clamped_sl_pts']} pts, 3R Target = {res[0]['target_3r_pts']} pts).")

    # 6. Test Institutional Risk Engine (Pure 1:3 & BE Shield)
    risk = InstitutionalRiskEngine(cfg)
    pos_info = risk.calculate_position_size(100000.0, option_ltp=100.0, sl_pts=8.0, conviction="HIGH_PROBABILITY")
    assert pos_info["lots"] >= 1
    assert pos_info["risk_cash"] == 2000.0  # 2% of 100k
    print(f"[PASS] 6. InstitutionalRiskEngine Sizing verified: Lots = {pos_info['lots']}, Risk Cash = Rs. {pos_info['risk_cash']:.2f}.")

    # 7. Test DualEngineDataFeed (Multi-Stream Adapter)
    feed = DualEngineDataFeed(config=cfg)
    weekly_exp, monthly_exp = feed.get_active_expiries()
    assert weekly_exp is not None
    assert monthly_exp is not None
    spot_q = feed.get_spot_quote()
    assert spot_q["ltp"] > 0
    fut_q = feed.get_futures_quote()
    assert fut_q["ltp"] > 0 and fut_q["oi"] > 0
    u_ltp, o_chain = feed.get_option_chain(weekly_exp, strike_count=10, with_greeks=True)
    assert len(o_chain) >= 5
    assert "ce" in o_chain[0] and "pe" in o_chain[0]
    vix = feed.get_india_vix()
    assert vix > 0
    snap = feed.get_synchronous_market_snapshot(cluster_engine=cluster, futures_engine=fut)
    assert snap.spot_price > 0
    assert snap.fut_price > 0
    print(f"[PASS] 7. DualEngineDataFeed verified (Spot={snap.spot_price}, Fut={snap.fut_price}, Expiry={weekly_exp}, VIX={vix}).")

    # Simulate active trade lifecycle
    pos = TradePosition(
        trade_id=1,
        entry_time=datetime(2026, 11, 3, 11, 0),
        symbol="NIFTY05NOV2624500CE",
        underlying="NIFTY",
        strike=24500.0,
        option_type="CE",
        entry_price=100.0,
        initial_sl=92.0,
        current_sl=92.0,
        target_price=124.0,  # 8 pt risk -> 3R target = 124.0
        risk_pts=8.0,
        contracts=pos_info["contracts"],
        lots=pos_info["lots"],
        capital_committed=pos_info["capital_committed"]
    )

    # Trade rises to +1.0R (108.0) -> Action must be HOLD
    act1 = risk.evaluate_active_trade(pos, datetime(2026, 11, 3, 11, 5), 108.0, 108.0, 99.0)
    assert act1["action"] == "HOLD"

    # Trade rises to +2.0R (116.0) -> BE Shield activates (SL -> 101.20 via 1.2% dynamic cushion)
    act2 = risk.evaluate_active_trade(pos, datetime(2026, 11, 3, 11, 10), 116.0, 116.5, 106.0)
    assert act2["action"] == "MODIFY_SL"
    assert pos.is_be_shield_active is True
    assert pos.current_sl == 101.2, f"Expected 101.2, got {pos.current_sl}"
    print(f"[PASS] BE Shield Trigger at +2.0R verified: SL raised to {pos.current_sl:.2f}.")

    # Trade touches 3R Target (124.0) -> Clean 100% Exit
    act3 = risk.evaluate_active_trade(pos, datetime(2026, 11, 3, 11, 20), 124.0, 124.5, 115.0)
    assert act3["action"] == "EXIT"
    assert act3["reason"] == "3R_TARGET"
    assert act3["pnl_pts"] == 24.0
    assert act3["r_multiple"] == 3.0
    print(f"[PASS] Pure 1:3 Target Exit verified: Action = {act3['action']}, Reason = {act3['reason']}, PnL = +{act3['pnl_pts']} pts (+{act3['r_multiple']}R).")

    print("\n" + "=" * 70)
    print("ALL 6 NIFTY QUANTITATIVE DUAL-ENGINE CORE MODULE TESTS PASSED (100% OK)!")
    print("=" * 70)


if __name__ == "__main__":
    run_all_tests()
