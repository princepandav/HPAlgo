# -*- coding: utf-8 -*-
"""
Multi-Expiry OI Matrix Engine (Weekly + Monthly + Quarterly).

Aggregates individual StrikeLegState nodes across all active horizons to answer:
  1. Where are institutional funds actually seated (after eliminating short-lived buyer noise)?
  2. What is the Weekly vs Monthly vs Quarterly capital distribution per strike?
  3. Are positions rolling across expiries (Weekly -> Monthly -> Quarterly)?
  4. Where are trapped sellers vs seated support/resistance fortresses?
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .config import OITimeMachineConfig
from .models import (
    ExpirySlot,
    MatrixStrikeRow,
    OITimeMachineSnapshot,
    RolloverSignal,
    StateTransitionEvent,
    StrikeLegState,
    StrikeLifecycleState,
)
from .strike_state_machine import StrikeStateMachine
from services.oi_units import units_per_oi


class MultiExpiryMatrixEngine:
    """Evaluates an entire multi-expiry chain frame through the StrikeStateMachine."""

    def __init__(self, config: OITimeMachineConfig) -> None:
        self.config = config
        self.state_machine = StrikeStateMachine(config)
        self.latest_snapshot: Optional[OITimeMachineSnapshot] = None

    def reset(self) -> None:
        self.state_machine.reset()
        self.latest_snapshot = None

    def process_frame(
        self,
        *,
        timestamp: datetime,
        spot_price: float,
        fut_prices: Dict[str, float],
        expiry_slots: List[ExpirySlot],
        chains_by_expiry: Dict[str, List[Dict[str, Any]]],
    ) -> OITimeMachineSnapshot:
        """
        Ingest one synchronized multi-expiry chain snapshot, update every strike's
        state machine, detect cross-expiry rollovers, and compute the Fund-Seated Matrix.
        """
        transitions: List[StateTransitionEvent] = []
        slot_by_exp = {s.expiry: s for s in expiry_slots}
        all_strikes: set[float] = set()

        # 1. Update every (expiry, strike, CE/PE) node in the state machine
        for expiry, chain in chains_by_expiry.items():
            slot = slot_by_exp.get(expiry)
            if slot is None:
                continue
            for item in chain:
                strike = float(item.get("strike") or 0.0)
                if strike <= 0:
                    continue
                all_strikes.add(strike)
                for opt_key, opt_type in (("ce", "CE"), ("pe", "PE")):
                    leg = item.get(opt_key)
                    if not leg:
                        continue
                    _, ev = self.state_machine.update_leg(
                        timestamp=timestamp,
                        spot_price=spot_price,
                        slot=slot,
                        strike=strike,
                        option_type=opt_type,
                        leg_data=leg,
                    )
                    if ev is not None:
                        transitions.append(ev)

        sorted_strikes = sorted(all_strikes)
        atm_strike = (
            min(sorted_strikes, key=lambda k: abs(k - spot_price))
            if sorted_strikes and spot_price > 0
            else 0.0
        )

        # 2. Cross-expiry rollover detection (Weekly -> Monthly -> Quarterly)
        rollovers, roll_events = self._detect_rollovers(timestamp, sorted_strikes, expiry_slots)
        transitions.extend(roll_events)

        # 3. Aggregate strike matrix rows across Weekly + Monthly + Quarterly
        strike_rows: List[MatrixStrikeRow] = []
        horizon_summary: Dict[str, Dict[str, Any]] = {}
        for slot in expiry_slots:
            horizon_summary[slot.expiry] = {
                "expiry": slot.expiry,
                "tier": slot.tier.value,
                "roles": list(slot.roles),
                "dte": slot.dte,
                "raw_ce_oi": 0.0,
                "raw_pe_oi": 0.0,
                "seller_ce_oi": 0.0,
                "seller_pe_oi": 0.0,
                "ce_seated_cr": 0.0,
                "pe_seated_cr": 0.0,
                "net_seated_cr": 0.0,
                "raw_pcr": 1.0,
                "seated_pcr": 1.0,
            }

        total_raw_ce_oi = 0.0
        total_raw_pe_oi = 0.0
        total_seller_ce_oi = 0.0
        total_seller_pe_oi = 0.0
        total_eliminated_oi = 0.0
        total_ce_seated_cr = 0.0
        total_pe_seated_cr = 0.0

        # Track per-strike total seller-adjusted AND raw OI across horizons for Max Pain
        combined_chain_seller_pain: List[Tuple[float, float, float]] = []
        combined_chain_raw_pain: List[Tuple[float, float, float]] = []

        for k in sorted_strikes:
            row = MatrixStrikeRow(
                strike=k,
                distance_from_spot=round(k - spot_price, 2) if spot_price > 0 else 0.0,
                moneyness=self._moneyness_label(k, atm_strike, spot_price),
            )

            ce_weighted_purity_num = 0.0
            pe_weighted_purity_num = 0.0
            row_ce_cr_raw = 0.0
            row_pe_cr_raw = 0.0
            best_ce_node: Optional[StrikeLegState] = None
            best_pe_node: Optional[StrikeLegState] = None

            for slot in expiry_slots:
                ce_node = self.state_machine.get_node(slot.expiry, k, "CE")
                pe_node = self.state_machine.get_node(slot.expiry, k, "PE")
                if ce_node is None and pe_node is None:
                    continue

                tier_key = slot.expiry  # Key by exact expiry code so duplicate tiers stay distinct
                ce_oi = ce_node.oi if ce_node else 0.0
                pe_oi = pe_node.oi if pe_node else 0.0
                ce_s_oi = ce_node.effective_seller_oi if ce_node else 0.0
                pe_s_oi = pe_node.effective_seller_oi if pe_node else 0.0
                ce_lot = ce_node.lot_size if ce_node else (pe_node.lot_size if pe_node else slot.lot_size)
                oi_mult = units_per_oi(
                    self.config.exchange,
                    ce_lot or 1,
                    underlying=self.config.underlying,
                    expiry=slot.expiry_date,
                    if_unit_unknown=1.0,
                )
                ce_cr = ce_node.seated_capital_score_cr if ce_node else 0.0
                pe_cr = pe_node.seated_capital_score_cr if pe_node else 0.0
                ce_gex = (
                    (ce_node.gamma * (ce_s_oi * oi_mult) * spot_price * spot_price * 0.01 / 1e7)
                    if (ce_node and spot_price > 0)
                    else 0.0
                )
                pe_gex = (
                    (-pe_node.gamma * (pe_s_oi * oi_mult) * spot_price * spot_price * 0.01 / 1e7)
                    if (pe_node and spot_price > 0)
                    else 0.0
                )
                ce_dex = ce_node.dex_seated_cr if ce_node else 0.0
                pe_dex = pe_node.dex_seated_cr if pe_node else 0.0

                row.raw_ce_oi += ce_oi
                row.raw_pe_oi += pe_oi
                row.ce_delta_oi += ce_node.delta_oi if ce_node else 0.0
                row.pe_delta_oi += pe_node.delta_oi if pe_node else 0.0
                row.ce_session_chg_oi += ce_node.session_delta_oi if ce_node else 0.0
                row.pe_session_chg_oi += pe_node.session_delta_oi if pe_node else 0.0
                row.seller_ce_oi += ce_s_oi
                row.seller_pe_oi += pe_s_oi
                row.eliminated_buyer_ce_oi += ce_node.buyer_eliminated_oi if ce_node else 0.0
                row.eliminated_buyer_pe_oi += pe_node.buyer_eliminated_oi if pe_node else 0.0
                row_ce_cr_raw += ce_cr
                row_pe_cr_raw += pe_cr
                row.ce_seated_cr += ce_cr
                row.pe_seated_cr += pe_cr
                row.ce_margin_cr += ce_node.margin_seated_cr if ce_node else 0.0
                row.pe_margin_cr += pe_node.margin_seated_cr if pe_node else 0.0
                row.ce_premium_cr += ce_node.premium_seated_cr if ce_node else 0.0
                row.pe_premium_cr += pe_node.premium_seated_cr if pe_node else 0.0
                row.net_gex_cr += ce_gex + pe_gex
                row.net_dex_cr += ce_dex + pe_dex

                ce_weighted_purity_num += (ce_node.seller_purity * ce_oi) if ce_node else 0.0
                pe_weighted_purity_num += (pe_node.seller_purity * pe_oi) if pe_node else 0.0

                if ce_node and (best_ce_node is None or ce_cr > best_ce_node.seated_capital_score_cr):
                    best_ce_node = ce_node
                if pe_node and (best_pe_node is None or pe_cr > best_pe_node.seated_capital_score_cr):
                    best_pe_node = pe_node

                row.by_tier[tier_key] = {
                    "expiry": slot.expiry,
                    "tier": slot.tier.value,
                    "dte": slot.dte,
                    "ce_oi": int(ce_oi),
                    "pe_oi": int(pe_oi),
                    "ce_delta_oi": round(ce_node.delta_oi, 0) if ce_node else 0,
                    "pe_delta_oi": round(pe_node.delta_oi, 0) if pe_node else 0,
                    "ce_ltp": round(ce_node.option_price, 2) if ce_node else 0.0,
                    "pe_ltp": round(pe_node.option_price, 2) if pe_node else 0.0,
                    "ce_avg_entry": round(ce_node.seated_avg_opt_price, 2) if ce_node else 0.0,
                    "pe_avg_entry": round(pe_node.seated_avg_opt_price, 2) if pe_node else 0.0,
                    "ce_seated_cr": round(ce_cr, 3),
                    "pe_seated_cr": round(pe_cr, 3),
                    "ce_purity": round(ce_node.seller_purity, 3) if ce_node else 0.0,
                    "pe_purity": round(pe_node.seller_purity, 3) if pe_node else 0.0,
                    "ce_state": ce_node.state if ce_node else StrikeLifecycleState.DORMANT.value,
                    "pe_state": pe_node.state if pe_node else StrikeLifecycleState.DORMANT.value,
                }

                hs = horizon_summary[tier_key]
                hs["raw_ce_oi"] += ce_oi
                hs["raw_pe_oi"] += pe_oi
                hs["seller_ce_oi"] += ce_s_oi
                hs["seller_pe_oi"] += pe_s_oi
                hs["ce_seated_cr"] += ce_cr
                hs["pe_seated_cr"] += pe_cr

            if self.config.skip_completely_inactive_strikes and (row.raw_ce_oi + row.raw_pe_oi) <= 0:
                continue

            row.net_seated_cr = round(row.pe_seated_cr - row.ce_seated_cr, 3)
            row.total_seated_cr = round(row.pe_seated_cr + row.ce_seated_cr, 3)
            row.ce_seated_cr = round(row.ce_seated_cr, 3)
            row.pe_seated_cr = round(row.pe_seated_cr, 3)
            row.ce_margin_cr = round(row.ce_margin_cr, 3)
            row.pe_margin_cr = round(row.pe_margin_cr, 3)
            row.ce_premium_cr = round(row.ce_premium_cr, 3)
            row.pe_premium_cr = round(row.pe_premium_cr, 3)
            row.net_gex_cr = round(row.net_gex_cr, 4)
            row.net_dex_cr = round(row.net_dex_cr, 4)
            row.ce_seller_purity = round(
                ce_weighted_purity_num / row.raw_ce_oi if row.raw_ce_oi > 0 else 0.0, 3
            )
            row.pe_seller_purity = round(
                pe_weighted_purity_num / row.raw_pe_oi if row.raw_pe_oi > 0 else 0.0, 3
            )
            row.ce_state = best_ce_node.state if best_ce_node else StrikeLifecycleState.DORMANT.value
            row.pe_state = best_pe_node.state if best_pe_node else StrikeLifecycleState.DORMANT.value
            row.fund_role = self._classify_strike_fund_role(row)

            total_raw_ce_oi += row.raw_ce_oi
            total_raw_pe_oi += row.raw_pe_oi
            total_seller_ce_oi += row.seller_ce_oi
            total_seller_pe_oi += row.seller_pe_oi
            total_eliminated_oi += row.eliminated_buyer_ce_oi + row.eliminated_buyer_pe_oi
            # Sum unrounded per-strike seated capital to avoid cumulative rounding drift
            total_ce_seated_cr += row_ce_cr_raw
            total_pe_seated_cr += row_pe_cr_raw

            combined_chain_seller_pain.append((k, row.seller_ce_oi, row.seller_pe_oi))
            combined_chain_raw_pain.append((k, row.raw_ce_oi, row.raw_pe_oi))
            strike_rows.append(row)

        for hs in horizon_summary.values():
            hs["net_seated_cr"] = round(hs["pe_seated_cr"] - hs["ce_seated_cr"], 2)
            hs["ce_seated_cr"] = round(hs["ce_seated_cr"], 2)
            hs["pe_seated_cr"] = round(hs["pe_seated_cr"], 2)
            hs["raw_pcr"] = round(hs["raw_pe_oi"] / hs["raw_ce_oi"], 3) if hs["raw_ce_oi"] > 0 else 1.0
            hs["seated_pcr"] = (
                round(hs["seller_pe_oi"] / hs["seller_ce_oi"], 3) if hs["seller_ce_oi"] > 0 else 1.0
            )

        # 4. Identify Primary Fund-Seated Fortresses, Range, Pin, Trapped Zones & Regime
        put_fortress = max(strike_rows, key=lambda r: r.pe_seated_cr).strike if strike_rows else 0.0
        call_fortress = max(strike_rows, key=lambda r: r.ce_seated_cr).strike if strike_rows else 0.0

        below_or_atm = [r for r in strike_rows if spot_price <= 0 or r.strike <= spot_price]
        above_or_atm = [r for r in strike_rows if spot_price <= 0 or r.strike >= spot_price]
        range_low = max(below_or_atm, key=lambda r: r.pe_seated_cr).strike if below_or_atm else put_fortress
        range_high = max(above_or_atm, key=lambda r: r.ce_seated_cr).strike if above_or_atm else call_fortress
        magnet_pin = max(strike_rows, key=lambda r: r.total_seated_cr).strike if strike_rows else atm_strike

        trapped_puts = [
            r.strike
            for r in strike_rows
            if r.pe_state in (StrikeLifecycleState.TRAPPED_PRESSURE.value, StrikeLifecycleState.SHORT_COVERING_UNWIND.value)
        ]
        trapped_calls = [
            r.strike
            for r in strike_rows
            if r.ce_state in (StrikeLifecycleState.TRAPPED_PRESSURE.value, StrikeLifecycleState.SHORT_COVERING_UNWIND.value)
        ]

        total_raw = total_raw_ce_oi + total_raw_pe_oi
        buyer_noise_pct = (total_eliminated_oi / total_raw * 100.0) if total_raw > 0 else 0.0
        seated_pcr = (total_seller_pe_oi / total_seller_ce_oi) if total_seller_ce_oi > 0 else 1.0
        raw_pcr = (total_raw_pe_oi / total_raw_ce_oi) if total_raw_ce_oi > 0 else 1.0
        net_seated_bias_cr = total_pe_seated_cr - total_ce_seated_cr

        regime_verdict = self._derive_regime_verdict(
            net_seated_bias_cr=net_seated_bias_cr,
            seated_pcr=seated_pcr,
            trapped_puts=trapped_puts,
            trapped_calls=trapped_calls,
        )

        max_pain_seller = self._calculate_max_pain(combined_chain_seller_pain)
        max_pain_raw = self._calculate_max_pain(combined_chain_raw_pain)
        fut_primary = next((v for v in fut_prices.values() if v > 0), 0.0)

        snapshot = OITimeMachineSnapshot(
            timestamp=timestamp,
            underlying=self.config.underlying,
            exchange=self.config.exchange,
            spot_price=round(spot_price, 2),
            fut_price=round(fut_primary, 2),
            atm_strike=atm_strike,
            expiries=expiry_slots,
            total_raw_ce_oi=total_raw_ce_oi,
            total_raw_pe_oi=total_raw_pe_oi,
            total_seller_ce_oi=total_seller_ce_oi,
            total_seller_pe_oi=total_seller_pe_oi,
            total_buyer_eliminated_oi=total_eliminated_oi,
            buyer_noise_pct=buyer_noise_pct,
            total_ce_seated_cr=total_ce_seated_cr,
            total_pe_seated_cr=total_pe_seated_cr,
            net_seated_bias_cr=net_seated_bias_cr,
            seated_pcr=seated_pcr,
            raw_pcr=raw_pcr,
            max_pain_strike=max_pain_seller,
            max_pain_raw=max_pain_raw,
            max_pain_seller=max_pain_seller,
            primary_put_fortress=put_fortress,
            primary_call_fortress=call_fortress,
            seated_range_low=range_low,
            seated_range_high=range_high,
            magnet_pin_strike=magnet_pin,
            trapped_put_strikes=trapped_puts,
            trapped_call_strikes=trapped_calls,
            regime_verdict=regime_verdict,
            horizon_summary=horizon_summary,
            strike_rows=strike_rows,
            rollovers=rollovers,
            transitions=transitions,
        )
        self.latest_snapshot = snapshot
        return snapshot

    def _detect_rollovers(
        self,
        timestamp: datetime,
        strikes: List[float],
        expiry_slots: List[ExpirySlot],
    ) -> Tuple[List[RolloverSignal], List[StateTransitionEvent]]:
        """
        Detect Weekly -> Monthly -> Quarterly OI rollovers at the same strike.

        Note: Requires at least 2 synchronized expiry slots in the current frame
        (multi-expiry batch / CLI mode). In single-expiry web/hybrid mode
        (`len(expiry_slots) == 1`), returns empty lists intentionally to avoid
        comparing live ticks against stale timestamps of adjacent expiries.
        """
        if len(expiry_slots) < 2:
            return [], []

        rollovers: List[RolloverSignal] = []
        events: List[StateTransitionEvent] = []
        min_shift = self.config.rollover_min_oi_shift

        for i in range(len(expiry_slots) - 1):
            near = expiry_slots[i]
            far = expiry_slots[i + 1]
            for k in strikes:
                for opt_type in ("CE", "PE"):
                    n_node = self.state_machine.get_node(near.expiry, k, opt_type)
                    f_node = self.state_machine.get_node(far.expiry, k, opt_type)
                    if n_node is None or f_node is None or n_node.total_bars < 2 or f_node.total_bars < 2:
                        continue
                    if n_node.delta_oi <= -min_shift and f_node.delta_oi >= min_shift * 0.6:
                        shed = abs(n_node.delta_oi)
                        added = f_node.delta_oi
                        cap_shifted = f_node.seated_capital_score_cr * (added / max(f_node.oi, 1.0))
                        conf = min(1.0, min(shed, added) / max(min_shift * 3.0, 1.0))
                        rollovers.append(
                            RolloverSignal(
                                timestamp=timestamp,
                                strike=k,
                                option_type=opt_type,
                                from_expiry=near.expiry,
                                from_tier=near.tier.value,
                                to_expiry=far.expiry,
                                to_tier=far.tier.value,
                                oi_shed=shed,
                                oi_added=added,
                                capital_shifted_cr=round(cap_shifted, 3),
                                confidence=round(conf, 2),
                            )
                        )
                        ev1 = self.state_machine.force_rollover_state(
                            timestamp=timestamp,
                            expiry=near.expiry,
                            strike=k,
                            option_type=opt_type,
                            new_state=StrikeLifecycleState.ROLLOVER_OUT,
                            reason=f"Rolled out -{shed:,.0f} OI from {near.expiry} -> {far.expiry}",
                        )
                        ev2 = self.state_machine.force_rollover_state(
                            timestamp=timestamp,
                            expiry=far.expiry,
                            strike=k,
                            option_type=opt_type,
                            new_state=StrikeLifecycleState.ROLLOVER_IN,
                            reason=f"Rolled in +{added:,.0f} OI from {near.expiry} -> {far.expiry}",
                        )
                        if ev1:
                            events.append(ev1)
                        if ev2:
                            events.append(ev2)

        return rollovers, events

    @staticmethod
    def _moneyness_label(strike: float, atm_strike: float, spot: float) -> str:
        if spot <= 0 or atm_strike <= 0:
            return "-"
        if abs(strike - atm_strike) < 1e-6:
            return "ATM"
        return f"+{int(strike - atm_strike)}" if strike > atm_strike else f"{int(strike - atm_strike)}"

    @staticmethod
    def _classify_strike_fund_role(row: MatrixStrikeRow) -> str:
        if row.pe_state in (
            StrikeLifecycleState.TRAPPED_PRESSURE.value,
            StrikeLifecycleState.SHORT_COVERING_UNWIND.value,
        ):
            return "PUT_TRAPPED"
        if row.ce_state in (
            StrikeLifecycleState.TRAPPED_PRESSURE.value,
            StrikeLifecycleState.SHORT_COVERING_UNWIND.value,
        ):
            return "CALL_TRAPPED"
        if row.total_seated_cr <= 0.1:
            return "NEUTRAL"
        ratio = row.pe_seated_cr / max(row.ce_seated_cr, 0.01)
        if ratio >= 1.45 and row.pe_seated_cr > 1.0:
            return "PUT_FORTRESS"
        if ratio <= 0.68 and row.ce_seated_cr > 1.0:
            return "CALL_FORTRESS"
        if row.pe_seated_cr > 1.0 and row.ce_seated_cr > 1.0:
            return "STRADDLE_SEATED"
        return "CONTESTED"

    @staticmethod
    def _derive_regime_verdict(
        *,
        net_seated_bias_cr: float,
        seated_pcr: float,
        trapped_puts: List[float],
        trapped_calls: List[float],
    ) -> str:
        if len(trapped_calls) >= 2 and len(trapped_calls) > len(trapped_puts):
            return "CALL_SELLERS_TRAPPED_BULLISH_EXPANSION"
        if len(trapped_puts) >= 2 and len(trapped_puts) > len(trapped_calls):
            return "PUT_SELLERS_TRAPPED_BEARISH_EXPANSION"
        if seated_pcr >= 1.25 and net_seated_bias_cr > 0:
            return "PUT_WRITER_DOMINATED_BULLISH_FLOOR"
        if seated_pcr <= 0.80 and net_seated_bias_cr < 0:
            return "CALL_WRITER_DOMINATED_BEARISH_CEILING"
        return "TWO_SIDED_WRITER_RANGE"

    @staticmethod
    def _calculate_max_pain(strike_oi: List[Tuple[float, float, float]]) -> float:
        if not strike_oi:
            return 0.0
        strikes = [s for s, _, _ in strike_oi]
        best_strike = strikes[len(strikes) // 2]
        min_pain = float("inf")
        for cand in strikes:
            pain = 0.0
            for k, ce_oi, pe_oi in strike_oi:
                if cand > k:
                    pain += (cand - k) * ce_oi
                elif cand < k:
                    pain += (k - cand) * pe_oi
            if pain < min_pain:
                min_pain = pain
                best_strike = cand
        return best_strike

    _calculate_seller_max_pain = _calculate_max_pain
