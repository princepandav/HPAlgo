# -*- coding: utf-8 -*-
"""
HP Algo - Multi-Expiry OI Time Machine & Per-Strike State Machine Package.
"""

from .config import OITimeMachineConfig, resolve_exchanges
from .engine import OITimeMachineEngine
from .matrix_engine import MultiExpiryMatrixEngine
from .memory_store import InMemoryTimeMachineStore
from .models import (
    ExpirySlot,
    ExpiryTier,
    MatrixStrikeRow,
    OITimeMachineSnapshot,
    OptionContractMeta,
    QuoteTick,
    RolloverSignal,
    StateTransitionEvent,
    StrikeLegState,
    StrikeLifecycleState,
)
from .openalgo_adapter import (
    OpenAlgoAngelAdapter,
    classify_weekly_monthly_quarterly,
    normalize_history_dataframe,
)
from .strike_state_machine import StrikeStateMachine
from .time_machine_db import OITimeMachineDB
from .validator import validate_chart_bundle_data, validate_live_snapshot_frame

__all__ = [
    "OITimeMachineConfig",
    "resolve_exchanges",
    "ExpiryTier",
    "StrikeLifecycleState",
    "ExpirySlot",
    "OptionContractMeta",
    "QuoteTick",
    "StrikeLegState",
    "StateTransitionEvent",
    "RolloverSignal",
    "MatrixStrikeRow",
    "OITimeMachineSnapshot",
    "OpenAlgoAngelAdapter",
    "classify_weekly_monthly_quarterly",
    "normalize_history_dataframe",
    "OITimeMachineDB",
    "StrikeStateMachine",
    "MultiExpiryMatrixEngine",
    "InMemoryTimeMachineStore",
    "OITimeMachineEngine",
    "validate_live_snapshot_frame",
    "validate_chart_bundle_data",
]
