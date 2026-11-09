# -*- coding: utf-8 -*-
"""
HP Algo - NIFTY Quantitative Dual-Engine Package
Author & Lead Quant: Prince Pandav
Document Reference: NIFTY Quantitative Dual-Engine Master Technical Specification (Version 3.0)

Production package exporting:
  - EngineConfig: Master parameter dictionary
  - Models: PriceOISnapshot, PastAnchor, ConsolidationBox, TradePosition, DayState, TradeSignal
  - Component 1: FuturesPriceOIEngine (4-Quadrant Price-OI Matrix)
  - Component 2: ConsolidationFuelEngine (Coiling Box & Volatility Contraction)
  - Component 3: MultiStrikeClusterEngine (5-Strike ATM +/- 2 PCR Dominance)
  - Component 4: RetestSweepEngine (1-Minute Retest Sweep & Dynamic Discount Zone)
  - Component 5: InstitutionalRiskEngine (Pure 1:3 Execution, Clamped SL, BE Shield)
"""

from .config import EngineConfig
from .models import (
    PriceOISnapshot,
    PastAnchor,
    ConsolidationBox,
    ZoneBuildupState,
    TradePosition,
    TradeLogEntry,
    DayState,
    TradeSignal,
    OptionDepthProfile
)
from .futures_engine import FuturesPriceOIEngine
from .fuel_engine import ConsolidationFuelEngine
from .cluster_engine import MultiStrikeClusterEngine
from .sweep_engine import RetestSweepEngine
from .risk_engine import InstitutionalRiskEngine
from .option_depth_engine import OptionDepthMicrostructureEngine
from .data_feed import DualEngineDataFeed
from .runner import NiftyDualEngineRunner

__all__ = [
    "EngineConfig",
    "PriceOISnapshot",
    "PastAnchor",
    "ConsolidationBox",
    "ZoneBuildupState",
    "TradePosition",
    "TradeLogEntry",
    "DayState",
    "TradeSignal",
    "OptionDepthProfile",
    "FuturesPriceOIEngine",
    "ConsolidationFuelEngine",
    "MultiStrikeClusterEngine",
    "RetestSweepEngine",
    "InstitutionalRiskEngine",
    "OptionDepthMicrostructureEngine",
    "DualEngineDataFeed",
    "NiftyDualEngineRunner"
]

