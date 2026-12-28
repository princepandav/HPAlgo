"""Configuration and normalized data models for Live Broker Option Greeks."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, TypedDict

SOURCE_BROKER_LIVE = "broker_live"

DEFAULT_UNDERLYINGS_SPEC = "NIFTY:NFO,SENSEX:BFO"
DEFAULT_POLL_SECONDS = 60
DEFAULT_RETENTION_DAYS = 30
DEFAULT_UNSUPPORTED_COOLDOWN_SEC = 900


@dataclass(frozen=True)
class TargetSpec:
    """One tracked underlying/options-exchange pair."""

    underlying: str
    exchange: str


@dataclass(frozen=True)
class LiveGreeksConfig:
    """Runtime configuration loaded from environment variables."""

    enabled: bool
    targets: tuple[TargetSpec, ...]
    poll_seconds: int
    retention_days: int
    unsupported_cooldown_sec: int


class GreekRow(TypedDict):
    """Normalized broker-native Greek leg ready for RAM and SQLite storage."""

    trading_date: str
    bucket_ts: int
    fetched_at: int
    underlying: str
    exchange: str
    expiry: str
    strike: float
    option_type: str
    iv: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None
    trade_volume: float | None
    broker: str
    source: str


def parse_targets(spec: str) -> tuple[TargetSpec, ...]:
    """Parse `NIFTY:NFO,SENSEX:BFO` into validated `TargetSpec` entries."""
    parsed: list[TargetSpec] = []
    seen: set[tuple[str, str]] = set()
    for part in (spec or "").split(","):
        item = part.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError(
                f"Invalid LIVE_GREEKS_UNDERLYINGS entry '{item}'. Expected SYMBOL:EXCHANGE."
            )
        underlying, exchange = (token.strip().upper() for token in item.split(":", 1))
        if not underlying or not exchange:
            raise ValueError(
                f"Invalid LIVE_GREEKS_UNDERLYINGS entry '{item}'. Expected SYMBOL:EXCHANGE."
            )
        key = (underlying, exchange)
        if key not in seen:
            seen.add(key)
            parsed.append(TargetSpec(underlying=underlying, exchange=exchange))
    if not parsed:
        raise ValueError("LIVE_GREEKS_UNDERLYINGS must contain at least one SYMBOL:EXCHANGE entry.")
    return tuple(parsed)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().upper() in ("1", "TRUE", "YES", "ON")


def _env_int(name: str, default: int, *, minimum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = int(raw.strip())
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


def load_config() -> LiveGreeksConfig:
    """Load Live Broker Option Greeks recorder settings from environment."""
    return LiveGreeksConfig(
        enabled=_env_bool("LIVE_GREEKS_COLLECTOR", True),
        targets=parse_targets(os.getenv("LIVE_GREEKS_UNDERLYINGS", DEFAULT_UNDERLYINGS_SPEC)),
        poll_seconds=_env_int(
            "LIVE_GREEKS_POLL_SECONDS", DEFAULT_POLL_SECONDS, minimum=30
        ),
        retention_days=_env_int(
            "LIVE_GREEKS_RETENTION_DAYS", DEFAULT_RETENTION_DAYS, minimum=1
        ),
        unsupported_cooldown_sec=_env_int(
            "LIVE_GREEKS_UNSUPPORTED_COOLDOWN_SEC",
            DEFAULT_UNSUPPORTED_COOLDOWN_SEC,
            minimum=60,
        ),
    )


def build_health_state(
    *,
    status: str,
    row_count: int = 0,
    rejected_count: int = 0,
    message: str | None = None,
    issues: list[str] | None = None,
) -> dict[str, Any]:
    """Return a consistent health dictionary for poll logs and API responses."""
    return {
        "status": status,
        "row_count": row_count,
        "rejected_count": rejected_count,
        "message": message,
        "issues": list(issues or []),
    }
