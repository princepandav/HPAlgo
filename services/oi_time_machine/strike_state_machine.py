# -*- coding: utf-8 -*-
"""
Per-Strike OI State Machine (Past-to-Current Memory).

Tracks every individual (expiry, strike, CE/PE) contract across time with:
  - Spot price, timestamp, option price, volume, and OI
  - OI-weighted seller average entry price & entry spot
  - Buyer-noise elimination (Volume/OI churn + dwell persistence + price signature)
  - Deterministic lifecycle state transitions (DORMANT, BUYER_NOISE, ACCUMULATING,
    SEATED_FORTRESS, CONTESTED_ABSORPTION, TRAPPED_PRESSURE, SHORT_COVERING_UNWIND,
    PROFIT_BOOKING_DECAY, ROLLOVER_OUT, ROLLOVER_IN)
"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .config import OITimeMachineConfig
from .models import (
    ExpirySlot,
    StateTransitionEvent,
    StrikeLegState,
    StrikeLifecycleState,
)
from services.oi_units import units_per_oi


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


class StrikeStateMachine:
    """
    Maintains an in-memory dictionary of StrikeLegState objects keyed by
    (expiry, strike, option_type) and updates them sequentially from past to current.
    """

    def __init__(self, config: OITimeMachineConfig) -> None:
        self.config = config
        self.nodes: Dict[Tuple[str, float, str], StrikeLegState] = {}
        self.transitions: List[StateTransitionEvent] = []

    def reset(self) -> None:
        self.nodes.clear()
        self.transitions.clear()

    def get_node(self, expiry: str, strike: float, option_type: str) -> Optional[StrikeLegState]:
        return self.nodes.get((expiry.upper(), float(strike), option_type.upper()))

    def get_nodes_for_strike(self, strike: float) -> List[StrikeLegState]:
        target = float(strike)
        return sorted(
            [n for (_, k, _), n in self.nodes.items() if abs(k - target) < 1e-6],
            key=lambda n: (n.dte, n.option_type),
        )

    def update_leg(
        self,
        *,
        timestamp: datetime,
        spot_price: float,
        slot: ExpirySlot,
        strike: float,
        option_type: str,
        leg_data: Dict,
    ) -> Tuple[StrikeLegState, Optional[StateTransitionEvent]]:
        """Update or create the state machine node for one (expiry, strike, option_type)."""
        exp = slot.expiry.upper()
        opt = option_type.upper()
        k = float(strike)
        key = (exp, k, opt)

        oi = float(leg_data.get("oi") or 0.0)
        opt_price = float(leg_data.get("ltp") or 0.0)
        volume = int(float(leg_data.get("volume") or 0))
        lot_size = int(leg_data.get("lotsize") or slot.lot_size or 1)
        iv = float(leg_data.get("iv") or 0.0)
        delta = float(leg_data.get("delta") or 0.0)
        gamma = float(leg_data.get("gamma") or 0.0)
        theta = float(leg_data.get("theta") or 0.0)
        vega = float(leg_data.get("vega") or 0.0)

        is_new = key not in self.nodes
        prev_ts: Optional[datetime] = None
        if is_new:
            node = StrikeLegState(
                expiry=exp,
                expiry_tier=slot.tier.value,
                dte=int(slot.dte),
                strike=k,
                option_type=opt,
                symbol=str(leg_data.get("symbol") or ""),
                lot_size=lot_size,
                first_seen_ts=timestamp,
                open_oi=oi,
                open_option_price=opt_price,
                open_spot=spot_price,
                prev_oi=oi,
                prev_option_price=opt_price,
                prev_spot=spot_price,
                peak_oi=oi,
                peak_oi_ts=timestamp,
                peak_oi_spot=spot_price,
                peak_oi_opt_price=opt_price,
                trough_oi=oi,
                peak_opt_price=opt_price,
                peak_opt_price_spot=spot_price,
                peak_opt_price_ts=timestamp,
                trough_opt_price=opt_price,
                seated_avg_opt_price=opt_price,
                seated_avg_spot=spot_price,
                seated_oi_weight=0.0,
            )
            self.nodes[key] = node
        else:
            node = self.nodes[key]
            # Handle same-timestamp idempotent refresh without double-counting deltas
            if node.timestamp == timestamp:
                return node, None
            prev_ts = node.timestamp
            # Across trading sessions, re-anchor open_oi to prior close (NSE Change OI convention)
            if node.timestamp is not None and timestamp.date() != node.timestamp.date():
                node.open_oi = node.oi if node.oi > 0 else oi
                node.open_option_price = node.option_price if node.option_price > 0 else opt_price
                node.open_spot = node.spot_price if node.spot_price > 0 else spot_price
            node.prev_oi = node.oi
            node.prev_option_price = node.option_price
            node.prev_spot = node.spot_price
            node.dte = int(slot.dte)
            node.expiry_tier = slot.tier.value
            if leg_data.get("symbol"):
                node.symbol = str(leg_data.get("symbol"))

        # Update current snapshot values
        node.timestamp = timestamp
        node.spot_price = spot_price
        node.option_price = opt_price
        node.open_price = float(leg_data.get("open") or opt_price)
        node.high_price = float(leg_data.get("high") or opt_price)
        node.low_price = float(leg_data.get("low") or opt_price)
        node.prev_close = float(leg_data.get("prev_close") or 0.0)
        node.bid = float(leg_data.get("bid") or 0.0)
        node.ask = float(leg_data.get("ask") or 0.0)
        node.volume = volume
        node.oi = oi
        node.iv = iv
        node.delta = delta
        node.gamma = gamma
        node.theta = theta
        node.vega = vega
        node.total_bars += 1

        node.delta_oi = 0.0 if is_new else (oi - node.prev_oi)
        node.session_delta_oi = oi - node.open_oi
        node.delta_option_price = 0.0 if is_new else (opt_price - node.prev_option_price)
        node.delta_spot = 0.0 if is_new else (spot_price - node.prev_spot)

        if node.delta_oi > 0:
            node.cumulative_oi_added += node.delta_oi
        elif node.delta_oi < 0:
            node.cumulative_oi_shed += abs(node.delta_oi)

        # Update watermarks
        if oi >= node.peak_oi:
            node.peak_oi = oi
            node.peak_oi_ts = timestamp
            node.peak_oi_spot = spot_price
            node.peak_oi_opt_price = opt_price
        if node.trough_oi == 0.0 or (oi > 0 and oi < node.trough_oi):
            node.trough_oi = oi

        bar_high = max(opt_price, node.high_price)
        if bar_high >= node.peak_opt_price:
            node.peak_opt_price = bar_high
            node.peak_opt_price_spot = spot_price
            node.peak_opt_price_ts = timestamp
        bar_low = node.low_price if node.low_price > 0 else opt_price
        if node.trough_opt_price == 0.0 or (bar_low > 0 and bar_low < node.trough_opt_price):
            node.trough_opt_price = bar_low

        # Spot proximity visit memory
        zone_buf = max(self.config.min_zone_buffer_pts, spot_price * self.config.zone_buffer_pct)
        in_strike_zone = spot_price > 0 and abs(spot_price - k) <= zone_buf
        if in_strike_zone:
            node.spot_visit_count += 1
            node.last_spot_visit_ts = timestamp

        # ------------------------------------------------------------------
        # Buyer-Noise Elimination & Seller Purity Scoring
        # ------------------------------------------------------------------
        if oi <= 0:
            node.churn_ratio = float(volume) if volume > 0 else 0.0
            node.retention_factor = 0.0
            node.persistence_factor = 0.0
            node.seller_edge_factor = 0.0
            node.seller_purity = 0.0
        else:
            node.churn_ratio = volume / max(oi, 1.0)
            excess_churn = max(0.0, node.churn_ratio - self.config.churn_neutral_ratio)
            node.retention_factor = 1.0 / (1.0 + self.config.churn_penalty_slope * excess_churn)

            # Dwell persistence: did OI stay seated >= active threshold & survive churn?
            if oi >= self.config.min_oi_for_active_node and node.churn_ratio <= self.config.churn_neutral_ratio * 2.5:
                node.dwell_bars += 1
            else:
                node.dwell_bars = max(0, node.dwell_bars - 1)

            if node.total_bars == 1:
                node.persistence_factor = 0.70 if oi >= self.config.min_oi_for_active_node else 0.45
            else:
                dwell_ratio = min(1.0, node.dwell_bars / max(1, self.config.persistence_target_bars))
                stability = min(1.0, oi / max(node.peak_oi, 1.0))
                node.persistence_factor = _clamp(0.40 + 0.40 * dwell_ratio + 0.20 * stability, 0.20, 1.0)

            # Seller signature vs buyer chase (normalized to 60s baseline so 15s vs 60s polling behaves consistently)
            elapsed_sec = (timestamp - prev_ts).total_seconds() if (not is_new and prev_ts is not None) else 0.0
            poll_scale = _clamp(elapsed_sec / 60.0, 0.25, 4.0) if (not is_new and elapsed_sec >= 5.0) else 1.0
            sig_doi = max(self.config.min_delta_oi_significant * poll_scale, oi * 0.015 * poll_scale)
            price_tol = max(0.5, opt_price * self.config.price_decay_tolerance_pct)
            adverse_tol = max(1.0, opt_price * self.config.trapped_price_adverse_pct)
            if is_new:
                node.seller_edge_factor = 1.0
            elif node.delta_oi >= sig_doi and node.delta_option_price <= price_tol:
                node.writer_bars += 1
                node.seller_edge_factor = 1.12
            elif node.delta_oi >= sig_doi and node.delta_option_price > adverse_tol:
                node.buyer_noise_bars += 1
                node.seller_edge_factor = 0.75
            elif node.delta_oi <= -sig_doi and node.delta_option_price > 0:
                node.unwind_bars += 1
                node.seller_edge_factor = 0.85
            else:
                node.seller_edge_factor = 1.0

            node.seller_purity = _clamp(
                node.retention_factor * node.persistence_factor * node.seller_edge_factor,
                0.05,
                1.0,
            )

        node.effective_seller_oi = oi * node.seller_purity
        node.buyer_eliminated_oi = max(0.0, oi - node.effective_seller_oi)

        # ------------------------------------------------------------------
        # OI-Weighted Seller Entry Cost Basis (Past -> Current)
        # ------------------------------------------------------------------
        if is_new and oi > 0 and opt_price > 0:
            node.seated_avg_opt_price = opt_price
            node.seated_avg_spot = spot_price
            node.seated_oi_weight = max(1.0, node.effective_seller_oi)
        elif not is_new and oi > 0:
            if node.delta_oi > 0 and opt_price > 0:
                add_w = node.delta_oi * max(0.15, node.retention_factor)
                total_w = node.seated_oi_weight + add_w
                if total_w > 0:
                    node.seated_avg_opt_price = (
                        node.seated_avg_opt_price * node.seated_oi_weight + opt_price * add_w
                    ) / total_w
                    node.seated_avg_spot = (
                        node.seated_avg_spot * node.seated_oi_weight + spot_price * add_w
                    ) / total_w
                    node.seated_oi_weight = total_w
            elif node.delta_oi < 0:
                node.seated_oi_weight = max(0.0, min(node.effective_seller_oi, node.seated_oi_weight + node.delta_oi))
            if node.seated_avg_opt_price <= 0 and opt_price > 0:
                node.seated_avg_opt_price = opt_price
                node.seated_avg_spot = spot_price

        # ------------------------------------------------------------------
        # Seller Capital Seated (INR Crores; converts MCX lot OI via oi_units)
        # ------------------------------------------------------------------
        raw_mult = leg_data.get("oi_units_per_count")
        oi_units_mult = (
            float(raw_mult)
            if isinstance(raw_mult, (int, float)) and raw_mult > 0
            else units_per_oi(
                self.config.exchange,
                lot_size,
                underlying=self.config.underlying,
                expiry=slot.expiry_date,
                if_unit_unknown=1.0,
            )
        )
        eff_oi_qty = node.effective_seller_oi * oi_units_mult
        if spot_price > 0 and eff_oi_qty > 0:
            otm_dist = max(0.0, k - spot_price) if opt == "CE" else max(0.0, spot_price - k)
            otm_ratio = min(0.5, otm_dist / spot_price)
            margin_rate = max(
                self.config.min_seller_margin_pct,
                self.config.seller_margin_pct * (1.0 - otm_ratio),
            )
            node.margin_seated_cr = (eff_oi_qty * spot_price * margin_rate) / 1e7
            node.premium_seated_cr = (eff_oi_qty * opt_price) / 1e7
            node.dex_seated_cr = (delta * eff_oi_qty * spot_price) / 1e7
            h_weight = float(self.config.horizon_weights.get(slot.tier.value, 1.0))
            node.seated_capital_score_cr = (node.margin_seated_cr + node.premium_seated_cr) * h_weight
            node.seller_pnl_per_unit = (
                node.seated_avg_opt_price - opt_price if node.seated_avg_opt_price > 0 else 0.0
            )
            node.seller_mtm_cr = (eff_oi_qty * node.seller_pnl_per_unit) / 1e7
        else:
            node.margin_seated_cr = 0.0
            node.premium_seated_cr = 0.0
            node.dex_seated_cr = 0.0
            node.seated_capital_score_cr = 0.0
            node.seller_pnl_per_unit = 0.0
            node.seller_mtm_cr = 0.0

        # ------------------------------------------------------------------
        # Deterministic State Machine Transition
        # ------------------------------------------------------------------
        poll_scale_cls = (
            _clamp((timestamp - prev_ts).total_seconds() / 60.0, 0.25, 4.0)
            if (not is_new and prev_ts is not None and (timestamp - prev_ts).total_seconds() >= 5.0)
            else 1.0
        )
        new_state, reason = self._classify_state(
            node, is_new=is_new, in_strike_zone=in_strike_zone, poll_scale=poll_scale_cls
        )
        prev_state = node.state
        transition: Optional[StateTransitionEvent] = None
        if new_state != prev_state:
            node.prev_state = prev_state
            node.state = new_state
            node.state_reason = reason
            node.last_transition_ts = timestamp
            if not is_new or new_state != StrikeLifecycleState.DORMANT.value:
                transition = StateTransitionEvent(
                    timestamp=timestamp,
                    underlying=self.config.underlying,
                    expiry=exp,
                    expiry_tier=slot.tier.value,
                    strike=k,
                    option_type=opt,
                    prev_state=prev_state,
                    new_state=new_state,
                    spot_price=spot_price,
                    option_price=opt_price,
                    oi=oi,
                    delta_oi=node.delta_oi,
                    delta_price=node.delta_option_price,
                    seller_purity=round(node.seller_purity, 3),
                    seated_capital_cr=round(node.seated_capital_score_cr, 2),
                    reason=reason,
                )
                self.transitions.append(transition)
        else:
            node.state_reason = reason

        return node, transition

    def force_rollover_state(
        self,
        *,
        timestamp: datetime,
        expiry: str,
        strike: float,
        option_type: str,
        new_state: StrikeLifecycleState,
        reason: str,
    ) -> Optional[StateTransitionEvent]:
        """Override a node state when cross-expiry rollover W->M or M->Q is detected."""
        node = self.get_node(expiry, strike, option_type)
        if node is None or node.state == new_state.value:
            return None
        prev_state = node.state
        node.prev_state = prev_state
        node.state = new_state.value
        node.state_reason = reason
        node.last_transition_ts = timestamp
        ev = StateTransitionEvent(
            timestamp=timestamp,
            underlying=self.config.underlying,
            expiry=node.expiry,
            expiry_tier=node.expiry_tier,
            strike=node.strike,
            option_type=node.option_type,
            prev_state=prev_state,
            new_state=new_state.value,
            spot_price=node.spot_price,
            option_price=node.option_price,
            oi=node.oi,
            delta_oi=node.delta_oi,
            delta_price=node.delta_option_price,
            seller_purity=round(node.seller_purity, 3),
            seated_capital_cr=round(node.seated_capital_score_cr, 2),
            reason=reason,
        )
        self.transitions.append(ev)
        return ev

    def _classify_state(
        self,
        node: StrikeLegState,
        *,
        is_new: bool,
        in_strike_zone: bool,
        poll_scale: float = 1.0,
    ) -> Tuple[str, str]:
        min_oi = self.config.min_oi_for_active_node
        if node.oi < min_oi:
            return StrikeLifecycleState.DORMANT.value, f"OI {node.oi:,.0f} below active threshold {min_oi:,.0f}"

        sig_drop = max(
            self.config.min_delta_oi_significant * poll_scale,
            node.prev_oi * self.config.covering_oi_drop_pct * poll_scale,
        )
        sig_add = max(
            self.config.min_delta_oi_significant * poll_scale,
            node.prev_oi * 0.01 * poll_scale,
        )

        # 1. Active Unwinding (Short Covering vs Profit Booking)
        if not is_new and node.delta_oi <= -sig_drop:
            if node.delta_option_price > 0 or (
                node.seated_avg_opt_price > 0
                and node.option_price > node.seated_avg_opt_price * (1.0 + self.config.trapped_price_adverse_pct)
            ):
                return (
                    StrikeLifecycleState.SHORT_COVERING_UNWIND.value,
                    f"Short covering: OI shed {node.delta_oi:,.0f} while opt price rose to {node.option_price:.2f}",
                )
            return (
                StrikeLifecycleState.PROFIT_BOOKING_DECAY.value,
                f"Writer profit booking: OI shed {node.delta_oi:,.0f} with decaying premium {node.option_price:.2f}",
            )

        # 2. Buyer Noise Elimination
        if (
            node.churn_ratio > self.config.churn_neutral_ratio * 2.2
            and node.seller_purity < 0.45
        ) or node.seller_purity < 0.30:
            return (
                StrikeLifecycleState.BUYER_NOISE.value,
                f"High churn ({node.churn_ratio:.2f}x Vol/OI, purity {node.seller_purity:.2f}); discounted as buyer flow",
            )

        # 3. Trapped Seller Pressure (Spot breached strike & seller MTM underwater)
        breached = (
            (node.option_type == "PE" and node.spot_price > 0 and node.spot_price < node.strike)
            or (node.option_type == "CE" and node.spot_price > 0 and node.spot_price > node.strike)
        )
        adverse_cost = (
            node.seated_avg_opt_price > 0
            and node.option_price > node.seated_avg_opt_price * (1.0 + self.config.trapped_price_adverse_pct)
        )
        if breached and adverse_cost and node.oi >= min_oi * 2.0:
            return (
                StrikeLifecycleState.TRAPPED_PRESSURE.value,
                f"Sellers underwater: Spot {node.spot_price:.1f} breached {node.strike:.0f}; "
                f"opt {node.option_price:.2f} > avg entry {node.seated_avg_opt_price:.2f}",
            )

        # 4. Contested Zone Absorption (Spot sitting right at the strike while writers hold/defend)
        if in_strike_zone and node.seller_purity >= 0.45:
            return (
                StrikeLifecycleState.CONTESTED_ABSORPTION.value,
                f"Spot {node.spot_price:.1f} testing strike {node.strike:.0f} (visits={node.spot_visit_count}, "
                f"seated={node.seated_capital_score_cr:.2f} Cr)",
            )

        # 5. Seated Fortress (Long-held, high-purity seller capital in profit/control)
        if (
            node.oi >= min_oi * 5.0
            and node.seller_purity >= 0.55
            and (node.dwell_bars >= 2 or node.expiry_tier in ("MONTHLY", "QUARTERLY"))
        ):
            return (
                StrikeLifecycleState.SEATED_FORTRESS.value,
                f"Funds seated ({node.seated_capital_score_cr:.2f} Cr, purity={node.seller_purity:.2f}, "
                f"avg_entry={node.seated_avg_opt_price:.2f})",
            )

        # 6. Fresh Writer Accumulation
        if not is_new and node.delta_oi >= sig_add and node.delta_option_price <= max(1.0, node.option_price * self.config.price_decay_tolerance_pct):
            return (
                StrikeLifecycleState.ACCUMULATING.value,
                f"Writer accumulation: +{node.delta_oi:,.0f} OI at {node.option_price:.2f}",
            )

        return (
            StrikeLifecycleState.ACCUMULATING.value,
            f"Active seated positioning ({node.seated_capital_score_cr:.2f} Cr, purity={node.seller_purity:.2f})",
        )
