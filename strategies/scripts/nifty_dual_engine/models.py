# -*- coding: utf-8 -*-
"""
HP Algo - In-Memory State & Domain Data Models
Author & Lead Quant: Prince Pandav
Document Reference: Part 9.3, NIFTY Quantitative Dual-Engine Master Technical Specification

Encapsulates all in-memory state containers, anchor memory, consolidation boxes,
trade positions, and daily portfolio tracking structures.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Dict, Any, List


@dataclass
class Futures10PtZone:
    """
    Represents an institutional 10-point price zone order flow footprint in continuous Futures.
    Tracks volume delta, trade count, bid-ask aggression, depth imbalance, and time stamp.
    """
    zone_price: float              # Base price of the 10-point zone (e.g. 25050.0 for [25050, 25060))
    trade_count: int = 0           # Total executions / ticks in this zone
    total_volume: float = 0.0      # Total contracts traded
    bid_volume: float = 0.0        # Seller aggression (executed at Bid)
    ask_volume: float = 0.0        # Buyer aggression (executed at Ask)
    delta_volume: float = 0.0      # ask_volume - bid_volume (Order Flow Delta)
    cvd: float = 0.0               # Cumulative volume delta in this zone
    bid_depth: float = 0.0         # Latest/average limit buy depth
    ask_depth: float = 0.0         # Latest/average limit sell depth
    depth_imbalance: float = 0.0   # (bid_depth - ask_depth) / (bid_depth + ask_depth + eps) in [-1.0, +1.0]
    delta_ratio: float = 0.0       # delta_volume / (total_volume + eps) in [-1.0, +1.0]
    vwap: float = 0.0              # Volume-Weighted Average Price
    last_timestamp: Optional[datetime] = None
    is_poc: bool = False           # Point of Control (Highest Volume Node)
    absorption_type: str = "NONE"  # "NONE", "BUYER_ABSORPTION", "SELLER_ABSORPTION"


@dataclass
class FuturesOrderFlowProfile:
    """
    Aggregated multi-zone order flow footprint and continuous ML institutional flow vector.
    """
    timestamp: datetime
    active_zone_price: float
    poc_zone_price: float
    total_zones_active: int
    net_cvd_contracts: float
    aggregate_flow_index: float    # [-1.0, +1.0]
    depth_imbalance_ratio: float   # [-1.0, +1.0]
    regime: str                    # "LONG_BUILDUP", "SHORT_BUILDUP", "SHORT_COVERING", "LONG_UNWINDING", "NEUTRAL"
    absorption_flag: str           # "NONE", "PASSIVE_BUYER_ABSORPTION", "EXHAUSTION_DISTRIBUTION"
    confidence_score: float = 0.50 # [0.0, 1.0] continuous probability


@dataclass
class PriceOISnapshot:
    """Represents a 3-minute synchronous market snapshot combining Spot, Futures, and Options."""
    timestamp: datetime
    spot_price: float
    spot_open: float
    spot_high: float
    spot_low: float
    spot_close: float
    spot_volume: float
    fut_price: float
    fut_oi: float
    fut_delta_p: float
    fut_delta_oi: float
    fut_regime: str  # "LONG_BUILDUP", "SHORT_BUILDUP", "SHORT_COVERING", "LONG_UNWINDING", "NEUTRAL"
    atm_strike: float
    cluster_pcr: float
    atm_pcr: float


@dataclass
class PastAnchor:
    """Represents a discovered historical swing high or low acting as an institutional liquidity pool."""
    strike: float
    zone_type: str         # "RESISTANCE" (Call Writer Fortress) or "SUPPORT" (Put Writer Fortress)
    tier: str              # "TIER_1_FORTRESS" or "TIER_2_TACTICAL"
    s_past: float          # Spot index price at the anchor pivot
    p_past_high: float     # Option premium high price at pivot
    p_past_low: float      # Option premium low price at pivot
    t_past: datetime       # Timestamp when the anchor was formed
    oi_w_past: float = 0.0 # Weekly OI at anchor formation
    oi_m_past: float = 0.0 # Monthly OI at anchor formation
    active: bool = True    # Toggled to False once swept or breached
    opt_ltp_at_pivot: float = 0.0
    pricing_source: str = "CONTEMPORANEOUS_CLAMPED"
    is_refined: bool = False
    snapshot: Optional['InstitutionalAnchorSnapshot'] = None
    is_inverted: bool = False             # True if flipped from S->R or R->S (Role Reversal)
    original_zone_type: Optional[str] = None # Original zone type prior to polarity inversion
    # Breakout & Absorption Tracking (Option-First Truth)
    pe_past_high: float = 0.0
    pe_past_low: float = 0.0
    ce_past_high: float = 0.0
    ce_past_low: float = 0.0
    breakout_stage: str = "IDLE"           # "IDLE", "BREAKOUT_CANDLE_1", "CONFIRMED_BREAKOUT", "ABSORPTION_REVERSAL"
    breakout_candle_1_high: float = 0.0
    breakout_candle_1_time: Optional[datetime] = None
    breakout_new_high: float = 0.0
    consolidation_bar_count: int = 0
    is_absorption_reversal_active: bool = False
    absorption_reversal_reason: str = ""
    # Multi-Day Swing & Contextual Trap Filtering
    is_fake_swing: bool = False            # True if local counter-swing inside institutional zone (e.g. resistance in support)
    trap_type: str = "NONE"                # "NONE", "FAKE_RESISTANCE_IN_SUPPORT", "FAKE_SUPPORT_IN_RESISTANCE"
    is_multi_day: bool = False             # True if discovered from past 2-3 sessions
    multi_day_date: Optional[str] = None   # "YYYY-MM-DD" of formation date


@dataclass
class InstitutionalAnchorSnapshot:
    """
    Comprehensive multi-dimensional institutional ledger snapshot captured at the exact 1m candle pivot.
    When Spot prints a 1m LOW at support, ATM PE prints a HIGH (H_PE_past) and ATM CE prints a LOW.
    When Spot prints a 1m HIGH at resistance, ATM CE prints a HIGH (H_CE_past) and ATM PE prints a LOW.
    """
    timestamp: datetime
    spot_price: float
    strike: float
    zone_type: str                  # "SUPPORT" or "RESISTANCE"
    # Option prices at pivot
    pe_high: float                  # Peak ATM PE high reached during pivot candle
    pe_low: float
    pe_ltp: float
    ce_high: float
    ce_low: float                   # Trough ATM CE low reached during pivot candle
    ce_ltp: float
    # Greeks & Theta decay baseline
    pe_iv: float = 14.0
    ce_iv: float = 14.0
    pe_delta: float = -0.50
    ce_delta: float = 0.50
    gamma: float = 0.001
    theta_pe_hourly: float = 2.50   # Expected option points decay per hour
    theta_ce_hourly: float = 2.50
    # Institutional Open Interest & Hedging Inventory (in ₹ Crores)
    pe_oi: float = 0.0
    ce_oi: float = 0.0
    strike_pcr: float = 1.0
    pe_dex_cr: float = 0.0
    ce_dex_cr: float = 0.0
    net_dex_cr: float = 0.0
    writer_dex_cr: float = 0.0
    pe_gex_cr: float = 0.0
    ce_gex_cr: float = 0.0
    net_gex_cr: float = 0.0


@dataclass
class RetestSnapshotEvaluation:
    """
    Diagnostic confirmation evaluation when Spot revisits an established anchor support/resistance zone.
    Detects market maker option stop-hunts, theta-adjusted fair values, and capital deployment vs abandonment.
    """
    timestamp: datetime
    anchor_key: str
    zone_type: str                  # "SUPPORT" or "RESISTANCE"
    strike: float
    elapsed_mins: float
    spot_current: float
    spot_anchor: float
    spot_diff_pts: float            # Spot distance from anchor
    # Theta-Adjusted Option Pricing & Stop-Hunt Trap Detection
    counter_option_type: str        # "PE" for Support (since PE is high), "CE" for Resistance
    past_option_high: float         # Original high recorded at pivot
    theta_decay_expected_pts: float # Expected points eaten by time
    theta_adj_option_high: float    # Fair expected option high after decay
    current_option_high: float      # Live 1m candle high of the option
    current_option_close: float     # Live 1m candle close of the option
    current_option_ltp: float
    spike_pierced_past_high: bool   # True if market makers pushed option above past high (Stop Hunt)
    rejection_wick_pts: float       # Top wick points on the option candle (false breakout exhaustion)
    rejection_wick_ratio: float     # Top wick / Candle range (>=0.35 indicates strong seller absorption)
    is_false_breakout_confirmed: bool # True if option spiked past high but closed below with top wick
    # Institutional Money Flow & Capital Deployment Lie Detector
    delta_oi_counter: float         # Change in counter-party OI (e.g., Put OI change at support)
    delta_oi_pro: float             # Change in pro-trend OI (e.g., Call OI change at support)
    delta_dex_counter_cr: float     # Change in counter-party DEX in ₹ Crores
    current_strike_pcr: float
    capital_deployment_ratio: float # Normalized [0.0, 1.0]: >0.60 = Heavy defensive capital deployed
    iv_shift_pct: float             # IV expansion or collapse on the spike
    # Final Verdict & Recommended Action
    deployment_verdict: str         # "MONEY_DEPLOYED_ABSORPTION", "MONEY_ABANDONED_BREAKDOWN", "UNCERTAIN_CHOP"
    conviction_score: float         # Continuous probability in [0.0, 1.0]
    recommended_action: str         # "BUY_CALL_BOUNCE", "BUY_PUT_WATERFALL", "VETO_TRADE"
    diagnostic_summary: str



@dataclass
class ConsolidationBox:
    """Measures range compression and energy accumulation prior to sweep execution."""
    start_time: datetime
    end_time: Optional[datetime] = None
    high_spot: float = 0.0
    low_spot: float = 0.0
    range_pts: float = 0.0
    num_bars: int = 0
    fut_fuel_loaded: float = 0.0
    short_buildup_count: int = 0
    long_buildup_count: int = 0
    is_fuel_sufficient: bool = False  # True if num_bars >= 3 and range_pts <= 25.0 to 45.0 pts


@dataclass
class ZoneBuildupState:
    """Maintains cumulative multi-strike open interest shifts and writer defense metrics."""
    strike: float
    tier: str              # "TIER_1_FORTRESS" or "TIER_2_TACTICAL"
    cum_put_oi_change: float = 0.0
    cum_call_oi_change: float = 0.0
    put_writer_dominance_pct: float = 50.0  # Put dOI / (Put dOI + Call dOI) * 100
    is_active_defense: bool = True          # False if writers are fleeing (negative dOI)


@dataclass
class TradeSignal:
    """Standardized quantitative trading signal generated by the dual-engine."""
    signal_id: str
    timestamp: datetime
    direction: str         # "BUY_CALL" or "BUY_PUT"
    underlying: str        # "NIFTY"
    strike: float          # Resolved strike (ATM or OTM-1)
    option_type: str       # "CE" or "PE"
    expiry_date: str       # Resolved active weekly expiry string (e.g., "05NOV26")
    spot_at_signal: float
    anchor_spot: float
    anchor_option_high: float
    current_option_ltp: float
    initial_sl_pts: float  # Clamped structural stop distance (4.5 to 16.0 pts)
    target_3r_pts: float   # 3 * initial_sl_pts
    target_price: float    # entry + target_3r_pts
    stop_loss_price: float # entry - initial_sl_pts
    conviction: str        # "HIGH_PROBABILITY" or "NORMAL_PROBABILITY"
    fuel_box_range: float
    cluster_pcr: float
    fut_state: str
    retest_state: str      # "FORTIFIED_TRAP_REVERSAL" or "TRUE_STRUCTURAL_BREAKOUT"


@dataclass
class TradePosition:
    """Active trade container strictly enforcing Prince Pandav's pure 1:3 rules."""
    trade_id: int
    entry_time: datetime
    symbol: str            # Option trading symbol e.g., "NIFTY05NOV2624500CE"
    underlying: str        # "NIFTY"
    strike: float
    option_type: str       # "CE" or "PE"
    entry_price: float
    initial_sl: float      # Hard Stop-Loss price
    current_sl: float      # Trailed Stop-Loss price (moves to BE at +2.0R)
    target_price: float    # Strict 1:3 Target price (Entry + 3.0 * Risk)
    risk_pts: float        # Entry - Initial_SL (clamped between 4.5 and 16.0 pts)
    contracts: int         # Total contracts executed
    lots: int              # Number of lots executed
    capital_committed: float
    order_id: str = ""
    is_be_shield_active: bool = False  # Activates when premium hits Entry + 2.0 * Risk
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    pnl_pts: float = 0.0
    pnl_inr: float = 0.0
    r_multiple: float = 0.0
    exit_reason: str = ""  # "3R_TARGET", "BREAKEVEN_SHIELD", "HARD_SL", "EOD_SQUAREOFF"
    active: bool = True
    # Upgrade 3 & 4: Delta-Weighted Allocation & Gamma Target Expansion
    delta_at_entry: float = 0.50
    delta_exposure_shares: float = 0.0
    is_gamma_expansion_active: bool = False
    partial_3r_booked: bool = False
    booked_contracts: int = 0
    booked_pnl_inr: float = 0.0
    runner_contracts: int = 0
    runner_target_price: float = 0.0
    trade_high: float = 0.0
    trade_low: float = 0.0


@dataclass
class TradeLogEntry:
    """Historical completed trade log record storing audit analytics."""
    trade_id: int
    date: str
    entry_time: str
    exit_time: str
    symbol: str
    strike: float
    option_type: str
    entry_ltp: float
    exit_ltp: float
    points_pnl: float
    rupee_pnl: float
    contracts: int
    r_multiple: float
    exit_reason: str
    capital_after: float


@dataclass
class DayState:
    """Intraday portfolio state tracker managing execution limits and circuit breakers."""
    date: str
    trades_taken: int = 0
    daily_pnl: float = 0.0
    daily_pnl_pct: float = 0.0
    is_profit_target_locked: bool = False
    is_max_loss_locked: bool = False
    cooldown_until_time: Optional[datetime] = None
    consecutive_losses: int = 0
    active_position: Optional[TradePosition] = None


@dataclass
class OvernightInventoryProfile:
    """Overnight inventory analysis computed at 09:15 AM."""
    timestamp: datetime
    opening_spot: float
    prev_close_spot: float
    gap_pts: float
    gap_pct: float
    max_pain_strike: float
    total_overnight_ce_oi: float
    total_overnight_pe_oi: float
    overnight_pcr: float
    trapped_ce_pressure: float
    trapped_pe_pressure: float
    normalized_trap_score: float  # Bounded [-1.0, +1.0]: >0 = Calls trapped (Squeeze), <0 = Puts trapped (Liquidation)
    overnight_bias: str           # "CALLS_TRAPPED", "PUTS_TRAPPED", "BALANCED"


@dataclass
class SessionThesis:
    """Institutional thesis locked at 09:30 AM based on 09:15-09:30 positioning and evolved every 30m."""
    timestamp: datetime
    regime: str                   # "TRENDING_BULLISH", "TRENDING_BEARISH", "PINNED_RANGE"
    dominant_party: str           # "PUT_WRITERS", "CALL_WRITERS", "STRADDLE_SELLERS"
    fortress_support_strike: float
    fortress_resistance_strike: float
    support_option_symbol: str
    resistance_option_symbol: str
    support_option_ltp: float
    resistance_option_ltp: float
    corridor_width_pts: float
    overnight_trap_context: str
    morning_commitment: str       # e.g., "CALLS_UNWINDING / PUTS_RAMPING"
    strategy_directive: str       # "ONLY_BUY_CALLS", "ONLY_BUY_PUTS", "RANGE_BOUND_FADE"
    is_locked: bool = False
    evolution_count: int = 0
    last_updated_time: Optional[datetime] = None
    update_reason: str = ""


@dataclass
class StrikeTerritoryProfile:
    """
    Dynamic Strike Territory & PCR Gradient (Module 21).
    Replaces static PCR thresholds with baseline-relative institutional territory classification.
    Determines whether a strike node is an unbreakable Put Writer Fortress, Call Writer Ceiling,
    or Contested Corridor, dynamically dictating the appropriate strategy directive.
    """
    strike: float
    spot_price: float
    strike_pcr: float
    change_pcr: float
    dominance_score: float
    dynamic_supp_thresh: float
    dynamic_resist_thresh: float
    territory_type: str        # "HEAVY_PUT_WRITER_ZONE", "HEAVY_CALL_WRITER_ZONE", "CONTESTED_CORRIDOR"
    dynamic_directive: str     # "ONLY_BUY_CALLS", "ONLY_BUY_PUTS", "RANGE_BOUND_FADE", "STANDBY"
    confidence: float = 0.50
    reason: str = ""


@dataclass
class OptionDepthProfile:
    """
    Real-time L2 order book and microstructure metrics for an active option contract.
    Enables sub-second live depth confirmation, spread sanity, and slippage guard.
    """
    symbol: str
    timestamp: datetime
    ltp: float
    bid_1: float
    ask_1: float
    spread: float                       # ask_1 - bid_1 (pts)
    spread_pct: float                   # spread / ltp * 100
    total_bid_qty: float                # aggregate buy depth
    total_ask_qty: float                # aggregate sell depth
    depth_imbalance: float              # (total_bid_qty - total_ask_qty) / (total_bid_qty + total_ask_qty + eps) in [-1.0, +1.0]
    top2_bid_qty: float                 # cumulative contracts at Bid 1 + Bid 2
    top2_ask_qty: float                 # cumulative contracts at Ask 1 + Ask 2
    vwap_bid: float                     # Volume-weighted average bid price
    vwap_ask: float                     # Volume-weighted average ask price
    is_spread_tight: bool = True        # spread <= max_allowed_spread_pts
    is_buyer_absorbing: bool = False    # depth_imbalance >= min_option_depth_imbalance (e.g. +0.12)
    is_seller_exhausted: bool = False   # depth_imbalance <= -min_option_depth_imbalance (e.g. -0.12)
    is_liquid_for_fill: bool = True     # spread tight and top-2 ask liquidity >= order contracts
    estimated_slippage_pts: float = 0.0 # Expected impact cost
    verdict: str = "CONFIRMED"          # "INSTITUTIONAL_ABSORPTION_CONFIRMED", "WIDE_SPREAD_RISK", "INSUFFICIENT_LIQUIDITY"


@dataclass
class StrategicRegimeSnapshot:
    """
    Thread-safe immutable snapshot of the 3-minute strategic regime.
    Swapped atomically by the asynchronous 3M worker thread.
    """
    timestamp: datetime
    spot_price: float
    fut_state: Dict[str, Any]
    fuel_box: Optional[ConsolidationBox]
    cluster_metrics: Dict[str, Any]
    discovered_anchor: Optional[PastAnchor]
    gex_dex_profile: Optional[Any]      # MarketExposureProfile
    session_thesis: Optional[SessionThesis]
    spot_atr_1m: float = 12.0
    iv_estimate: float = 14.5
    updated_at: datetime = field(default_factory=datetime.now)
    macro_dex_snapshot: Optional[Any] = None # Macro 3-Minute DEX Capital Deployment Snapshot


@dataclass
class InstitutionalConsensusVerdict:
    """
    Unified Single-Pass Institutional Consensus Gate Result.
    Replaces fragmented directional gates with a single Bayesian consensus.
    Incorporates Advanced DEX (30%), IV Dynamics & Fear Absorption (25%),
    Cluster PCR (25%), and Session Thesis (20%).
    """
    approved: bool
    direction: str                     # "BUY_CALL" or "BUY_PUT"
    consensus_score: float             # [0.0, 1.0]: >= 0.75 qualified
    conviction_tier: str               # "HIGH_CONVICTION" (>=0.80), "NORMAL_CONVICTION" (>=0.75), "REJECTED"
    dex_score: float = 0.50            # [0.0, 1.0] Advanced DEX Macro & Strike-level Capital Flow (Weight 30%)
    iv_score: float = 0.50             # [0.0, 1.0] Advanced IV & High-IV Seller Absorption (Weight 25%)
    cluster_score: float = 0.50        # [0.0, 1.0] Multi-Strike Cluster PCR Dominance (Weight 25%)
    thesis_score: float = 0.50         # [0.0, 1.0] Institutional Session Thesis Alignment (Weight 20%)
    futures_score: float = 0.0         # Deprecated/informative only (0% weight)
    gex_score: float = 0.50            # [0.0, 1.0] Gamma Exposure state & Flip barrier
    macro_dex_score: float = 0.50      # [0.0, 1.0] Macro DEX capital injection score
    hard_veto_reason: Optional[str] = None
    telemetry_summary: str = ""


@dataclass
class StrikeProfile:
    """Metrics for an individual round strike in the forward-looking strike matrix."""
    strike: float
    pe_oi: float = 0.0
    ce_oi: float = 0.0
    pe_change_oi: float = 0.0          # Intraday ΔPE_OI
    ce_change_oi: float = 0.0          # Intraday ΔCE_OI
    strike_pcr: float = 1.0            # pe_oi / ce_oi
    dominance_score: float = 1.0       # D(K): weighted dominance combining Total OI & ΔOI
    role: str = "CONTESTED_NEUTRAL"    # "BULLISH_DEFENSE_FLOOR", "RESISTANCE_CEILING", "CONTESTED_NEUTRAL"
    pe_ltp: float = 0.0
    ce_ltp: float = 0.0
    pe_past_high: float = 0.0          # Historical peak PE premium at this strike
    ce_past_high: float = 0.0          # Historical peak CE premium at this strike
    last_updated: Optional[datetime] = None


@dataclass
class MultiDayStrikeExtreme:
    """
    Tracks multi-session (2-3 days) extreme high and low turning points per 50-point round strike.
    Stores exact timestamps and contemporaneous option prices (CE and PE) recorded at the extreme.
    """
    strike: float
    # Major Lowest Low (Support Extreme)
    lowest_spot: float = 0.0
    lowest_spot_time: Optional[datetime] = None
    pe_high_at_lowest: float = 0.0
    pe_low_at_lowest: float = 0.0
    ce_low_at_lowest: float = 0.0
    # Major Highest High (Resistance Extreme)
    highest_spot: float = 0.0
    highest_spot_time: Optional[datetime] = None
    ce_high_at_highest: float = 0.0
    ce_low_at_highest: float = 0.0
    pe_low_at_highest: float = 0.0
    visit_count: int = 0


@dataclass
class OITimelineEvent:
    """
    Continuous strike matrix Open Interest timeline ledger entry.
    Tracks chronological shifts in open interest, price action, and institutional intent across strikes.
    """
    timestamp: datetime
    strike: float
    spot_price: float
    ce_oi: float
    pe_oi: float
    ce_delta_oi: float
    pe_delta_oi: float
    ce_ltp: float
    pe_ltp: float
    classification: str          # "AGGRESSIVE_PUT_WRITING", "AGGRESSIVE_CALL_WRITING", "PUT_UNWINDING_BREAKDOWN", "CALL_COVERING_BREAKOUT", "STRADDLE_VOL_ACCUMULATION", "NEUTRAL_CHOP"
    market_implication: str      # Human/AI readable narrative of what institutions did
    strength_score: float = 1.0  # Normalized intensity [0.0, 1.0]


@dataclass
class StrikeMatrixSnapshot:
    """Forward-looking predictive institutional strike matrix snapshot across the option chain."""
    timestamp: datetime
    spot_price: float
    # Macro Walls (Layer 1)
    monthly_support_strike: float = 0.0
    monthly_resistance_strike: float = 0.0
    weekly_support_strike: float = 0.0
    weekly_resistance_strike: float = 0.0
    # Predictive Dynamic Strike Hierarchy (Layer 2 & 3)
    tactical_support_s1: float = 0.0       # Nearest bullish defense strike below spot
    tactical_support_s2: float = 0.0       # Secondary support
    fortress_support: float = 0.0          # Maximum Put OI support strike
    tactical_resistance_r1: float = 0.0    # Nearest resistance ceiling strike above spot
    tactical_resistance_r2: float = 0.0    # Secondary resistance
    fortress_resistance: float = 0.0       # Maximum Call OI resistance strike
    # State relative to strikes
    nearest_strike: float = 0.0
    nearest_strike_role: str = "CONTESTED_NEUTRAL"
    spot_distance_to_nearest: float = 0.0
    is_in_strike_zone: bool = False        # True if |spot - nearest_strike| <= zone_buffer
    active_corridor: str = ""              # e.g., "25300 <-> 25350"
    market_posture: str = "NEUTRAL"        # "BULLISH_DEFENSE", "BEARISH_CAPPING", "CHOP_RANGE"
    strikes: Dict[float, StrikeProfile] = field(default_factory=dict)
    timeline_events: List[OITimelineEvent] = field(default_factory=list)

    @property
    def s1_strike(self) -> float:
        return self.tactical_support_s1

    @property
    def r1_strike(self) -> float:
        return self.tactical_resistance_r1


@dataclass
class OptionRejectionVerdict:
    """Microstructure verdict of the 1-minute option high rejection verification (Layer 4)."""
    verified: bool
    setup_type: str                    # "BUY_CALL" (Put rejection at support) or "BUY_PUT" (Call rejection at resistance)
    strike: float
    option_type: str                   # "PE" (at support) or "CE" (at resistance)
    option_symbol: str
    rejection_wick_ratio: float = 0.0  # (High - Close) / (High - Low)
    pullback_pts: float = 0.0          # High - Close
    past_high: float = 0.0             # P_high_past benchmark
    candle_high: float = 0.0
    candle_close: float = 0.0
    verdict: str = "NO_REJECTION"      # "CONFIRMED_ABSORPTION_REVERSAL", "TRUE_BREAKOUT_IN_PROGRESS", "NO_REJECTION"
    reason: str = ""


@dataclass
class StrikeZoneSnapshot:
    """
    Module 19: Immutable state snapshot captured whenever Spot enters [K - buffer, K + buffer] of strike K.
    Acts as the institutional 'time-lapse photograph' of the battlefield at this exact price node.
    """
    strike: float                          # Strike level (e.g., 25250.0)
    timestamp: datetime                    # Timestamp of snapshot
    visit_index: int = 1                   # 1 for initial touch, 2 for first retest, etc.
    spot_price: float = 0.0                # Spot price at time of snapshot

    # Vector 1: Option Price Structure & Benchmarks
    ce_ltp: float = 0.0
    ce_high: float = 0.0
    ce_low: float = 0.0
    ce_open: float = 0.0
    ce_close: float = 0.0
    ce_vwap: float = 0.0
    ce_iv: float = 14.0                    # Implied Volatility for CE (%)

    pe_ltp: float = 0.0
    pe_high: float = 0.0
    pe_low: float = 0.0
    pe_open: float = 0.0
    pe_close: float = 0.0
    pe_vwap: float = 0.0
    pe_iv: float = 14.0                    # Implied Volatility for PE (%)
    strike_iv_skew: float = 0.0            # PE_IV - CE_IV
    atm_iv: float = 14.0                   # (CE_IV + PE_IV) / 2.0

    # Vector 2: Open Interest & Capital Distribution
    ce_total_oi: float = 0.0
    pe_total_oi: float = 0.0
    ce_change_oi: float = 0.0
    pe_change_oi: float = 0.0
    strike_pcr: float = 1.0
    dominance_score: float = 1.0           # D(K) = Effective PE / Effective CE
    role: str = "CONTESTED_NEUTRAL"        # "BULLISH_DEFENSE_FLOOR", "RESISTANCE_CEILING", "CONTESTED_NEUTRAL"

    # Vector 3: Microstructure & Order Book Depth
    ce_spread: float = 0.0
    pe_spread: float = 0.0
    ce_depth_imbalance: float = 0.0        # (BidQty - AskQty) / TotalQty [-1.0, +1.0]
    pe_depth_imbalance: float = 0.0
    ce_top2_ask_qty: float = 0.0
    pe_top2_ask_qty: float = 0.0
    ce_slippage_pts: float = 0.0
    pe_slippage_pts: float = 0.0

    # Vector 4: Macro DEX & Futures Order Flow
    strike_call_dex_cr: float = 0.0        # Call DEX at this strike (₹ Cr)
    strike_put_dex_cr: float = 0.0         # Put DEX at this strike (₹ Cr)
    strike_net_dex_cr: float = 0.0         # Net DEX (Put - Call)
    futures_price: float = 0.0
    futures_regime: str = "NEUTRAL"
    futures_absorption_flag: str = "NONE"
    futures_cvd: float = 0.0               # Cumulative Volume Delta in futures


@dataclass
class StrikeComparisonVerdict:
    """
    Quant differential verdict generated by comparing current snapshot S(K, t2) vs prior snapshot S(K, t1).
    Proves who is dominating, whether liquidity is absorbing or expanding, and verifies high-probability entry.
    """
    strike: float
    timestamp: datetime
    prior_timestamp: Optional[datetime] = None
    visit_count: int = 1                   # Current visit index
    spot_price: float = 0.0
    time_elapsed_sec: float = 0.0

    # Differential Metrics: ΔS = S(t2) - S(t1)
    delta_pe_oi: float = 0.0               # Change in Put OI between visits
    delta_ce_oi: float = 0.0               # Change in Call OI between visits
    marginal_doi_ratio: float = 1.0        # delta_pe_oi / max(delta_ce_oi, 1)

    adverse_option_type: str = ""          # "PE" at Support, "CE" at Resistance
    adverse_tested_high: bool = False      # True if adverse option reached prior high
    adverse_wick_ratio: float = 0.0        # Upper rejection wick on adverse option (>= 45%)
    adverse_pullback_pts: float = 0.0      # Pullback from high (>= 2.0 pts)
    adverse_rejected: bool = False         # True if upper rejection wick & pullback confirmed

    target_option_type: str = ""           # "CE" at Support, "PE" at Resistance
    target_opt_expansion_pts: float = 0.0  # LTP - prior low (must be <= max_margin_pts)
    target_retest_valid: bool = False      # True if target option is at/near zone low

    microstructure_absorption_flag: str = "NONE" # "BUYER_ABSORPTION", "SELLER_ABSORPTION", "NONE"
    dex_capital_shift_cr: float = 0.0      # Net DEX shift since prior visit

    # Vector 5: Advanced IV Dynamics & High-IV Seller Absorption
    adverse_iv: float = 0.0                # Current adverse option IV (%)
    adverse_iv_shift: float = 0.0          # ΔIV_adverse = IV(t2) - IV(t1)
    target_iv: float = 0.0                 # Current target option IV (%)
    target_iv_shift: float = 0.0           # ΔIV_target = IV(t2) - IV(t1)
    seller_high_iv_absorption: bool = False # True if adverse tested high with elevated IV and was rejected by sellers
    iv_summary: str = ""                   # Descriptive telemetry of IV state

    verdict: str = "STANDBY"               # "CONFIRMED_BULLISH_ABSORPTION", "CONFIRMED_BEARISH_ABSORPTION",
                                           # "TRUE_BREAKOUT_IN_PROGRESS", "CONTESTED_NEUTRAL", "FIRST_TOUCH_BENCHMARK"
    approved: bool = False
    setup_type: str = "NONE"               # "BUY_CALL", "BUY_PUT", "NONE"
    conviction: str = "NORMAL"             # "HIGH_CONVICTION", "NORMAL_CONVICTION", "LOW"
    confidence_score: float = 0.0          # 0.0 to 1.0
    reason: str = ""



