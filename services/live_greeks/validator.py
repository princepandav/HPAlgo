"""Validation for broker-native live Option Greeks snapshot payloads."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from services.live_greeks.models import SOURCE_BROKER_LIVE, GreekRow, build_health_state

_VALID_OPTION_TYPES = ("CE", "PE")
_MAX_IV_PCT = 2000.0
_DELTA_BOUND = 1.05


def _to_finite_float(raw: Any) -> float | None:
    """Convert numeric or numeric-string value to finite float, else None."""
    if raw is None or isinstance(raw, bool) or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _clean_metric(name: str, raw: Any, issues: set[str]) -> float | None:
    """Validate one Greek metric independently; invalid values become None."""
    value = _to_finite_float(raw)
    if value is None:
        return None
    if name == "iv":
        if not (0.0 < value < _MAX_IV_PCT):
            issues.add("INVALID_IV")
            return None
        return value
    if name == "delta":
        if not (-_DELTA_BOUND <= value <= _DELTA_BOUND):
            issues.add("DELTA_OUT_OF_RANGE")
            return None
        return value
    if name == "gamma":
        if value < 0.0:
            issues.add("NEGATIVE_GAMMA")
            return None
        return value
    if name == "vega":
        if value < 0.0:
            issues.add("NEGATIVE_VEGA")
            return None
        return value
    if name == "trade_volume":
        if value < 0.0:
            issues.add("NEGATIVE_VOLUME")
            return None
        return value
    # theta can legitimately be positive or negative for deep ITM European options.
    return value


def validate_greek_rows(
    raw_rows: Sequence[Mapping[str, Any]],
    *,
    underlying: str,
    exchange: str,
    expiry: str,
    broker: str,
    trading_date: str,
    bucket_ts: int,
    fetched_at: int,
) -> tuple[list[GreekRow], int, dict[str, Any]]:
    """Validate and normalize broker Greek rows for one expiry snapshot.

    Rows with invalid strike/option_type or zero valid Greek values are
    rejected and counted. Duplicate `(strike, option_type)` entries within the
    same snapshot keep the latest occurrence.

    Returns:
        Tuple of `(valid_rows, rejected_count, health_dict)`.
    """
    deduped: dict[tuple[float, str], GreekRow] = {}
    rejected_count = 0
    issues: set[str] = set()
    u = underlying.upper()
    ex = exchange.upper()
    exp = expiry.upper()
    broker_name = broker.strip().lower()

    for raw in raw_rows:
        option_type = str(raw.get("option_type") or "").strip().upper()
        strike = _to_finite_float(raw.get("strike"))
        if option_type not in _VALID_OPTION_TYPES or strike is None or strike <= 0.0:
            rejected_count += 1
            issues.add("INVALID_CONTRACT_KEY")
            continue

        iv = _clean_metric("iv", raw.get("iv"), issues)
        delta = _clean_metric("delta", raw.get("delta"), issues)
        gamma = _clean_metric("gamma", raw.get("gamma"), issues)
        theta = _clean_metric("theta", raw.get("theta"), issues)
        vega = _clean_metric("vega", raw.get("vega"), issues)
        trade_volume = _clean_metric("trade_volume", raw.get("trade_volume"), issues)

        if all(metric is None for metric in (iv, delta, gamma, theta, vega)):
            rejected_count += 1
            issues.add("EMPTY_GREEKS_ROW")
            continue

        deduped[(strike, option_type)] = GreekRow(
            trading_date=trading_date,
            bucket_ts=int(bucket_ts),
            fetched_at=int(fetched_at),
            underlying=u,
            exchange=ex,
            expiry=exp,
            strike=strike,
            option_type=option_type,
            iv=iv,
            delta=delta,
            gamma=gamma,
            theta=theta,
            vega=vega,
            trade_volume=trade_volume,
            broker=broker_name,
            source=SOURCE_BROKER_LIVE,
        )

    valid_rows = [
        deduped[key] for key in sorted(deduped, key=lambda item: (item[0], item[1]))
    ]
    if not valid_rows:
        status = "empty" if rejected_count == 0 else "error"
        msg = (
            "Broker returned no Greek rows"
            if rejected_count == 0
            else f"All {rejected_count} broker Greek rows failed validation"
        )
    elif rejected_count > 0 or issues:
        status = "partial"
        msg = f"Accepted {len(valid_rows)} rows ({rejected_count} rejected)"
    else:
        status = "ok"
        msg = None

    return (
        valid_rows,
        rejected_count,
        build_health_state(
            status=status,
            row_count=len(valid_rows),
            rejected_count=rejected_count,
            message=msg,
            issues=sorted(issues),
        ),
    )
