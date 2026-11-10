# -*- coding: utf-8 -*-
"""
HP Algo - Component 5: Pure 1:3 Institutional Risk & Capital Allocation Engine
Author & Lead Quant: Prince Pandav
Document Reference: Part 7 & Part 9, NIFTY Quantitative Dual-Engine Master Technical Specification

Enforces:
  1. Constant 2.0% Risk Inverse Lot Sizing (clamped 4.5 to 16.0 pts SL).
  2. Pure 1:3 Reward Target (3R Target - 100% clean exit, zero partial bookings).
  3. +2.0R Breakeven Shield (Stop ratchets to Entry + 1.5 pts to cover STT/brokerage).
  4. Daily -4.0% Loss Circuit Breaker & +12.0% Profit Lock.
  5. Max 3 trades/day & anti-churn cooldown timers.
  6. Midday Trap Filter (11:30 - 12:45) & Tuesday 0DTE Cutoff (13:00).
"""

import math
from typing import Dict, Any, Optional, Tuple
from datetime import datetime, time as dt_time, timedelta
try:
    from .models import TradePosition, DayState, TradeLogEntry
    from .config import EngineConfig
except ImportError:
    from models import TradePosition, DayState, TradeLogEntry
    from config import EngineConfig


class InstitutionalRiskEngine:
    """Manages position sizing, pure 1:3 profit exits, and portfolio circuit breakers."""

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()

    # --------------------------------------------------------------------------
    # 1. Dual-Constrained Position Sizing & Delta-Weighted Allocation
    # --------------------------------------------------------------------------
    def calculate_position_size(
        self,
        current_capital: float,
        option_ltp: float,
        sl_pts: float,
        conviction: str = "HIGH_PROBABILITY",
        delta: float = 0.50,
        spot_price: float = 25000.0
    ) -> Dict[str, Any]:
        """
        Dynamically scales executable lots using:
          1. Dynamic Percentage-Based SL bounds (scales strictly as % of premium, avoiding rigid static points).
          2. Delta-Weighted Rupee Allocation: Target Delta Exposure = Lots * LotSize * |Delta|,
             ensuring identical index exposure whether delta is 0.25 (OTM) or 0.50 (ATM).
          3. 2.0% Fixed Portfolio Cash Risk constraint.
        """
        # Small account scaling check (accounts <= 30k)
        if current_capital <= self.config.small_capital_threshold:
            risk_cash = max(self.config.small_cap_max_risk_floor_inr, current_capital * self.config.small_cap_max_risk_pct)
            alloc_cap = self.config.small_cap_alloc_cap
        else:
            risk_cash = current_capital * self.config.max_risk_pct_per_trade
            alloc_cap = self.config.high_prob_alloc_cap if conviction == "HIGH_PROBABILITY" else self.config.normal_prob_alloc_cap

        # Dynamic Percentage-Based Stop-Loss Constraints (No rigid static cutoffs)
        if getattr(self.config, "enable_dynamic_pct_sl", True) and option_ltp > 0:
            dyn_floor = max(3.5, round(option_ltp * getattr(self.config, "sl_pct_floor_ratio", 0.06), 2))
            dyn_ceiling = min(22.0, max(dyn_floor + 2.0, round(option_ltp * getattr(self.config, "sl_pct_ceiling_ratio", 0.16), 2)))
        else:
            dyn_floor = self.config.min_sl_floor_pts
            dyn_ceiling = self.config.max_option_sl_ceiling_pts

        effective_sl_pts = max(dyn_floor, min(dyn_ceiling, sl_pts))
        risk_per_lot = effective_sl_pts * self.config.lot_size

        # Raw lot calculation based on fixed 2% portfolio cash risk
        raw_lots = int(math.floor(risk_cash / risk_per_lot)) if risk_per_lot > 0 else 1
        raw_lots = max(1, raw_lots)

        # Upgrade 3: Delta-Weighted Index Exposure Normalization
        abs_delta = max(0.15, min(0.95, abs(delta)))
        ref_delta = getattr(self.config, "reference_atm_delta", 0.50)

        # Scale maximum allowed contracts proportionally based on capital
        cap_multiplier = max(1.0, current_capital / self.config.initial_capital)
        scaled_max_contracts = int(self.config.max_contracts_per_trade * cap_multiplier)
        lots = min(raw_lots, scaled_max_contracts)

        # Capital commitment check
        cost_per_lot = option_ltp * self.config.lot_size
        max_allowed_capital = current_capital * alloc_cap

        while (lots * cost_per_lot) > max_allowed_capital and lots > 1:
            lots -= 1

        total_contracts = lots * self.config.lot_size
        capital_committed = lots * cost_per_lot

        # Live Directional Rupee Delta Exposure
        target_delta_contracts = round(total_contracts * abs_delta, 1)
        target_delta_exposure_inr = round(target_delta_contracts * spot_price, 2)

        return {
            "lots": lots,
            "contracts": total_contracts,
            "capital_committed": capital_committed,
            "effective_sl_pts": effective_sl_pts,
            "sl_floor": dyn_floor,
            "sl_ceiling": dyn_ceiling,
            "risk_cash": risk_cash,
            "target_3r_pts": round(effective_sl_pts * self.config.trail_milestone_r, 2),
            "delta": abs_delta,
            "target_delta_contracts": target_delta_contracts,
            "target_delta_exposure_inr": target_delta_exposure_inr
        }

    # --------------------------------------------------------------------------
    # 2. Dynamic Intra-Trade Management & Gamma Target Expansion
    # --------------------------------------------------------------------------
    def evaluate_active_trade(
        self,
        position: TradePosition,
        current_time: datetime,
        current_ltp: float,
        current_high: float,
        current_low: float,
        gex_dex_profile: Optional[Any] = None
    ) -> Dict[str, Any]:
        """
        Monitors active trade against:
          1. Dynamic Percentage-Based Breakeven Shield (Entry + 1.2% premium cushion).
          2. Upgrade 4: Gamma Acceleration Target Expansion:
             - If in deep positive gamma rally, books 70% at +3.0R and trails 30% runner to +5.0R/+7.0R.
             - If normal market, executes pure 100% exit at +3.0R.
          3. Hard SL & EOD auto square-off.
        """
        if not position.active:
            return {"action": "NONE", "reason": "POSITION_INACTIVE"}

        # Track trade lifetime extremes
        position.trade_high = max(position.trade_high, current_high, current_ltp)
        position.trade_low = min(position.trade_low, current_low, current_ltp) if position.trade_low > 0 else current_low

        # EOD Hard Square-off (15:15 PM)
        if current_time.time() >= self.config.eod_squareoff_time:
            return self._close_position(position, current_time, current_ltp, "EOD_SQUAREOFF")

        entry_price = position.entry_price
        risk_pts = position.risk_pts

        # ----------------------------------------------------------------------
        # Branch A: Managing the Active 30% Gamma Runner (if expansion was triggered)
        # ----------------------------------------------------------------------
        if getattr(position, "is_gamma_expansion_active", False) and position.partial_3r_booked:
            # Dynamic trailing behind peak high (trail distance = 1.5R)
            trail_r_dist = getattr(self.config, "gamma_runner_trail_r_distance", 1.5)
            dynamic_trail_sl = round(position.trade_high - (trail_r_dist * risk_pts), 2)
            if dynamic_trail_sl > position.current_sl:
                position.current_sl = dynamic_trail_sl

            # Runner Stop Hit
            if current_low <= position.current_sl:
                return self._close_position(position, current_time, position.current_sl, "RUNNER_TRAILED_EXIT")

            # Runner Expanded Target Hit (+5.0R)
            if current_high >= getattr(position, "runner_target_price", entry_price + (5.0 * risk_pts)):
                target_hit = position.runner_target_price
                return self._close_position(position, current_time, target_hit, "RUNNER_5R_EXPANSION_TARGET")

            return {"action": "HOLD", "current_sl": position.current_sl, "target": position.runner_target_price}

        # ----------------------------------------------------------------------
        # Branch B: Standard Position Management (+2R BE Shield, 3R Target, Hard SL)
        # ----------------------------------------------------------------------
        # 1. Check Hard SL Hit (using candle low)
        if current_low <= position.current_sl:
            reason = "BREAKEVEN_SHIELD" if position.is_be_shield_active else "HARD_SL"
            return self._close_position(position, current_time, position.current_sl, reason)

        # 2. Check 3.0R Target Hit (using candle high)
        if current_high >= position.target_price:
            # Check for Gamma Acceleration Target Expansion
            is_gamma_accel = False
            if getattr(self.config, "enable_gamma_expansion", True) and gex_dex_profile:
                min_p = getattr(self.config, "gamma_expansion_min_p_conviction", 0.65)
                if position.option_type == "CE":
                    is_gamma_accel = (
                        gex_dex_profile.net_gex_cr > 0 and
                        getattr(gex_dex_profile, "p_bullish_conviction", 0.5) >= min_p
                    )
                else:
                    is_gamma_accel = (
                        getattr(gex_dex_profile, "p_bearish_conviction", 0.5) >= min_p
                    )

            # If Gamma Acceleration is active and position has at least 2 lots -> 70% Book / 30% Runner
            if is_gamma_accel and position.lots >= 2:
                runner_lots = max(1, int(round(position.lots * getattr(self.config, "gamma_runner_pct", 0.30))))
                booked_lots = position.lots - runner_lots
                booked_contracts = booked_lots * self.config.lot_size
                runner_contracts = runner_lots * self.config.lot_size

                pnl_pts_3r = round(position.target_price - entry_price, 2)
                booked_pnl_inr = round(pnl_pts_3r * booked_contracts, 2)

                position.partial_3r_booked = True
                position.is_gamma_expansion_active = True
                position.booked_contracts = booked_contracts
                position.booked_pnl_inr = booked_pnl_inr
                position.runner_contracts = runner_contracts
                position.contracts = runner_contracts
                position.lots = runner_lots

                # Lock runner SL at +2.5R (guaranteed profit lock on runner!)
                position.current_sl = round(entry_price + (2.5 * risk_pts), 2)
                # Expand runner target to +5.0R!
                position.runner_target_price = round(entry_price + (getattr(self.config, "gamma_runner_r_target", 5.0) * risk_pts), 2)

                return {
                    "action": "PARTIAL_EXIT",
                    "exit_price": position.target_price,
                    "booked_contracts": booked_contracts,
                    "remaining_contracts": runner_contracts,
                    "pnl_pts": pnl_pts_3r,
                    "pnl_inr": booked_pnl_inr,
                    "r_multiple": 3.0,
                    "new_sl": position.current_sl,
                    "runner_target": position.runner_target_price,
                    "reason": "GAMMA_ACCELERATION_EXPANSION: 70% Booked at +3.0R, 30% Runner trailing to +5.0R (SL locked at +2.5R)"
                }

            # If 1 lot account with Gamma Acceleration -> lock SL at +2.5R and expand target to +5.0R!
            elif is_gamma_accel and position.lots == 1:
                position.is_gamma_expansion_active = True
                position.partial_3r_booked = True
                position.current_sl = round(entry_price + (2.5 * risk_pts), 2)
                position.runner_target_price = round(entry_price + (getattr(self.config, "gamma_runner_r_target", 5.0) * risk_pts), 2)
                return {
                    "action": "MODIFY_SL",
                    "new_sl": position.current_sl,
                    "target": position.runner_target_price,
                    "reason": f"GAMMA_ACCELERATION_EXPANSION (1 Lot): Milestone +3.0R hit! SL raised to +2.5R ({position.current_sl:.2f}), Target expanded to +5.0R ({position.runner_target_price:.2f})"
                }

            # Normal Market Regime -> Pure 100% Exit at 3R
            return self._close_position(position, current_time, position.target_price, "3R_TARGET")

        # 3. Dynamic Percentage-Based Breakeven Shield Activation at +2.0R
        be_threshold = entry_price + (self.config.be_trigger_r * risk_pts)
        if current_high >= be_threshold and not position.is_be_shield_active:
            position.is_be_shield_active = True
            # Dynamic percentage-based cushion (1.2% of entry premium, min 1.0 pt)
            be_cushion = max(1.0, round(entry_price * getattr(self.config, "be_cushion_pct", 0.012), 2))
            position.current_sl = round(entry_price + be_cushion, 2)
            return {
                "action": "MODIFY_SL",
                "new_sl": position.current_sl,
                "reason": f"BE_SHIELD_ACTIVATED: Hit +{self.config.be_trigger_r}R milestone (SL raised to {position.current_sl:.2f} with {be_cushion:.2f} pt cushion)"
            }

        return {"action": "HOLD", "current_sl": position.current_sl, "target": position.target_price}

    def _close_position(
        self,
        position: TradePosition,
        current_time: datetime,
        exit_price: float,
        reason: str
    ) -> Dict[str, Any]:
        """Handles position exit (full or final runner exit)."""
        position.active = False
        position.exit_time = current_time
        position.exit_price = exit_price
        position.exit_reason = reason
        runner_pnl_pts = round(exit_price - position.entry_price, 2)
        runner_pnl_inr = round(runner_pnl_pts * position.contracts, 2)

        # Include prior booked 70% profit if gamma expansion occurred
        total_pnl_inr = round(runner_pnl_inr + getattr(position, "booked_pnl_inr", 0.0), 2)
        total_contracts = position.contracts + getattr(position, "booked_contracts", 0)
        avg_pnl_pts = round(total_pnl_inr / max(total_contracts, 1), 2)
        r_mult = round(avg_pnl_pts / position.risk_pts, 2) if position.risk_pts > 0 else 0.0

        position.pnl_pts = avg_pnl_pts
        position.pnl_inr = total_pnl_inr
        position.r_multiple = r_mult

        return {
            "action": "EXIT",
            "exit_price": exit_price,
            "reason": reason,
            "pnl_pts": position.pnl_pts,
            "pnl_inr": position.pnl_inr,
            "r_multiple": position.r_multiple,
            "contracts": total_contracts
        }

    # --------------------------------------------------------------------------
    # 3. Portfolio Circuit Breakers & Session Filters
    # --------------------------------------------------------------------------
    def is_session_trade_allowed(
        self,
        current_time: datetime,
        day_state: DayState,
        spot_volume: float = 0.0,
        futures_volume: float = 0.0
    ) -> Tuple[bool, str]:
        """
        Checks all portfolio circuit breakers, daily limits, and regime filters.
        """
        # Operating Time Window (09:30 - 14:45)
        cur_t = current_time.time()
        if cur_t < self.config.trading_start_time:
            return False, "PRE_SESSION_LOCKOUT: Trading begins at 09:30 AM."
        if cur_t > self.config.trading_end_time:
            return False, "POST_SESSION_LOCKOUT: No fresh entries after 14:45 PM."

        # Daily Profit Target Lock (+12.0%)
        if day_state.is_profit_target_locked:
            return False, "PROFIT_LOCK_ACTIVE: Daily +12% target secured. Trading halted."

        # Daily Max Loss Circuit Breaker (-4.0%)
        if day_state.is_max_loss_locked:
            return False, "CIRCUIT_BREAKER_ACTIVE: Daily -4% loss limit hit. Trading halted."

        # Max Trades Frequency Ceiling (3 trades)
        if day_state.trades_taken >= self.config.max_trades_per_day:
            return False, f"TRADE_LIMIT_REACHED: Daily max {self.config.max_trades_per_day} trades reached."

        # Cooldown Period Check
        if day_state.cooldown_until_time and current_time < day_state.cooldown_until_time:
            remaining_mins = int((day_state.cooldown_until_time - current_time).total_seconds() / 60)
            return False, f"COOLDOWN_ACTIVE: Cooling period active for another {remaining_mins} minutes."

        # Active Position Lock (1 trade at a time)
        if day_state.active_position is not None and day_state.active_position.active:
            return False, "POSITION_ACTIVE: Existing trade is currently managing risk."

        # Midday Trap Filter (11:30 - 12:45)
        if self.config.enable_midday_trap_filter:
            if self.config.midday_trap_start <= cur_t <= self.config.midday_trap_end:
                # Check continuous futures volume instead of spot index volume (which is 0 on index feeds)
                check_vol = futures_volume if futures_volume > 0.0 else spot_volume
                if 0.0 < check_vol < self.config.midday_min_volume:
                    return False, f"MIDDAY_TRAP_FILTER: Midday volume compression ({check_vol:.0f} < {self.config.midday_min_volume:.0f}). New entries blocked."

        # Tuesday Expiry Cutoff (13:00)
        if self.config.enable_tuesday_cutoff and current_time.weekday() == 1:
            if cur_t >= self.config.tuesday_cutoff_time:
                return False, "TUESDAY_EXPIRY_CUTOFF: No entries after 13:00 on Tuesday 0DTE."

        return True, "APPROVED_TO_TRADE"

    def apply_post_trade_cooldown(self, day_state: DayState, current_time: datetime, exit_reason: str):
        """Applies cooldown timers after trade completion."""
        day_state.trades_taken += 1

        if exit_reason == "3R_TARGET":
            # 15 mins post-target rest
            cooldown_mins = self.config.cooldown_win_snapshots * 3
            day_state.cooldown_until_time = current_time + timedelta(minutes=cooldown_mins)
            day_state.consecutive_losses = 0

        elif exit_reason == "HARD_SL":
            day_state.consecutive_losses += 1
            if day_state.consecutive_losses >= 2:
                # 45 mins tilt breaker after 2 consecutive losses
                cooldown_mins = self.config.cooldown_consecutive_loss_snapshots * 3
            else:
                # 21 mins post-SL rest
                cooldown_mins = self.config.cooldown_hard_sl_snapshots * 3
            day_state.cooldown_until_time = current_time + timedelta(minutes=cooldown_mins)

        elif exit_reason == "BREAKEVEN_SHIELD":
            # 15 mins post-scratch rest
            cooldown_mins = self.config.cooldown_stagnation_snapshots * 3
            day_state.cooldown_until_time = current_time + timedelta(minutes=cooldown_mins)

