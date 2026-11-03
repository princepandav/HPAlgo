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
    # 1. Dual-Constrained Position Sizing
    # --------------------------------------------------------------------------
    def calculate_position_size(
        self,
        current_capital: float,
        option_ltp: float,
        sl_pts: float,
        conviction: str = "HIGH_PROBABILITY"
    ) -> Dict[str, Any]:
        """
        Inversely scales executable lots to hold portfolio risk at exactly 2.0% of capital.
        """
        # Small account scaling check (accounts <= 30k)
        if current_capital <= self.config.small_capital_threshold:
            risk_cash = max(self.config.small_cap_max_risk_floor_inr, current_capital * self.config.small_cap_max_risk_pct)
            alloc_cap = self.config.small_cap_alloc_cap
        else:
            risk_cash = current_capital * self.config.max_risk_pct_per_trade
            alloc_cap = self.config.high_prob_alloc_cap if conviction == "HIGH_PROBABILITY" else self.config.normal_prob_alloc_cap

        # Clamped stop-loss distance
        effective_sl_pts = max(self.config.min_sl_floor_pts, min(self.config.max_option_sl_ceiling_pts, sl_pts))
        risk_per_lot = effective_sl_pts * self.config.lot_size

        # Raw lot calculation
        raw_lots = int(math.floor(risk_cash / risk_per_lot)) if risk_per_lot > 0 else 1
        raw_lots = max(1, raw_lots)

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

        return {
            "lots": lots,
            "contracts": total_contracts,
            "capital_committed": capital_committed,
            "effective_sl_pts": effective_sl_pts,
            "risk_cash": risk_cash,
            "target_3r_pts": round(effective_sl_pts * self.config.trail_milestone_r, 2)
        }

    # --------------------------------------------------------------------------
    # 2. Pure 1:3 Intra-Trade Management
    # --------------------------------------------------------------------------
    def evaluate_active_trade(
        self,
        position: TradePosition,
        current_time: datetime,
        current_ltp: float,
        current_high: float,
        current_low: float
    ) -> Dict[str, Any]:
        """
        Monitors active trade against Pure 1:3 Target, +2.0R BE Shield, Hard SL, and EOD.
        Zero partial scaling out -- held cleanly until 1:3 Target, BE, or Hard SL.
        """
        if not position.active:
            return {"action": "NONE", "reason": "POSITION_INACTIVE"}

        # EOD Hard Square-off (15:15 PM)
        if current_time.time() >= self.config.eod_squareoff_time:
            return self._close_position(position, current_time, current_ltp, "EOD_SQUAREOFF")

        entry_price = position.entry_price
        risk_pts = position.risk_pts

        # 1. Check Hard SL Hit (using candle low)
        if current_low <= position.current_sl:
            reason = "BREAKEVEN_SHIELD" if position.is_be_shield_active else "HARD_SL"
            return self._close_position(position, current_time, position.current_sl, reason)

        # 2. Check Strict 1:3 Target Hit (using candle high)
        if current_high >= position.target_price:
            return self._close_position(position, current_time, position.target_price, "3R_TARGET")

        # 3. Check +2.0R Breakeven Shield Activation
        be_threshold = entry_price + (self.config.be_trigger_r * risk_pts)
        if current_high >= be_threshold and not position.is_be_shield_active:
            position.is_be_shield_active = True
            position.current_sl = entry_price + self.config.be_shield_pts
            return {
                "action": "MODIFY_SL",
                "new_sl": position.current_sl,
                "reason": f"BE_SHIELD_ACTIVATED: Hit +{self.config.be_trigger_r}R milestone (SL raised to {position.current_sl:.2f})"
            }

        return {"action": "HOLD", "current_sl": position.current_sl, "target": position.target_price}

    def _close_position(
        self,
        position: TradePosition,
        current_time: datetime,
        exit_price: float,
        reason: str
    ) -> Dict[str, Any]:
        """Handles full 100% position exit."""
        position.active = False
        position.exit_time = current_time
        position.exit_price = exit_price
        position.exit_reason = reason
        position.pnl_pts = round(exit_price - position.entry_price, 2)
        position.pnl_inr = round(position.pnl_pts * position.contracts, 2)
        position.r_multiple = round(position.pnl_pts / position.risk_pts, 2) if position.risk_pts > 0 else 0.0

        return {
            "action": "EXIT",
            "exit_price": exit_price,
            "reason": reason,
            "pnl_pts": position.pnl_pts,
            "pnl_inr": position.pnl_inr,
            "r_multiple": position.r_multiple,
            "contracts": position.contracts
        }

    # --------------------------------------------------------------------------
    # 3. Portfolio Circuit Breakers & Session Filters
    # --------------------------------------------------------------------------
    def is_session_trade_allowed(
        self,
        current_time: datetime,
        day_state: DayState,
        spot_volume: float = 0.0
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
                if spot_volume < self.config.midday_min_volume:
                    return False, "MIDDAY_TRAP_FILTER: Midday volume compression (11:30-12:45). New entries blocked."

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

