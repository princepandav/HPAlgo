"""Query service for Live Broker Option Greeks (L1 RAM + L2 SQLite only).

Never calls the broker from request threads — browser tabs read strictly from
L1 RAM and `db/live_greeks.db` populated by `LiveGreeksCollector`.
"""

from __future__ import annotations

from typing import Any

from database import live_greeks_db
from services.live_greeks.collector import get_live_greeks_collector
from services.live_greeks.memory_store import LiveGreeksMemoryStore
from services.live_greeks.memory_store import memory_store as default_memory_store
from services.live_greeks.models import SOURCE_BROKER_LIVE


def get_status() -> dict[str, Any]:
    """Return collector status and health metadata."""
    return get_live_greeks_collector().get_status()


def get_snapshot(
    underlying: str,
    exchange: str,
    expiry: str,
    *,
    store: LiveGreeksMemoryStore = default_memory_store,
    db_module: Any = live_greeks_db,
) -> dict[str, Any]:
    """Return the latest full-chain broker snapshot for one expiry."""
    u = underlying.strip().upper()
    ex = exchange.strip().upper()
    exp = expiry.strip().replace("-", "").upper()

    bucket_ts, rows, health = store.get_latest(u, ex, exp)
    data_location = "memory"
    if not rows:
        db_ts, db_rows = db_module.get_latest_snapshot(u, ex, exp)
        if db_rows:
            bucket_ts, rows = db_ts, db_rows
            data_location = "sqlite"
        else:
            data_location = "empty"

    return {
        "underlying": u,
        "exchange": ex,
        "expiry": exp,
        "bucket_ts": bucket_ts,
        "source": SOURCE_BROKER_LIVE,
        "data_location": data_location,
        "health": health,
        "rows": rows,
    }


def get_series(
    underlying: str,
    exchange: str,
    expiry: str,
    strike: float,
    days: int = 1,
    *,
    store: LiveGreeksMemoryStore = default_memory_store,
    db_module: Any = live_greeks_db,
) -> dict[str, Any]:
    """Return recorded CE/PE Greek time series for one strike across `days` sessions."""
    u = underlying.strip().upper()
    ex = exchange.strip().upper()
    exp = expiry.strip().replace("-", "").upper()
    strike_val = float(strike)

    db_rows = db_module.get_greek_series(u, ex, exp, strike_val, days=days)
    ram_rows = store.get_session_series(u, ex, exp, strike_val)

    merged: dict[tuple[int, str], dict[str, Any]] = {}
    for row in db_rows:
        merged[(int(row["bucket_ts"]), str(row["option_type"]))] = dict(row)
    for row in ram_rows:
        merged[(int(row["bucket_ts"]), str(row["option_type"]))] = dict(row)

    ordered = [merged[key] for key in sorted(merged, key=lambda item: (item[0], item[1]))]
    ce_points = [row for row in ordered if row["option_type"] == "CE"]
    pe_points = [row for row in ordered if row["option_type"] == "PE"]

    return {
        "underlying": u,
        "exchange": ex,
        "expiry": exp,
        "strike": strike_val,
        "days": days,
        "source": SOURCE_BROKER_LIVE,
        "series": {
            "CE": ce_points,
            "PE": pe_points,
        },
    }


def get_expiries(
    underlying: str,
    exchange: str,
    *,
    db_module: Any = live_greeks_db,
) -> dict[str, Any]:
    """Return active current/next expiry slots merged with SQLite coverage counts."""
    u = underlying.strip().upper()
    ex = exchange.strip().upper()
    recorded = {
        row["expiry"]: dict(row) for row in db_module.get_recorded_expiries(u, ex)
    }
    status = get_status()
    slot_map = {
        s["expiry"]: s["expiry_slot"]
        for s in status.get("slots", [])
        if s["underlying"] == u and s["exchange"] == ex
    }

    combined: list[dict[str, Any]] = []
    seen: set[str] = set()
    for exp, slot_name in slot_map.items():
        seen.add(exp)
        info = recorded.get(exp)
        combined.append(
            {
                "expiry": exp,
                "expiry_slot": slot_name,
                "min_ts": info["min_ts"] if info else None,
                "max_ts": info["max_ts"] if info else None,
                "bucket_count": info["bucket_count"] if info else 0,
                "row_count": info["row_count"] if info else 0,
            }
        )
    for exp, info in recorded.items():
        if exp in seen:
            continue
        combined.append(
            {
                "expiry": exp,
                "expiry_slot": "recorded",
                "min_ts": info["min_ts"],
                "max_ts": info["max_ts"],
                "bucket_count": info["bucket_count"],
                "row_count": info["row_count"],
            }
        )

    return {
        "underlying": u,
        "exchange": ex,
        "expiries": combined,
    }
