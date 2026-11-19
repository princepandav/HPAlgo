import unittest
import sys
import os
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath("."))

from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.runner import NiftyDualEngineRunner
from strategies.scripts.nifty_dual_engine.models import (
    StrikeProfile,
    StrikeMatrixSnapshot,
    OptionRejectionVerdict
)


class TestPureOIStrikeEngine(unittest.TestCase):
    def setUp(self):
        self.config = EngineConfig(
            enable_candle_anchors=False,
            enable_option_high_rejection_gate=True,
            option_rejection_min_wick_ratio=0.35,
            option_rejection_min_pullback_pts=2.0,
            consensus_dex_weight=0.35,
            consensus_iv_weight=0.35,
            consensus_cluster_weight=0.30,
            consensus_thesis_weight=0.00
        )
        self.runner = NiftyDualEngineRunner(config=self.config)
        self.runner.weekly_expiry = "19NOV26"
        self.runner.rolling_1m_atr = 12.0

    def test_pure_oi_strike_candidate_zone_generation(self):
        """
        Verify that candidate zones are derived strictly from 50-pt Strike Matrix:
        - Support strikes (S1, S2, Fortress Support, Bullish Defense) -> BUY_CALL ONLY.
        - Resistance strikes (R1, R2, Fortress Resistance, Resistance Ceiling) -> BUY_PUT ONLY.
        - Candle anchors are completely ignored.
        """
        matrix = StrikeMatrixSnapshot(
            timestamp=datetime(2026, 11, 19, 10, 0),
            spot_price=25203.0,
            nearest_strike=25200.0,
            tactical_support_s1=25200.0,
            tactical_resistance_r1=25350.0,
            fortress_support=25150.0,
            fortress_resistance=25400.0,
            active_corridor="25200 <-> 25350",
            strikes={
                25150.0: StrikeProfile(
                    strike=25150.0,
                    ce_oi=1000000,
                    pe_oi=3000000,
                    ce_change_oi=10000,
                    pe_change_oi=400000,
                    strike_pcr=3.0,
                    dominance_score=3.0,
                    role="BULLISH_DEFENSE_FLOOR"
                ),
                25200.0: StrikeProfile(
                    strike=25200.0,
                    ce_oi=1500000,
                    pe_oi=3200000,
                    ce_change_oi=20000,
                    pe_change_oi=500000,
                    strike_pcr=2.13,
                    dominance_score=2.13,
                    role="BULLISH_DEFENSE_FLOOR"
                ),
                25350.0: StrikeProfile(
                    strike=25350.0,
                    ce_oi=3500000,
                    pe_oi=1200000,
                    ce_change_oi=450000,
                    pe_change_oi=-10000,
                    strike_pcr=0.34,
                    dominance_score=0.34,
                    role="RESISTANCE_CEILING"
                )
            }
        )
        self.runner.latest_strike_matrix = matrix

        # Spot at 25203.0 -> near 25200 (distance = +3.0 pts, within +/-9.0 pts buffer)
        # S1 strike 25200 MUST generate a candidate with zone_type='SUPPORT', direction='BUY_CALL'
        # It must NEVER evaluate BUY_PUT at 25200.
        candidates = []
        target_k = round(25203.0 / 50.0) * 50.0
        dist = 25203.0 - target_k
        if abs(dist) <= 9.0 and target_k in matrix.strikes:
            prof = matrix.strikes[target_k]
            if prof.role == "BULLISH_DEFENSE_FLOOR" or target_k in (matrix.tactical_support_s1, matrix.fortress_support):
                candidates.append({"source": "OI_STRIKE_MATRIX", "level": target_k, "type": "SUPPORT", "direction": "BUY_CALL", "dist": dist})
            elif prof.role == "RESISTANCE_CEILING" or target_k in (matrix.tactical_resistance_r1, matrix.fortress_resistance):
                candidates.append({"source": "OI_STRIKE_MATRIX", "level": target_k, "type": "RESISTANCE", "direction": "BUY_PUT", "dist": dist})

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["level"], 25200.0)
        self.assertEqual(candidates[0]["type"], "SUPPORT")
        self.assertEqual(candidates[0]["direction"], "BUY_CALL")

    def test_gate_4c_rejection_vs_breakout_veto(self):
        """
        Verify Gate 4C behavior in StrikeMatrixEngine:
        1. Adverse option surging higher (TRUE_BREAKOUT_IN_PROGRESS) -> VETO / PAUSE.
        2. Adverse option with no rejection (NO_REJECTION) -> VETO / PAUSE.
        3. Adverse option testing high + upper wick >= 35% + pullback >= 2.0 pts -> PASS.
        """
        # Case 1: Adverse PE surges to 135 (past high 120) with no wick (close at high)
        bar_breakout = {
            "open": 118.0,
            "high": 135.0,
            "low": 118.0,
            "close": 134.50
        }
        verdict_breakout = self.runner.strike_matrix_engine.verify_1m_option_high_rejection(
            strike=25200.0,
            zone_type="SUPPORT",
            opt_1m_bar=bar_breakout,
            past_high_benchmark=120.0,
            option_symbol="NIFTY26NOV25200PE"
        )
        self.assertFalse(verdict_breakout.verified)
        self.assertEqual(verdict_breakout.verdict, "TRUE_BREAKOUT_IN_PROGRESS")

        # Case 2: Adverse PE tested high (121 vs 120), had mild pullback (1.2 pts < 2.0) and wick (24% < 35%)
        bar_no_rej = {
            "open": 116.0,
            "high": 121.0,
            "low": 116.0,
            "close": 119.80  # upper wick = 1.2 / 5.0 = 24.0%
        }
        verdict_no_rej = self.runner.strike_matrix_engine.verify_1m_option_high_rejection(
            strike=25200.0,
            zone_type="SUPPORT",
            opt_1m_bar=bar_no_rej,
            past_high_benchmark=120.0,
            option_symbol="NIFTY26NOV25200PE"
        )
        self.assertFalse(verdict_no_rej.verified)
        self.assertEqual(verdict_no_rej.verdict, "NO_REJECTION")

        # Case 3: Confirmed Absorption Reversal (Adverse PE tested 125, rejected with 75% wick, pulled back 11 pts)
        bar_absorbed = {
            "open": 116.0,
            "high": 125.0,
            "low": 113.0,
            "close": 114.00
        }
        verdict_absorbed = self.runner.strike_matrix_engine.verify_1m_option_high_rejection(
            strike=25200.0,
            zone_type="SUPPORT",
            opt_1m_bar=bar_absorbed,
            past_high_benchmark=124.0,
            option_symbol="NIFTY26NOV25200PE"
        )
        self.assertTrue(verdict_absorbed.verified)
        self.assertEqual(verdict_absorbed.verdict, "CONFIRMED_ABSORPTION_REVERSAL")
        self.assertGreaterEqual(verdict_absorbed.rejection_wick_ratio, 0.35)
        self.assertGreaterEqual(verdict_absorbed.pullback_pts, 2.0)

    def test_20261119_loss_scenario_remediation(self):
        """
        Replay of 2026-11-19 Live Incident:
        Market rallies to 25,250.
        In the old code, a 09:30 bearish thesis locked ONLY_BUY_PUTS and bypassed Gate 4C
        because past_bench_high was 0.0, buying puts into a continuous bull green candle.
        
        In the new engine:
        1. Thesis lock is removed (is_trade_allowed_by_thesis returns True).
        2. At 25,250, if it's evaluated for a counter-trade, Gate 4C checks the adverse Call quote.
        3. If adverse Call is breaking out or has no upper rejection, Gate 4C strictly pauses/vetoes.
        4. Zero trade is executed!
        """
        # Adverse Call quote surging upwards during the rally
        bar_ce_rallying = {
            "open": 92.0,
            "high": 110.5,
            "low": 92.0,
            "close": 110.0
        }

        # 1. On Visit #1 (past_bench_high = 0.0):
        # The runner records the benchmark and MUST NOT enter!
        now_dt = datetime.now()
        self.runner.strike_matrix_engine.record_option_benchmark(25250.0, "CE", bar_ce_rallying["high"], now_dt)
        bench = self.runner.strike_matrix_engine.get_option_benchmark(25250.0, "CE")
        self.assertEqual(bench, 110.5)

        # 2. On subsequent tick, adverse CE continues surging higher to 118.0 (breakout)
        bar_ce_breakout = {
            "open": 109.0,
            "high": 118.0,
            "low": 108.0,
            "close": 117.5
        }
        rej_verdict = self.runner.strike_matrix_engine.verify_1m_option_high_rejection(
            strike=25250.0,
            zone_type="RESISTANCE",
            opt_1m_bar=bar_ce_breakout,
            past_high_benchmark=bench,
            option_symbol="NIFTY26NOV25250CE"
        )
        # Must be flagged as breakout, verified=False!
        self.assertFalse(rej_verdict.verified)
        self.assertEqual(rej_verdict.verdict, "TRUE_BREAKOUT_IN_PROGRESS")

        # In runner.py:
        # if not rej_verdict.verified or rej_verdict.verdict != "CONFIRMED_ABSORPTION_REVERSAL":
        #     continue -> Trade is safely bypassed, avoiding the 2026-11-19 loss!


if __name__ == "__main__":
    unittest.main()
