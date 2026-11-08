#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
HP Algo - NIFTY Quantitative Dual-Engine (Version 3.0)
Author & Lead Quant: Prince Pandav
Platform Entrypoint for HP Algo Web Dashboard (/python)

Runs as an isolated process managed by the HP Algo Python Strategy Manager.
Subprocess Environment Injections:
  - STRATEGY_ID: Injected by HP Algo host
  - STRATEGY_NAME: "NIFTY Quantitative Dual-Engine"
  - OPENALGO_API_KEY: Injected by HP Algo host for authenticated execution
  - OPENALGO_HOST / HOST_SERVER: Host URL (default: http://127.0.0.1:5000)
  - WEBSOCKET_URL: WebSocket streaming endpoint (default: ws://127.0.0.1:8765)
"""

import os
import sys
import signal
from pathlib import Path

# Add project root and strategy directory to sys.path
CURRENT_FILE = Path(__file__).resolve()
SCRIPTS_DIR = CURRENT_FILE.parent
HP_ALGO_ROOT = SCRIPTS_DIR.parent.parent

if str(HP_ALGO_ROOT) not in sys.path:
    sys.path.insert(0, str(HP_ALGO_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from nifty_dual_engine.config import EngineConfig
from nifty_dual_engine.data_feed import DualEngineDataFeed
from nifty_dual_engine.runner import NiftyDualEngineRunner


def main():
    # Ensure Windows console streams handle UTF-8 and ignore encoding errors gracefully
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    # Suppress verbose httpx request polling logs
    import logging
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    print("=" * 70, flush=True)
    print("HP ALGO: NIFTY QUANTITATIVE DUAL-ENGINE (VERSION 3.0)", flush=True)
    print("Author & Lead Quant: Prince Pandav", flush=True)
    print("Execution Timeframe: 3-Minute Strategic Regime + 1-Minute Retest Sweeps", flush=True)
    print("Target Asset: NIFTY 50 Index (Continuous Futures & Options)", flush=True)
    print("=" * 70, flush=True)

    # Read configuration from environment
    capital = float(os.getenv("STRATEGY_CAPITAL", "100000.0"))
    api_key = os.getenv("OPENALGO_API_KEY") or os.getenv("HP_ALGO_API_KEY", "")
    host = os.getenv("HOST_SERVER") or os.getenv("OPENALGO_HOST", "http://127.0.0.1:5000")
    ws_url = os.getenv("WEBSOCKET_URL", "ws://127.0.0.1:8765")

    print(f"[*] Initial Capital: Rs. {capital:,.2f}", flush=True)
    print(f"[*] Host Server: {host}", flush=True)
    print(f"[*] API Key Present: {'Yes' if api_key else 'No (Running in Simulation/Sandbox)'}", flush=True)

    config = EngineConfig(initial_capital=capital)
    data_feed = DualEngineDataFeed(api_key=api_key, host=host, ws_url=ws_url, config=config)
    runner = NiftyDualEngineRunner(config=config, data_feed=data_feed)

    # Signal handler for graceful stop from web dashboard
    def handle_shutdown(signum, frame):
        print(f"\n[!] Received stop signal ({signum}). Initiating graceful square-off...", flush=True)
        runner.is_running = False
        if runner.active_position and runner.active_position.active:
            print(f"[!] Squaring off open position {runner.active_position.symbol}...", flush=True)
            runner.manage_active_trade(
                runner.active_position.entry_time,
                runner.active_position.entry_price,
                runner.active_position.entry_price,
                runner.active_position.entry_price
            )
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    # Run the continuous live trading loop
    runner.run_live_loop()


if __name__ == "__main__":
    main()

