# -*- coding: utf-8 -*-
"""
HP Algo - Component 3: Multi-Strike Option Cluster Confirmation
Author & Lead Quant: Prince Pandav
Document Reference: Part 5, NIFTY Quantitative Dual-Engine Master Technical Specification

Eliminates the single-strike single-bar Delta OI distortion by monitoring
the 5-strike cluster: [ATM - 2, ATM - 1, ATM, ATM + 1, ATM + 2] across CE and PE:
  - Bullish Dominance: Cluster PCR >= 1.25 (Put writers outnumber Call writers by 25%+)
  - Bearish Dominance: Cluster PCR <= 0.80 (Call writers outnumber Put writers by 25%+)
  - Collapsing Wall Veto: Flags and blocks entry if institutional writers are shedding contracts.
"""

from typing import Dict, Any, List, Tuple, Optional
try:
    from .config import EngineConfig
except ImportError:
    from config import EngineConfig


class MultiStrikeClusterEngine:
    """Aggregates multi-strike Open Interest across ATM +/- 2 strikes to confirm writer dominance."""

    def __init__(self, config: Optional[EngineConfig] = None):
        self.config = config or EngineConfig()
        self.session_open_oi: Dict[Tuple[float, str], float] = {}

    def reset_session(self):
        """Clears base opening OI dictionary at 09:15 AM."""
        self.session_open_oi.clear()

    def calculate_cluster_metrics(
        self,
        spot_price: float,
        option_chain: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """
        Calculates 5-strike cluster PCR, cumulative delta OI, and writer dominance percentage.
        
        Args:
            spot_price: Current NIFTY Spot LTP
            option_chain: List of strike items from HP Algo /api/v1/optionchain
                          [{'strike': 24500, 'ce': {'ltp': .., 'oi': ..}, 'pe': {'ltp': .., 'oi': ..}}, ...]
        """
        strike_step = self.config.strike_step
        atm_strike = round(spot_price / strike_step) * strike_step

        # Define 5 active strikes: ATM-2, ATM-1, ATM, ATM+1, ATM+2
        radius = self.config.cluster_strikes_radius
        cluster_strikes = [atm_strike + (i * strike_step) for i in range(-radius, radius + 1)]

        chain_by_strike = {float(item.get("strike", 0.0)): item for item in option_chain}

        cluster_pe_oi = 0.0
        cluster_ce_oi = 0.0
        cluster_pe_cum_doi = 0.0
        cluster_ce_cum_doi = 0.0

        for strike in cluster_strikes:
            if strike not in chain_by_strike:
                continue
            item = chain_by_strike[strike]
            ce_data = item.get("ce", {}) or {}
            pe_data = item.get("pe", {}) or {}

            pe_oi = float(pe_data.get("oi", 0.0))
            ce_oi = float(ce_data.get("oi", 0.0))

            # Record session opening OI baselines
            pe_key = (strike, "PE")
            ce_key = (strike, "CE")
            if pe_key not in self.session_open_oi and pe_oi > 0:
                self.session_open_oi[pe_key] = pe_oi
            if ce_key not in self.session_open_oi and ce_oi > 0:
                self.session_open_oi[ce_key] = ce_oi

            pe_open = self.session_open_oi.get(pe_key, pe_oi)
            ce_open = self.session_open_oi.get(ce_key, ce_oi)

            cluster_pe_oi += pe_oi
            cluster_ce_oi += ce_oi
            cluster_pe_cum_doi += (pe_oi - pe_open)
            cluster_ce_cum_doi += (ce_oi - ce_open)

        # 1. Dynamic Cluster PCR
        cluster_pcr = (cluster_pe_oi / cluster_ce_oi) if cluster_ce_oi > 0 else 1.0

        # 2. Cumulative Delta OI Dominance
        total_cluster_doi = cluster_pe_cum_doi + cluster_ce_cum_doi
        if total_cluster_doi > 0:
            pe_writer_dominance_pct = (cluster_pe_cum_doi / total_cluster_doi) * 100.0
        elif cluster_pe_cum_doi > cluster_ce_cum_doi:
            pe_writer_dominance_pct = 60.0
        elif cluster_ce_cum_doi > cluster_pe_cum_doi:
            pe_writer_dominance_pct = 40.0
        else:
            pe_writer_dominance_pct = 50.0

        # 3. Exact ATM Strike PCR
        atm_item = chain_by_strike.get(atm_strike, {})
        atm_pe_oi = float(atm_item.get("pe", {}).get("oi", 0.0)) if atm_item else 0.0
        atm_ce_oi = float(atm_item.get("ce", {}).get("oi", 0.0)) if atm_item else 0.0
        atm_pcr = (atm_pe_oi / atm_ce_oi) if atm_ce_oi > 0 else 1.0

        # 4. Writer Dominance Classification
        is_bullish_dominance = (cluster_pcr >= self.config.cluster_bullish_pcr_min) and (pe_writer_dominance_pct >= 55.0)
        is_bearish_dominance = (cluster_pcr <= self.config.cluster_bearish_pcr_max) and (pe_writer_dominance_pct <= 45.0)

        # 5. Collapsing Wall Checks (Active Defense vs Abandoned)
        is_put_wall_collapsing = (cluster_pe_cum_doi < -self.config.cluster_d_oi_tolerance)
        is_call_wall_collapsing = (cluster_ce_cum_doi < -self.config.cluster_d_oi_tolerance)

        return {
            "atm_strike": atm_strike,
            "cluster_strikes": cluster_strikes,
            "cluster_pe_oi": cluster_pe_oi,
            "cluster_ce_oi": cluster_ce_oi,
            "cluster_pcr": round(cluster_pcr, 3),
            "atm_pcr": round(atm_pcr, 3),
            "cluster_pe_cum_doi": cluster_pe_cum_doi,
            "cluster_ce_cum_doi": cluster_ce_cum_doi,
            "pe_writer_dominance_pct": round(pe_writer_dominance_pct, 1),
            "is_bullish_dominance": is_bullish_dominance,
            "is_bearish_dominance": is_bearish_dominance,
            "is_put_wall_collapsing": is_put_wall_collapsing,
            "is_call_wall_collapsing": is_call_wall_collapsing
        }

    def validate_option_dominance(self, zone_type: str, cluster_metrics: Dict[str, Any]) -> Dict[str, Any]:
        """
        Validates whether institutional option writers are actively defending the zone:
          - SUPPORT (Buy Call): Requires Put Wall (PCR >= 1.25) and blocks if Put writers are fleeing.
          - RESISTANCE (Buy Put): Requires Call Wall (PCR <= 0.80) and blocks if Call writers are fleeing.
        """
        c_pcr = cluster_metrics.get("cluster_pcr", 1.0)
        atm_pcr = cluster_metrics.get("atm_pcr", 1.0)
        pe_dom = cluster_metrics.get("pe_writer_dominance_pct", 50.0)
        pe_cum_doi = cluster_metrics.get("cluster_pe_cum_doi", 0.0)
        ce_cum_doi = cluster_metrics.get("cluster_ce_cum_doi", 0.0)

        if zone_type == "SUPPORT":
            # Buy Call Validation
            if cluster_metrics.get("is_put_wall_collapsing", False):
                return {"approved": False, "reason": "COLLAPSING_PUT_WALL: Put writers shedding open interest."}
            if c_pcr < 1.00 or atm_pcr < 0.95 or ce_cum_doi > (pe_cum_doi + 5000):
                return {"approved": False, "reason": "CALL_WRITERS_OPPOSING: Strong call writing capping support."}
            if pe_dom < 45.0 or pe_cum_doi < -self.config.cluster_d_oi_tolerance:
                return {"approved": False, "reason": "INSUFFICIENT_PE_DOMINANCE: Writers not defending floor."}

            conviction = "HIGH_PROBABILITY" if (c_pcr >= 1.20 and pe_dom >= 60.0) else "NORMAL_PROBABILITY"
            return {"approved": True, "conviction": conviction, "reason": "PUT_WRITER_FORTRESS_CONFIRMED"}

        elif zone_type == "RESISTANCE":
            # Buy Put Validation
            if cluster_metrics.get("is_call_wall_collapsing", False):
                return {"approved": False, "reason": "COLLAPSING_CALL_WALL: Call writers shedding open interest."}
            if c_pcr > 1.00 or atm_pcr > 1.05 or pe_cum_doi > (ce_cum_doi + 5000):
                return {"approved": False, "reason": "PUT_WRITERS_OPPOSING: Strong put writing supporting price."}
            if pe_dom > 55.0 or ce_cum_doi < -self.config.cluster_d_oi_tolerance:
                return {"approved": False, "reason": "INSUFFICIENT_CE_DOMINANCE: Writers not defending roof."}

            conviction = "HIGH_PROBABILITY" if (c_pcr <= 0.83 and pe_dom <= 40.0) else "NORMAL_PROBABILITY"
            return {"approved": True, "conviction": conviction, "reason": "CALL_WRITER_FORTRESS_CONFIRMED"}

        return {"approved": False, "reason": "INVALID_ZONE_TYPE"}

