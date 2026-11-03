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
    initial_capital: float = 100000.0   # Base account capital (scales lot sizing)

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
    high_prob_alloc_cap: float = 0.70           # 70% capital allocation cap (Tier-1)
    normal_prob_alloc_cap: float = 0.50         # 50% capital allocation cap (Tier-2)
    max_contracts_per_trade: int = 6            # Base cap for 1L (scales with capital)

    # Stop-Loss Constraints
    min_sl_floor_pts: float = 4.5               # Minimum 4.5 pts floor to absorb spread noise
    max_option_sl_ceiling_pts: float = 16.0     # Maximum 16.0 pts ceiling for structural room
    max_option_sl_pct: float = 0.12             # Max 12% of option LTP
    structural_breakout_buffer: float = 5.0     # Buffer below 3m candle low for breakouts

    # Pure 1:3 Target & Breakeven Shield Rules
    pure_strict_3r_mode: bool = True            # Pure 1:3 execution mode (Zero 75/25 split)
    be_trigger_r: float = 2.0                   # Trail SL to BE once unrealized profit >= +2.0R
    be_shield_pts: float = 1.5                  # Entry + 1.5 pts (guarantees net green after STT/tax)
    trail_milestone_r: float = 3.0              # Strict 1:3 Target Milestone (100% exit)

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
    trading_start_time: dt_time = field(default_factory=lambda: dt_time(9, 30))
    trading_end_time: dt_time = field(default_factory=lambda: dt_time(14, 45))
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
    max_atm_premium_threshold: float = 120.0    # When ATM LTP > 120, selects OTM-1 (Delta ~0.38)

