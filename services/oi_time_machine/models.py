# -*- coding: utf-8 -*-
"""
Domain Data Models for Multi-Expiry OI Time Machine & Per-Strike State Machine.
"""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class ExpiryTier(str, Enum):
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    QUARTERLY = "QUARTERLY"


class StrikeLifecycleState(str, Enum):
    """Lifecycle states for an individual (expiry, strike, option_type) contract."""

    DORMANT = "DORMANT"
    BUYER_NOISE = "BUYER_NOISE"
    ACCUMULATING = "ACCUMULATING"
    SEATED_FORTRESS = "SEATED_FORTRESS"
    CONTESTED_ABSORPTION = "CONTESTED_ABSORPTION"
    TRAPPED_PRESSURE = "TRAPPED_PRESSURE"
    SHORT_COVERING_UNWIND = "SHORT_COVERING_UNWIND"
    PROFIT_BOOKING_DECAY = "PROFIT_BOOKING_DECAY"
    ROLLOVER_OUT = "ROLLOVER_OUT"
    ROLLOVER_IN = "ROLLOVER_IN"


@dataclass
class ExpirySlot:
    """Resolved active expiry classified into Weekly / Monthly / Quarterly."""

    expiry: str            # DDMMMYY e.g. 24DEC26
    expiry_db: str         # DD-MMM-YY e.g. 24-DEC-26
    expiry_date: date
    tier: ExpiryTier
    roles: List[str]       # e.g. ["WEEKLY"] or ["MONTHLY", "QUARTERLY"]
    dte: int
    lot_size: int = 1
    futures_symbol: Optional[str] = None
    forward_price: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["expiry_date"] = self.expiry_date.isoformat()
        d["tier"] = self.tier.value
        return d


@dataclass
class OptionContractMeta:
    """Master contract metadata for one option leg."""

    symbol: str
    brsymbol: str
    exchange: str
    expiry: str          # DDMMMYY
    expiry_db: str       # DD-MMM-YY
    strike: float
    option_type: str     # "CE" | "PE"
    lotsize: int
    tick_size: float
    token: str = ""


@dataclass
class QuoteTick:
    """Normalized market quote for a single contract at a snapshot timestamp."""

    symbol: str
    exchange: str
    ltp: float = 0.0
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0
    prev_close: float = 0.0
    volume: int = 0
    oi: int = 0
    bid: float = 0.0
    ask: float = 0.0
    bid_qty: int = 0
    ask_qty: int = 0
    error: Optional[str] = None


@dataclass
class StrikeLegState:
    """
    Full past-to-current state machine for an individual (expiry, strike, CE/PE) leg.
    Remembers entry cost basis, spot visits, OI persistence, buyer-noise elimination,
    and seller-seated capital.
    """

    expiry: str
    expiry_tier: str
    dte: int
    strike: float
    option_type: str        # "CE" | "PE"
    symbol: str
    lot_size: int = 1

    # Current snapshot metrics
    timestamp: Optional[datetime] = None
    spot_price: float = 0.0
    option_price: float = 0.0
    open_price: float = 0.0
    high_price: float = 0.0
    low_price: float = 0.0
    prev_close: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    volume: int = 0
    oi: float = 0.0

    # Greeks & IV
    iv: float = 0.0
    delta: float = 0.0
    gamma: float = 0.0
    theta: float = 0.0
    vega: float = 0.0

    # Past-to-current historical memory
    first_seen_ts: Optional[datetime] = None
    open_oi: float = 0.0
    open_option_price: float = 0.0
    open_spot: float = 0.0
    prev_oi: float = 0.0
    prev_option_price: float = 0.0
    prev_spot: float = 0.0
    delta_oi: float = 0.0
    session_delta_oi: float = 0.0
    delta_option_price: float = 0.0
    delta_spot: float = 0.0

    # Watermarks & seller cost-basis memory
    peak_oi: float = 0.0
    peak_oi_ts: Optional[datetime] = None
    peak_oi_spot: float = 0.0
    peak_oi_opt_price: float = 0.0
    trough_oi: float = 0.0

    peak_opt_price: float = 0.0
    peak_opt_price_spot: float = 0.0
    peak_opt_price_ts: Optional[datetime] = None
    trough_opt_price: float = 0.0

    # OI-weighted seller entry price & spot where OI actually built up
    seated_avg_opt_price: float = 0.0
    seated_avg_spot: float = 0.0
    seated_oi_weight: float = 0.0
    cumulative_oi_added: float = 0.0
    cumulative_oi_shed: float = 0.0

    # Persistence & dwell counters
    total_bars: int = 0
    dwell_bars: int = 0
    writer_bars: int = 0
    buyer_noise_bars: int = 0
    unwind_bars: int = 0
    spot_visit_count: int = 0
    last_spot_visit_ts: Optional[datetime] = None

    # Seller-Seated & Buyer-Elimination scores
    churn_ratio: float = 0.0
    retention_factor: float = 1.0
    persistence_factor: float = 0.0
    seller_edge_factor: float = 1.0
    seller_purity: float = 0.0          # [0.0, 1.0] fraction treated as seated sellers
    effective_seller_oi: float = 0.0    # OI * seller_purity
    buyer_eliminated_oi: float = 0.0    # OI - effective_seller_oi

    # Capital seated (INR Crores)
    premium_seated_cr: float = 0.0
    margin_seated_cr: float = 0.0
    dex_seated_cr: float = 0.0
    seated_capital_score_cr: float = 0.0  # Horizon-weighted seller capital seated
    seller_pnl_per_unit: float = 0.0      # seated_avg_opt_price - current option_price
    seller_mtm_cr: float = 0.0            # Estimated writer MTM (INR Crores)

    # State machine
    state: str = StrikeLifecycleState.DORMANT.value
    prev_state: str = StrikeLifecycleState.DORMANT.value
    state_reason: str = "Initialized"
    last_transition_ts: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        for key in (
            "timestamp",
            "first_seen_ts",
            "peak_oi_ts",
            "peak_opt_price_ts",
            "last_spot_visit_ts",
            "last_transition_ts",
        ):
            val = d.get(key)
            if isinstance(val, datetime):
                d[key] = val.isoformat()
        return d


@dataclass
class StateTransitionEvent:
    """Immutable audit event whenever a strike changes lifecycle state."""

    timestamp: datetime
    underlying: str
    expiry: str
    expiry_tier: str
    strike: float
    option_type: str
    prev_state: str
    new_state: str
    spot_price: float
    option_price: float
    oi: float
    delta_oi: float
    delta_price: float
    seller_purity: float
    seated_capital_cr: float
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat()
        return d


@dataclass
class RolloverSignal:
    """Cross-expiry institutional rollover between Weekly -> Monthly -> Quarterly."""

    timestamp: datetime
    strike: float
    option_type: str
    from_expiry: str
    from_tier: str
    to_expiry: str
    to_tier: str
    oi_shed: float
    oi_added: float
    capital_shifted_cr: float
    confidence: float

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat()
        return d


@dataclass
class MatrixStrikeRow:
    """Aggregated strike row across Weekly + Monthly + Quarterly expiries."""

    strike: float
    distance_from_spot: float
    moneyness: str

    # Raw vs Seller-filtered OI across all active horizons
    raw_ce_oi: float = 0.0
    raw_pe_oi: float = 0.0
    ce_delta_oi: float = 0.0
    pe_delta_oi: float = 0.0
    ce_session_chg_oi: float = 0.0
    pe_session_chg_oi: float = 0.0
    seller_ce_oi: float = 0.0
    seller_pe_oi: float = 0.0
    eliminated_buyer_ce_oi: float = 0.0
    eliminated_buyer_pe_oi: float = 0.0

    # Seated Capital (INR Crores, horizon-weighted)
    ce_seated_cr: float = 0.0
    pe_seated_cr: float = 0.0
    net_seated_cr: float = 0.0      # pe_seated_cr - ce_seated_cr (>0 bullish support seated)
    total_seated_cr: float = 0.0    # pe_seated_cr + ce_seated_cr
    ce_margin_cr: float = 0.0
    pe_margin_cr: float = 0.0
    ce_premium_cr: float = 0.0
    pe_premium_cr: float = 0.0
    net_gex_cr: float = 0.0
    net_dex_cr: float = 0.0

    # Per-expiry breakdown keyed by exact expiry code (e.g. "24DEC26"), not tier label
    by_tier: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # Dominant classification at this strike
    fund_role: str = "NEUTRAL"  # PUT_FORTRESS | CALL_FORTRESS | STRADDLE_SEATED | PUT_TRAPPED | CALL_TRAPPED | CONTESTED | NEUTRAL
    ce_state: str = StrikeLifecycleState.DORMANT.value
    pe_state: str = StrikeLifecycleState.DORMANT.value
    ce_seller_purity: float = 0.0
    pe_seller_purity: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OITimeMachineSnapshot:
    """Complete multi-expiry matrix + fund-seating verdict at a point in time."""

    timestamp: datetime
    underlying: str
    exchange: str
    spot_price: float
    fut_price: float
    atm_strike: float
    expiries: List[ExpirySlot]

    # Summary totals across W+M+Q
    total_raw_ce_oi: float = 0.0
    total_raw_pe_oi: float = 0.0
    total_seller_ce_oi: float = 0.0
    total_seller_pe_oi: float = 0.0
    total_buyer_eliminated_oi: float = 0.0
    buyer_noise_pct: float = 0.0

    total_ce_seated_cr: float = 0.0
    total_pe_seated_cr: float = 0.0
    net_seated_bias_cr: float = 0.0
    seated_pcr: float = 1.0
    raw_pcr: float = 1.0
    max_pain_strike: float = 0.0
    max_pain_raw: float = 0.0
    max_pain_seller: float = 0.0

    # Key "Where Funds Are Seated" zones
    primary_put_fortress: float = 0.0
    primary_call_fortress: float = 0.0
    seated_range_low: float = 0.0
    seated_range_high: float = 0.0
    magnet_pin_strike: float = 0.0
    trapped_put_strikes: List[float] = field(default_factory=list)
    trapped_call_strikes: List[float] = field(default_factory=list)
    regime_verdict: str = "BALANCED_RANGE"

    # Per-horizon fund breakdown
    horizon_summary: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Full strike matrix rows
    strike_rows: List[MatrixStrikeRow] = field(default_factory=list)
    # Cross-expiry rollovers & state transitions
    rollovers: List[RolloverSignal] = field(default_factory=list)
    transitions: List[StateTransitionEvent] = field(default_factory=list)
    data_health: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "underlying": self.underlying,
            "exchange": self.exchange,
            "spot_price": self.spot_price,
            "fut_price": self.fut_price,
            "atm_strike": self.atm_strike,
            "expiries": [e.to_dict() for e in self.expiries],
            "summary": {
                "total_raw_ce_oi": round(self.total_raw_ce_oi, 2),
                "total_raw_pe_oi": round(self.total_raw_pe_oi, 2),
                "total_seller_ce_oi": round(self.total_seller_ce_oi, 2),
                "total_seller_pe_oi": round(self.total_seller_pe_oi, 2),
                "total_buyer_eliminated_oi": round(self.total_buyer_eliminated_oi, 2),
                "buyer_noise_pct": round(self.buyer_noise_pct, 2),
                "total_ce_seated_cr": round(self.total_ce_seated_cr, 2),
                "total_pe_seated_cr": round(self.total_pe_seated_cr, 2),
                "net_seated_bias_cr": round(self.net_seated_bias_cr, 2),
                "seated_pcr": round(self.seated_pcr, 3),
                "raw_pcr": round(self.raw_pcr, 3),
                "max_pain_strike": self.max_pain_strike,
                "max_pain_raw": self.max_pain_raw,
                "max_pain_seller": self.max_pain_seller,
                "primary_put_fortress": self.primary_put_fortress,
                "primary_call_fortress": self.primary_call_fortress,
                "seated_range_low": self.seated_range_low,
                "seated_range_high": self.seated_range_high,
                "magnet_pin_strike": self.magnet_pin_strike,
                "trapped_put_strikes": self.trapped_put_strikes,
                "trapped_call_strikes": self.trapped_call_strikes,
                "regime_verdict": self.regime_verdict,
            },
            "horizon_summary": self.horizon_summary,
            "strike_rows": [r.to_dict() for r in self.strike_rows],
            "rollovers": [r.to_dict() for r in self.rollovers],
            "transitions": [t.to_dict() for t in self.transitions],
            "data_health": self.data_health,
        }
