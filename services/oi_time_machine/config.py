# -*- coding: utf-8 -*-
"""
Configuration for the Multi-Expiry OI Time Machine & Seller-Seated Strike State Machine.
Tuned for OpenAlgo SDK + Angel One SmartAPI constraints while remaining broker-portable.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict


INDEX_EXCHANGE_DEFAULTS: Dict[str, tuple[str, str]] = {
    # underlying -> (underlying_quote_exchange, options_exchange)
    "NIFTY": ("NSE_INDEX", "NFO"),
    "BANKNIFTY": ("NSE_INDEX", "NFO"),
    "FINNIFTY": ("NSE_INDEX", "NFO"),
    "MIDCPNIFTY": ("NSE_INDEX", "NFO"),
    "NIFTYNXT50": ("NSE_INDEX", "NFO"),
    "SENSEX": ("BSE_INDEX", "BFO"),
    "BANKEX": ("BSE_INDEX", "BFO"),
    "SENSEX50": ("BSE_INDEX", "BFO"),
}


def resolve_exchanges(underlying: str, exchange: str | None = None) -> tuple[str, str]:
    """Resolve (underlying_quote_exchange, options_exchange) from user input."""
    sym = (underlying or "NIFTY").strip().upper()
    if sym in INDEX_EXCHANGE_DEFAULTS and not exchange:
        return INDEX_EXCHANGE_DEFAULTS[sym]

    ex = (exchange or "").strip().upper()
    if sym in INDEX_EXCHANGE_DEFAULTS:
        def_u, def_o = INDEX_EXCHANGE_DEFAULTS[sym]
        if not ex or ex in (def_u, def_o):
            return def_u, def_o

    if ex in ("NSE", "NSE_INDEX"):
        return ex, "NFO"
    if ex in ("BSE", "BSE_INDEX"):
        return ex, "BFO"
    if ex == "NFO":
        return ("NSE_INDEX" if sym in INDEX_EXCHANGE_DEFAULTS else "NSE"), "NFO"
    if ex == "BFO":
        return ("BSE_INDEX" if sym in INDEX_EXCHANGE_DEFAULTS else "BSE"), "BFO"
    if ex in ("MCX", "CDS", "BCD", "NCO", "NCDEX"):
        return ex, ex
    return "NSE", "NFO"


def default_duckdb_path() -> str:
    """Resolve default DuckDB path inside workspace db/ folder."""
    repo_root = Path(__file__).resolve().parents[2]
    return str(repo_root / "db" / "oi_time_machine.duckdb")


@dataclass
class OITimeMachineConfig:
    """Master configuration for Multi-Expiry OI Time Machine & State Engine."""

    underlying: str = "NIFTY"
    exchange: str = "NFO"
    underlying_exchange: str = "NSE_INDEX"
    broker: str = "angel"

    # OpenAlgo connection
    api_key: str = ""
    host: str = "http://127.0.0.1:5000"
    ws_url: str = "ws://127.0.0.1:8765"

    # Persistence:
    #   enable_db=True, use_hybrid_cache=True  -> L1 In-Memory + L2 DuckDB selected-expiry read/write-through
    #   enable_db=True, use_hybrid_cache=False -> Direct DuckDB mode (CLI / multi-expiry replay)
    #   enable_db=False                        -> Pure In-Memory RAM + on-demand Angel delta fetch
    enable_db: bool = True
    use_hybrid_cache: bool = False
    db_path: str = field(default_factory=default_duckdb_path)

    # Multi-expiry horizons (discover_all_expiries keeps W+M+Q available for dropdown switching)
    current_expiry_only: bool = False
    discover_all_expiries: bool = False
    include_weekly: bool = True
    include_monthly: bool = True
    include_quarterly: bool = True
    quarterly_months: tuple[int, ...] = (3, 6, 9, 12)
    prune_inactive_strikes: bool = True
    active_atm_corridor_pct: float = 0.035
    progressive_core_strikes: int = 9

    # On-demand scroll-back + memory cache controls
    initial_chart_days: int = 1
    scroll_chunk_days: int = 1
    max_scroll_lookback_days: int = 15
    max_memory_series: int = 16
    history_throttle_seconds: float = 0.85

    # Horizon capital weights (Weekly, Monthly, Quarterly)
    # Longer-dated contracts carry fewer retail scalpers & higher institutional commitment.
    horizon_weights: Dict[str, float] = field(
        default_factory=lambda: {
            "WEEKLY": 1.00,
            "MONTHLY": 1.50,
            "QUARTERLY": 2.00,
        }
    )

    # Entire-chain strike inclusion (0 or None = entire traded chain from SymToken)
    strike_count: int | None = None
    # Optional sanity filter: drop contracts that have zero OI AND zero volume AND zero LTP
    # across an entire scan only when rendering dense UI; the adapter fetches all strikes.
    skip_completely_inactive_strikes: bool = False

    # Angel One SmartAPI rate-limit & batch tuning
    # Angel quote API caps at 50 symbols/request and 10 req/s (OpenAlgo paces at 0.15s).
    # We batch cleanly through api.multiquotes() and respect poll cadence.
    multiquote_chunk_size: int = 250
    poll_interval_seconds: float = 30.0
    history_interval: str = "3m"
    history_lookback_days: int = 5
    spot_history_lookback_days: int = 5
    chart_intervals: tuple[str, ...] = ("1m", "3m")
    # Angel get_history performs getCandleData + getOIData sequentially (~1.5s/symbol).
    # Selective backfill targets Spot + Futures + top active strikes to start fast.
    backfill_top_strikes_per_expiry: int = 16
    history_delay_seconds: float = 0.25

    # Local Black-76 Greeks
    risk_free_rate_pct: float = 0.0
    compute_greeks: bool = True

    # Seller-Seated & Buyer-Elimination parameters
    # Proxy SPAN + Exposure margin rate for index/stock short option writers
    seller_margin_pct: float = 0.14
    min_seller_margin_pct: float = 0.07
    # Buyer-churn elimination: Volume/OI above churn_threshold starts penalizing transient flow
    churn_neutral_ratio: float = 1.25
    churn_penalty_slope: float = 0.45
    min_oi_for_active_node: float = 1000.0
    # Dwell / persistence memory window (bars)
    persistence_target_bars: int = 8
    # Spot proximity zone for absorption tests (points or % of spot)
    zone_buffer_pct: float = 0.004  # ~100 pts on 25,000 NIFTY -> adaptive per underlying
    min_zone_buffer_pts: float = 15.0

    # State machine thresholds
    min_delta_oi_significant: float = 2500.0
    price_decay_tolerance_pct: float = 0.015  # +1.5% tolerance when classifying flat/decaying option price
    trapped_price_adverse_pct: float = 0.08   # +8% above seated avg entry price -> trapped pressure
    covering_oi_drop_pct: float = 0.03        # -3% OI drop with rising price -> short covering
    rollover_min_oi_shift: float = 5000.0     # Min OI drop in near expiry + rise in far expiry

    # Live WebSocket optional Spot accelerator
    enable_ws_spot: bool = False

    def __post_init__(self) -> None:
        u_ex, o_ex = resolve_exchanges(self.underlying, self.exchange)
        self.underlying = self.underlying.strip().upper()
        self.underlying_exchange = u_ex
        self.exchange = o_ex
