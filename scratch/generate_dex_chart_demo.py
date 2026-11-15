# -*- coding: utf-8 -*-
"""
HP Algo - Generates Interactive Macro DEX vs. Price Action Chart Demo
Simulates a realistic intraday NIFTY session showing:
  1. Opening baseline & morning test of support
  2. Bullish Absorption at Fortress Support (Floor Defense)
  3. True Bullish Expansion Rally (+150 pts)
  4. Midday Balanced Chop
  5. Bearish Absorption (Bull Trap at Fortress Resistance)
  6. Reversal Cascade
Outputs an interactive Plotly HTML dashboard.
"""

import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../strategies/scripts/nifty_dual_engine")))

from strategies.scripts.nifty_dual_engine.config import EngineConfig
from strategies.scripts.nifty_dual_engine.dex_macro_engine import MacroDEXEngine
from strategies.scripts.nifty_dual_engine.dex_visualizer import generate_dex_interactive_dashboard


def generate_session_simulation():
    config = EngineConfig()
    engine = MacroDEXEngine(config)

    start_time = datetime(2026, 11, 15, 9, 15, 0)
    current_time = start_time
    spot = 24500.0

    # Base Option Chain
    strikes = [24200 + i * 50 for i in range(15)]
    base_chain = {}
    for k in strikes:
        base_chain[k] = {
            "strike": float(k),
            "ce": {"oi": 2500000.0, "ltp": max(10.0, 200.0 - (k - 24500.0) * 0.45), "iv": 14.5},
            "pe": {"oi": 2500000.0, "ltp": max(10.0, 200.0 + (k - 24500.0) * 0.45), "iv": 14.5}
        }

    # Fortresses
    base_chain[24400]["pe"]["oi"] = 6500000.0 # Heavy Fortress Support
    base_chain[24700]["ce"]["oi"] = 7000000.0 # Heavy Fortress Resistance

    # Phases of the Day:
    # Phase 1: 09:15 - 09:45: Drop from 24500 to 24430. Put writers inject 1,500,000 PE OI at 24400-24450 (Bullish Absorption)
    # Phase 2: 09:48 - 11:30: Rally from 24430 to 24650. Put writers chase upwards (+2,000,000 PE OI across 24500-24600) (True Bullish Expansion)
    # Phase 3: 11:33 - 12:45: Chop between 24630 and 24650 (Balanced Chop)
    # Phase 4: 12:48 - 13:30: Spike to 24710 (breaking past 24700). Call writers aggressively dump 2,500,000 CE OI at 24700 (Bearish Absorption / Bull Trap)
    # Phase 5: 13:33 - 15:15: Reversal cascade from 24710 back to 24560 (Put writers unwind, Call writers press)

    trajectory = [
        # (duration_bars, target_spot, ce_oi_delta_map, pe_oi_delta_map)
        # Phase 1: Support Test & Absorption
        (10, 24430.0, {}, {24400: 180000.0, 24450: 150000.0}),
        # Phase 2: True Bullish Expansion Rally
        (35, 24650.0, {24500: -80000.0, 24550: -50000.0}, {24500: 120000.0, 24550: 140000.0, 24600: 110000.0}),
        # Phase 3: Midday Chop
        (25, 24640.0, {}, {}),
        # Phase 4: Spike to Resistance & Bearish Absorption (Bull Trap)
        (14, 24710.0, {24700: 220000.0, 24750: 150000.0}, {}),
        # Phase 5: Reversal Cascade
        (35, 24560.0, {24650: 110000.0, 24600: 130000.0}, {24650: -100000.0, 24600: -90000.0})
    ]

    print("[*] Generating intraday simulation trajectory...")
    for n_bars, tgt_spot, ce_deltas, pe_deltas in trajectory:
        spot_step = (tgt_spot - spot) / n_bars
        for _ in range(n_bars):
            spot += spot_step
            current_time += timedelta(minutes=3)

            # Apply incremental OI changes
            for k, d_ce in ce_deltas.items():
                if k in base_chain:
                    base_chain[k]["ce"]["oi"] += d_ce
            for k, d_pe in pe_deltas.items():
                if k in base_chain:
                    base_chain[k]["pe"]["oi"] += d_pe

            chain_list = list(base_chain.values())
            engine.update_3m_snapshot(
                timestamp=current_time,
                spot_price=round(spot, 2),
                option_chain=chain_list,
                dte_days=4.0
            )

    print(f"[+] Simulation complete. Total 3M Snapshots: {len(engine.history)}")
    out_file = os.path.abspath("scratch/dex_price_action_chart.html")
    generate_dex_interactive_dashboard(
        snapshots=engine.history,
        output_html_path=out_file,
        title="NIFTY Dual-Engine: Macro DEX Capital Deployment & Absorption Map (Intraday Action)"
    )
    print(f"[+] Interactive Dashboard successfully generated: {out_file}")
    return out_file


if __name__ == "__main__":
    generate_session_simulation()
