# -*- coding: utf-8 -*-
"""
HP Algo - NIFTY Quantitative Dual-Engine Configuration
Author & Lead Quant: Prince Pandav
Document Reference: Part 9, NIFTY Quantitative Dual-Engine Master Technical Specification (Version 3.0)

Governs the deterministic behavior, risk caps, structural filters,
and 1:3 execution mechanics of the institutional dual-engine trading system.
"""

from dataclasses import dataclass, field
from datetime import time as dt_time
from typing import Dict, Any, Optional


@dataclass
class EngineConfig:
    """Master configuration parameter dictionary for NIFTY Quantitative Dual-Engine."""

    # --------------------------------------------------------------------------
    # Module 1: Base Contract & Capital Allocation Parameters
    # --------------------------------------------------------------------------
    symbol: str = "NIFTY"
    strike_step: float = 50.0
    active_window_strikes: int = 10     # ATM +/- 10 strikes (21 strikes total)
    lot_size: int = 65                  # Standard NIFTY contract multiplier
    initial_capital: float = 10000000.0 # Base account capital (Rs. 1 Crore, scales lot sizing)

    # --------------------------------------------------------------------------
    # Module 2: Structural OI Weight Scoring
    # --------------------------------------------------------------------------
    weekly_weight: float = 0.60
    monthly_weight: float = 0.40
    tier_1_score_min: float = 0.75
    tier_1_monthly_norm_min: float = 0.50
    tier_2_score_min: float = 0.50

    # --------------------------------------------------------------------------
    # Module 3: Chop Radar & Straddle Decay Thresholds
    # --------------------------------------------------------------------------
    atm_straddle_ratio_min: float = 0.70
    atm_straddle_ratio_max: float = 1.30
    ping_pong_box_max_pts: float = 100.0      # Max spot corridor for chop box
    straddle_decay_snapshots: int = 3         # 3 snapshots (9 mins) concurrent decay

    # --------------------------------------------------------------------------
    # Module 4: Anchor Discovery & Retest Timing
    # --------------------------------------------------------------------------
    min_anchor_elapsed_mins: int = 60         # Minimum anchor age (mins) before retest
    anchor_touch_tolerance: float = 20.0      # Proximity window (pts) for anchor test
    anchor_cooldown_mins: int = 45            # Strike reuse lockout (mins)

    # --------------------------------------------------------------------------
    # Module 5: Trap, Absorption & Breakdown Thresholds
    # --------------------------------------------------------------------------
    trap_a_test_band_min: float = 0.92        # 92% of P_past_high (pullback capture)
    trap_a_test_band_max: float = 1.03        # 103% of P_past_high (minor spike-through)
    breakout_option_mult: float = 1.02        # Clean break > 1.02x P_past_high
    wall_roll_absorption_veto: float = 0.70   # >= 70% absorption triggers Trap B veto
    panic_absorption_max: float = 0.30        # < 30% confirms panic covering
    fomo_spike_pts: float = 30.0              # 30+ pt 3m candle exhaustion filter

    # --------------------------------------------------------------------------
    # Module 6: Retest Sweep Mechanics & Consolidation Fuel Engine
    # --------------------------------------------------------------------------
    entry_execution_mode: str = "RETEST_SWEEP"  # "OPEN", "LOW", or "RETEST_SWEEP"
    retest_sweep_band: float = 2.5              # Retest tolerance in pts above L_base
    retest_sweep_max_depth: float = 15.0        # Max allowable liquidity sweep depth
    retest_sweep_sl_buffer: float = 2.0         # Structural SL cushion below swept floor
    retest_sweep_window_bars: int = 3           # 3 snapshots (9 mins) max pending window
    consolidation_range_threshold: float = 45.0 # Max spot range (pts) for coiled fuel
    consolidation_min_range_pts: float = 25.0   # Tight compression threshold (pts)
    consolidation_lookback_bars: int = 6        # 6 snapshots (18 mins) lookback
    consolidation_min_bars: int = 3             # Minimum 3 bars (9 mins) required

    # --------------------------------------------------------------------------
    # Module 7: Dynamic Institutional Discount Zone Parameters
    # --------------------------------------------------------------------------
    enable_dynamic_discount_zone: bool = True
    discount_base_constant: float = 0.05        # kappa = 5.0% base scaling constant
    discount_min_mult: float = 0.70             # Top boundary multiplier of Zone 2
    discount_max_mult: float = 1.40             # Floor boundary multiplier of Zone 2
    absorption_bottom_wick_min_pts: float = 2.0  # Min 2.0 pts rejection wick on entry candle
    min_discount_pts: float = 4.5               # Minimum discount from past peak premium

    # --------------------------------------------------------------------------
    # Module 8: Multi-Strike Option Cluster Confirmation (ATM +/- 2 Strikes)
    # --------------------------------------------------------------------------
    cluster_strikes_radius: int = 2             # 5 strikes: [ATM-2, ATM-1, ATM, ATM+1, ATM+2]
    cluster_bullish_pcr_min: float = 1.25       # Put writers outnumber Call writers >= 25%
    cluster_bearish_pcr_max: float = 0.80       # Call writers outnumber Put writers >= 25%
    cluster_d_oi_tolerance: float = 5000.0      # Minimum dOI buffer against decaying walls

    # --------------------------------------------------------------------------
    # Module 9: Institutional Risk, Capital Allocation & Pure 1:3 Execution Engine
    # --------------------------------------------------------------------------
    max_risk_pct_per_trade: float = 0.02        # Fixed 2.0% risk per trade
    risk_per_trade_pct: float = 0.02            # Backward compatibility alias
    high_prob_alloc_cap: float = 0.70           # 70% capital allocation cap (Tier-1)
    normal_prob_alloc_cap: float = 0.50         # 50% capital allocation cap (Tier-2)
    max_contracts_per_trade: int = 600          # Base cap for 1 Cr (6 lots per 1L, scales with capital)

    # Stop-Loss Constraints & Dynamic Percentage Bounds (No Static Points)
    enable_dynamic_pct_sl: bool = True          # When True, SL bounds scale as percentage of premium
    sl_pct_floor_ratio: float = 0.06            # Dynamic SL Floor = 6.0% of Option LTP
    sl_pct_ceiling_ratio: float = 0.16          # Dynamic SL Ceiling = 16.0% of Option LTP
    min_sl_floor_pts: float = 4.5               # Baseline fallback floor
    max_option_sl_ceiling_pts: float = 16.0     # Baseline fallback ceiling
    max_option_sl_pct: float = 0.12             # Max 12% of option LTP
    structural_breakout_buffer: float = 5.0     # Buffer below 3m candle low for breakouts

    # Pure 1:3 Target & Breakeven Shield Rules
    pure_strict_3r_mode: bool = True            # Pure 1:3 baseline execution mode
    be_trigger_r: float = 2.0                   # Trail SL to BE once unrealized profit >= +2.0R
    be_shield_pts: float = 1.5                  # Fallback static points
    be_cushion_pct: float = 0.012               # Dynamic BE Cushion = 1.2% of entry premium (replaces static 1.5 pts)
    trail_milestone_r: float = 3.0              # Strict 1:3 Target Milestone

    # Upgrade 3: Delta-Weighted Lot Allocation (Standardizes Index Rupee Exposure)
    enable_delta_weighted_sizing: bool = True
    reference_atm_delta: float = 0.50           # Base reference ATM delta

    # Upgrade 4: Gamma Acceleration Target Expansion (Windfall Trend Capture)
    enable_gamma_expansion: bool = True         # When in deep positive gamma rally, expand target
    gamma_runner_pct: float = 0.30              # 30% left as runner (70% booked at +3.0R)
    gamma_expansion_min_p_conviction: float = 0.65 # P_bull/bear >= 65% required for expansion
    gamma_runner_r_target: float = 5.0          # Expanded runner target (+5.0R)
    gamma_runner_trail_r_distance: float = 1.5  # Trail runner 1.5R behind peak high

    # Legacy / Alternate Trailing Parameters (preserved for counterfactuals)
    trail_milestone_lock_r: float = 2.2
    trail_step_pts: float = 2.0
    trail_step_gain_pts: float = 1.8
    final_roi_target_pct: float = 0.30          # +30% ROI target milestone
    bonus_trail_lock_roi_pct: float = 0.25

    # --------------------------------------------------------------------------
    # Module 10: Portfolio Circuit Breakers & Anti-Churn Cooldown Timers
    # --------------------------------------------------------------------------
    daily_max_loss_pct: float = 0.04            # -4.0% daily circuit breaker
    daily_profit_target_pct: float = 0.12       # +12.0% daily target profit lock
    max_trades_per_day: int = 3                 # Max 3 trades per day (Strict frequency ceiling)

    cooldown_win_snapshots: int = 5             # 15 mins (5 snapshots) post-target rest
    cooldown_stagnation_snapshots: int = 5      # 15 mins (5 snapshots) post-scratch rest
    cooldown_hard_sl_snapshots: int = 7         # 21 mins (7 snapshots) post-SL rest
    cooldown_consecutive_loss_snapshots: int = 15  # 45 mins after 2 consecutive losses

    # Small Capital Dynamic Scaling (Accounts <= Rs. 30,000)
    small_capital_threshold: float = 30000.0
    small_cap_max_risk_pct: float = 0.035       # Up to 3.5% on small accounts
    small_cap_max_risk_floor_inr: float = 650.0 # Allows 10 pt stop on 65 lot
    small_cap_alloc_cap: float = 0.85
    small_cap_daily_max_loss_pct: float = 0.06  # 6.0% loss limit on small accounts
    small_cap_daily_max_loss_floor_inr: float = 900.0
    small_cap_be_shield_pts: float = 2.0

    # --------------------------------------------------------------------------
    # Module 11: Regime Windows, Expiry Protections & Strike Selection
    # --------------------------------------------------------------------------
    trading_start_time: dt_time = field(default_factory=lambda: dt_time(9, 31)) # Strictly after 09:30
    trading_end_time: dt_time = field(default_factory=lambda: dt_time(14, 0))   # Strictly no new entries after 14:00 (running trades managed to 15:15)
    midday_lull_start: dt_time = field(default_factory=lambda: dt_time(11, 15))
    midday_lull_end: dt_time = field(default_factory=lambda: dt_time(12, 15))
    eod_squareoff_time: dt_time = field(default_factory=lambda: dt_time(15, 15))

    # Midday Trap Filter
    enable_midday_trap_filter: bool = True
    midday_trap_start: dt_time = field(default_factory=lambda: dt_time(11, 30))
    midday_trap_end: dt_time = field(default_factory=lambda: dt_time(12, 45))
    midday_min_volume: float = 500.0            # Spot 3m volume threshold to override

    # Tuesday 0DTE Cutoff
    enable_tuesday_cutoff: bool = True
    tuesday_cutoff_time: dt_time = field(default_factory=lambda: dt_time(13, 0))

    # Strike Selection Filter
    max_atm_premium_threshold: float = 150.0    # When ATM LTP > 150, selects OTM-1 (Delta ~0.38)

    # --------------------------------------------------------------------------
    # Module 12: Dynamic 30-Minute Institutional Thesis Evolution Engine
    # --------------------------------------------------------------------------
    enable_dynamic_thesis_evolution: bool = True # Periodic 30m re-evaluation of directive
    thesis_reeval_interval_mins: int = 30        # Evaluate every 30 minutes
    thesis_transition_threshold: float = 0.25    # Multi-factor score threshold to shift directive
    thesis_pcr_shift_threshold: float = 0.25     # Min shift in cluster PCR to trigger regime reassessment

    # --------------------------------------------------------------------------
    # Module 13: Option Market Depth (L2 Order Book) Microstructure Engine
    # --------------------------------------------------------------------------
    enable_option_depth_gate: bool = True        # Validate L2 market depth before order entry
    zone_buffer_pts: float = 10.0                # Baseline fallback entry buffer (+/- 10 pts)
    enable_dynamic_zone_buffer: bool = True      # Scales zone buffer as max(min_zone_buffer_pts, ATR_1m * mult)
    min_zone_buffer_pts: float = 8.0             # Floor for dynamic zone buffer
    atr_zone_buffer_mult: float = 0.60           # 60% of 1m Spot ATR
    max_allowed_spread_pts: float = 0.80         # Baseline bid-ask spread ceiling (pts)
    enable_dynamic_spread_ceiling: bool = True   # Scales spread ceiling as max(0.80, LTP * 0.006)
    spread_pct_ceiling: float = 0.006            # 0.6% of Option LTP
    min_option_depth_imbalance: float = 0.12     # Min depth imbalance (+12% for CE buy, -12% for PE buy)
    min_top2_ask_liquidity_ratio: float = 1.2    # Top 2 ask levels must have >= 1.2x order lot quantity
    max_tolerated_slippage_pts: float = 0.60     # Maximum estimated slippage allowed

    # --------------------------------------------------------------------------
    # Module 14: Dynamic Market Structure & Anchor Polarity Management
    # --------------------------------------------------------------------------
    enable_dynamic_atm_threshold: bool = True    # Scales ATM vs OTM-1 threshold based on DTE and IV
    min_atm_threshold_floor: float = 75.0        # Floor for ATM premium threshold
    anchor_max_age_mins: int = 90                # Prune anchors older than 90 mins if breached
    enable_polarity_inversion: bool = True       # Inverts broken support to resistance and vice-versa
    polarity_break_threshold_pts: float = 20.0   # Penetration distance required to flip anchor polarity
    enable_unified_consensus_gate: bool = True   # Single-Pass Institutional Consensus Gatekeeper (>= 75%)
    consensus_qualification_threshold: float = 0.75 # Minimum 75% consensus to qualify trade entry (User required: >= 75-80%)
    high_conviction_consensus_threshold: float = 0.80 # 80%+ consensus triggers High Conviction tier
    enable_futures_hard_contradiction_veto: bool = False # Disabled: Futures compass is replaced by advanced DEX & IV
    require_thesis_lock_for_entry: bool = False   # Disabled: Direction governed purely by strike zone, not static thesis

    # Consensus Component Weights (Total = 1.00): Zero dependency on inaccurate Futures Compass or static Thesis
    consensus_dex_weight: float = 0.35            # Advanced DEX Macro & Strike-level Capital Flow (35%)
    consensus_iv_weight: float = 0.35             # Advanced IV Dynamics & High-IV Seller Absorption (35%)
    consensus_cluster_weight: float = 0.30        # Multi-Strike Cluster PCR Dominance (30%)
    consensus_thesis_weight: float = 0.00         # Removed: No static directional lock (0%)

    # Module 14B: Option-First Polarity Inversion & Institutional Absorption Engine
    enable_option_confirmed_polarity: bool = True     # Require option breakout & zero absorption for polarity inversion
    polarity_option_break_margin_pts: float = 1.0     # Breakout option must exceed past high by >= 1.0 pt
    max_consolidation_bars_for_absorption: int = 2    # Consolidating near past high for >= 2 bars signals absorption
    enable_absorption_reversal_setups: bool = True     # Flag absorption failure at past high as a high-probability reversal setup

    # Module 14C: Option Zone Low Retest & Liquidity Absorption Gate
    enable_option_zone_low_retest_gate: bool = False  # Disabled: Replaced by strict 1m option high rejection & seller absorption
    option_zone_low_max_margin_pts: float = 2.5       # Maximum allowable distance above zone low to prevent chasing

    # Module 14D: Spot Swing Architecture & Price Matching Gate
    enable_candle_anchors: bool = True                # Enable Spot price swing anchors (Swing Highs and Swing Lows)
    enable_spot_swing_matching: bool = True           # Match Spot price swings with time-anchored option prices
    swing_history_days: int = 3                       # Number of trading days back to scan for major spot swings & option benchmarks
    enable_fake_swing_filtering: bool = True          # Invalidate counter-swings inside institutional zones (fake resistance in support, fake support in resistance)
    enable_oi_timeline_ledger: bool = True            # Continuous strike matrix OI flow timeline ledger across strikes
    enable_multiday_strike_extremes: bool = True       # Track 3-day lowest low & highest high with option prices per round strike
    oi_timeline_max_events: int = 500                 # Maximum timeline ledger events stored in memory
    spot_swing_touch_buffer_pts: float = 8.0          # Distance to Spot swing level to trigger retest scan
    option_swing_price_tolerance_pts: float = 1.5     # Tolerance for adverse option to reach past swing high
    option_swing_min_reversal_pullback_pts: float = 2.0 # Minimum pullback to confirm seller seated at option price
    option_swing_min_wick_ratio: float = 0.35         # Minimum rejection ratio on adverse option
    # Strong Support and Resistance Fortress Parameters
    strong_support_pcr_min: float = 1.10              # Sanity floor for 100-Rounded Strike Total PCR (COI PCR is primary at 1.45)
    strong_resistance_pcr_max: float = 0.90           # Sanity ceiling for 100-Rounded Strike Total PCR (COI PCR is primary at 0.60)
    strike_50_support_pcr_min: float = 1.35           # High Total OI PCR floor for 50-Rounded Strikes (must be fortified to qualify)
    strike_50_resistance_pcr_max: float = 0.65        # Low Total OI PCR ceiling for 50-Rounded Strikes (must be fortified to qualify)
    min_swing_depth_pts: float = 8.0                  # Minimum structural depth (pts) for 5-bar pivot swings
    swing_pivot_bars_n: int = 2                       # N=2 (5-bar pivot confirmation) to filter 1-candle micro noise
    enable_coi_filter: bool = True                    # Enable real-time Intraday Change in OI (COI) PCR gate
    coi_support_pcr_min: float = 1.45                 # Minimum Change in OI PCR (dPE/dCE) for Intraday Support defense (1.45)
    coi_resistance_pcr_max: float = 0.60              # Maximum Change in OI PCR (dPE/dCE) for Intraday Resistance defense (0.60)
    strike_rounding: int = 50                         # 50-point rounded strikes (s % 50 == 0) for active intraday strikes
    enable_round_strike_zones: bool = True            # Align institutional fortress zones to round strike numbers (multiples of strike_step)
    enable_thesis_prefilter_candidate_zones: bool = False # Disabled: Thesis directional lock removed
    zone_evaluation_cooldown_sec: float = 30.0        # Cooldown after evaluating a candidate zone to prevent 250ms tick log spam

    # --------------------------------------------------------------------------
    # Module 15: Broker Rate Limiting & High-Performance Data Feed Caching
    # --------------------------------------------------------------------------
    enable_data_feed_caching: bool = True
    spot_quote_cache_ttl_sec: float = 1.25      # Spot NIFTY quote cache TTL (seconds)
    futures_quote_cache_ttl_sec: float = 4.0    # Futures quote cache TTL (seconds)
    option_depth_cache_ttl_sec: float = 1.25    # Per-symbol option depth quote cache TTL (seconds)
    option_chain_cache_ttl_sec: float = 10.0    # Multi-strike option chain cache TTL (10s prevents 62-contract rate limits)
    vix_cache_ttl_sec: float = 30.0             # India VIX cache TTL (seconds)
    broker_quote_min_interval_sec: float = 1.25 # Minimum interval between outgoing broker quote requests (prevents 805 rate limit)
    broker_rate_limit_backoff_sec: float = 4.0  # Temporary backoff window on 805 / rate limit error

    # --------------------------------------------------------------------------
    # Module 16: Macro DEX Structural Engine & Absorption Elasticity
    # --------------------------------------------------------------------------
    enable_macro_dex_engine: bool = True
    macro_dex_active_injection_threshold_cr: float = 300.0  # ₹ Cr active delta injection to confirm institutional footprint
    macro_dex_absorption_spot_threshold_pts: float = 2.0    # Spot movement threshold to measure absorption elasticity
    macro_dex_zscore_extreme: float = 1.50                 # Z-score threshold for extreme DEX imbalances
    macro_dex_divergence_window_mins: int = 15             # Window for detecting DEX vs Spot divergence

    # --------------------------------------------------------------------------
    # Module 18: Forward-Looking Predictive Option Chain Strike Matrix (POCSM)
    # --------------------------------------------------------------------------
    enable_strike_matrix_engine: bool = True            # Forward-looking full option chain strike matrix
    strike_matrix_radius: int = 15                      # Radius of strikes above and below ATM to analyze (15 = 31 strikes)
    strike_dominance_min_ratio: float = 1.35            # D(K) >= 1.35 confirms Bullish Defense; <= 0.75 confirms Resistance
    enable_option_high_rejection_gate: bool = True      # 1-minute candle option high rejection verification
    option_rejection_min_wick_ratio: float = 0.35       # Minimum upper wick ratio on breakout option (>= 35%)
    option_rejection_min_pullback_pts: float = 2.0      # Minimum pullback from high in 1m candle (>= 2.0 pts)
    option_high_test_tolerance_pts: float = 1.5         # Tolerance for option to test past high (High >= PastHigh - 1.5 pts)

    # --------------------------------------------------------------------------
    # Module 19: Unified Strike-Centric Memory Architecture (SCMA)
    # --------------------------------------------------------------------------
    enable_strike_memory_engine: bool = True            # Historical state tracking per 50-pt round strike node
    strike_zone_buffer_pts: float = 10.0                # Active strike zone threshold (|Spot - K| <= 10.0 pts)
    strike_snapshot_min_interval_sec: float = 15.0      # Minimum seconds between sequential snapshots at same strike
    strike_revisit_min_elapsed_sec: float = 25.0        # Minimum seconds elapsed to consider a visit a true retest
    strike_marginal_doi_min_threshold: float = 25000.0  # Minimum ΔOI difference to establish marginal writer dominance
    strike_target_opt_max_expansion_pts: float = 2.5    # Maximum option price expansion above zone low for entry

    # --------------------------------------------------------------------------
    # Module 20: Quantitative Implied Volatility & Premium Fear Absorption Engine
    # --------------------------------------------------------------------------
    enable_iv_fear_engine: bool = True                  # Quantitative IV & fear/greed premium absorption
    iv_baseline_normal: float = 13.5                    # Normal baseline NIFTY ATM IV (%)
    iv_high_fear_threshold: float = 16.5                # IV level signaling panic/fear or excessive call chasing (%)
    iv_seller_absorption_tolerance_pts: float = 1.5     # Price tolerance for option retesting past high level (pts)
    iv_seller_absorption_min_wick: float = 0.45         # Upper rejection wick on adverse option during high IV (>= 45%)
    iv_seller_absorption_min_pullback: float = 2.0      # Minimum pullback from high during high IV test (>= 2.0 pts)




