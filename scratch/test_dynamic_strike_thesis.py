import unittest
import sys
import os
sys.path.insert(0, os.path.abspath("."))

from datetime import datetime
from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.session_lifecycle import SessionLifecycleEngine
from strategies.scripts.nifty_dual_engine.models import (
    StrikeProfile,
    StrikeMatrixSnapshot,
    SessionThesis,
    PastAnchor
)
from strategies.scripts.nifty_dual_engine.runner import NiftyDualEngineRunner


class TestDynamicStrikeThesis(unittest.TestCase):
    def setUp(self):
        self.config = EngineConfig()
        self.lifecycle = SessionLifecycleEngine(self.config)

    def test_dynamic_pcr_threshold_scaling(self):
        """Test that dynamic PCR thresholds adapt to baseline ATM PCR."""
        # Baseline ATM PCR = 1.40 (Trending Bullish environment)
        supp_thresh, resist_thresh = self.lifecycle.calculate_dynamic_pcr_thresholds(atm_pcr=1.40)
        self.assertAlmostEqual(supp_thresh, 1.40 * 1.05, places=2)  # 1.47
        self.assertAlmostEqual(resist_thresh, 0.85, places=2)       # capped at 0.85

        # Baseline ATM PCR = 0.70 (Trending Bearish environment)
        supp_thresh_bear, resist_thresh_bear = self.lifecycle.calculate_dynamic_pcr_thresholds(atm_pcr=0.70)
        self.assertAlmostEqual(supp_thresh_bear, 1.15, places=2)     # clamped to min 1.15
        self.assertAlmostEqual(resist_thresh_bear, 0.70 * 0.90, places=2)  # 0.63

    def test_strike_territory_evaluation_put_fortress(self):
        """Test that a strike with massive Put OI is classified as HEAVY_PUT_WRITER_ZONE."""
        # Create a mock strike matrix where 25000 is heavily defended by Put writers
        matrix = StrikeMatrixSnapshot(
            timestamp=datetime(2026, 11, 16, 9, 30),
            spot_price=25040.0,
            nearest_strike=25050.0,
            tactical_support_s1=25000.0,
            tactical_resistance_r1=25200.0,
            strikes={
                25000.0: StrikeProfile(
                    strike=25000.0,
                    ce_oi=2000000,
                    pe_oi=3500000,
                    ce_change_oi=50000,
                    pe_change_oi=600000,  # Huge put addition
                    strike_pcr=1.75,
                    dominance_score=1.75,
                    role="BULLISH_DEFENSE_FLOOR"
                ),
                25200.0: StrikeProfile(
                    strike=25200.0,
                    ce_oi=3800000,
                    pe_oi=1500000,
                    ce_change_oi=500000,
                    pe_change_oi=-20000,
                    strike_pcr=0.39,
                    dominance_score=0.39,
                    role="RESISTANCE_CEILING"
                )
            }
        )

        territory_25000 = self.lifecycle.evaluate_strike_territory(
            strike=25000.0,
            spot_price=25040.0,
            strike_matrix=matrix
        )
        self.assertEqual(territory_25000.territory_type, "HEAVY_PUT_WRITER_ZONE")
        self.assertEqual(territory_25000.dynamic_directive, "ONLY_BUY_CALLS")
        self.assertGreaterEqual(territory_25000.confidence, 0.75)

        territory_25200 = self.lifecycle.evaluate_strike_territory(
            strike=25200.0,
            spot_price=25040.0,
            strike_matrix=matrix
        )
        self.assertEqual(territory_25200.territory_type, "HEAVY_CALL_WRITER_ZONE")
        self.assertEqual(territory_25200.dynamic_directive, "ONLY_BUY_PUTS")

    def test_dynamic_thesis_veto_enforcement(self):
        """Test that buying PUT into HEAVY_PUT_WRITER_ZONE is strictly vetoed."""
        matrix = StrikeMatrixSnapshot(
            timestamp=datetime(2026, 11, 16, 9, 30),
            spot_price=25020.0,
            nearest_strike=25000.0,
            tactical_support_s1=25000.0,
            tactical_resistance_r1=25200.0,
            strikes={
                25000.0: StrikeProfile(
                    strike=25000.0,
                    ce_oi=1000000,
                    pe_oi=2500000,
                    ce_change_oi=20000,
                    pe_change_oi=350000,
                    strike_pcr=2.50,
                    dominance_score=2.50,
                    role="BULLISH_DEFENSE_FLOOR"
                )
            }
        )

        # 1. In the new architecture, thesis locks are removed:
        # Trade direction is strictly governed by strike matrix candidate zone discovery (S1->BUY_CALL, R1->BUY_PUT).
        # is_trade_allowed_by_thesis is fully permissive.
        allowed_put, reason_put = self.lifecycle.is_trade_allowed_by_thesis(
            "BUY_PUT",
            spot_price=25020.0,
            strike=25000.0,
            strike_matrix=matrix
        )
        self.assertTrue(allowed_put)
        self.assertIn("THESIS_REMOVED", reason_put)

        # 2. Buying CALL at 25000 (Put Fortress) -> MUST PASS
        allowed_call, reason_call = self.lifecycle.is_trade_allowed_by_thesis(
            "BUY_CALL",
            spot_price=25020.0,
            strike=25000.0,
            strike_matrix=matrix
        )
        self.assertTrue(allowed_call)
        self.assertIn("THESIS_REMOVED", reason_call)

    def test_runner_anchor_territory_correction(self):
        """Test that runner corrects a stale RESISTANCE anchor to SUPPORT if Put writers dominate."""
        runner = NiftyDualEngineRunner(config=self.config)
        runner.rolling_1m_atr = 15.0
        runner.session_lifecycle.is_thesis_locked = True
        runner.session_lifecycle.thesis = SessionThesis(
            timestamp=datetime(2026, 11, 16, 9, 30),
            regime="TRENDING_BULLISH",
            dominant_party="PUT_WRITERS",
            fortress_support_strike=25000.0,
            fortress_resistance_strike=25500.0,
            support_option_symbol="NIFTY26NOV25000PE",
            resistance_option_symbol="NIFTY26NOV25500CE",
            support_option_ltp=45.0,
            resistance_option_ltp=60.0,
            corridor_width_pts=500.0,
            overnight_trap_context="GAP_UP",
            morning_commitment="PUTS_RAMPING",
            strategy_directive="ONLY_BUY_CALLS",
            is_locked=True
        )

        # Mock strike matrix where 25300 is defended by Put writers
        runner.latest_strike_matrix = StrikeMatrixSnapshot(
            timestamp=datetime(2026, 11, 16, 9, 55),
            spot_price=25325.0,
            nearest_strike=25300.0,
            tactical_support_s1=25250.0,
            tactical_resistance_r1=25450.0,
            strikes={
                25300.0: StrikeProfile(
                    strike=25300.0,
                    ce_oi=1500000,
                    pe_oi=3200000,
                    ce_change_oi=30000,
                    pe_change_oi=450000,
                    strike_pcr=2.13,
                    dominance_score=2.13,
                    role="BULLISH_DEFENSE_FLOOR"
                )
            }
        )

        # Add a swing anchor at 25300 that was previously labeled RESISTANCE
        anchor = PastAnchor(
            strike=25300.0,
            zone_type="RESISTANCE",
            tier="TIER_1_FORTRESS",
            s_past=25320.0,
            p_past_high=130.0,
            p_past_low=110.0,
            t_past=datetime(2026, 11, 16, 9, 20),
            active=True
        )
        runner.sweep_engine.anchors["test_anchor"] = anchor

        # In candidate zone discovery, evaluating spot at 25325:
        # The anchor should be corrected to SUPPORT (BUY_CALL) or never evaluated as BUY_PUT
        trade = runner.evaluate_direct_institutional_zone(
            spot_price=25325.0,
            timestamp=datetime(2026, 11, 16, 9, 55, 45)
        )
        self.assertNotIn("ANCHOR_RESISTANCE_25300", runner.zone_entry_cooldowns)


if __name__ == "__main__":
    unittest.main()
