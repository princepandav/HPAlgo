"""Thread-safe L1 RAM cache for live broker Option Greeks snapshots.

Uses OpenAlgo's shared `LockedTTLCache` with bounded capacity so viewing or
polling multiple expiries across a 24x7 server never leaks memory.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from services.live_greeks.models import GreekRow
from utils import real_threading
from utils.thread_safe_cache import LockedTTLCache

_MAX_SERIES_CACHE_KEYS = 16
_MAX_SESSION_BUCKETS = 400  # Covers a full 375-minute NSE/BSE session + buffer.
_CACHE_TTL_SECONDS = 24 * 60 * 60


class LiveGreeksMemoryStore:
    """Bounded L1 RAM store holding latest chains and active-day ring buffers."""

    def __init__(
        self,
        maxsize: int = _MAX_SERIES_CACHE_KEYS,
        ttl: float = _CACHE_TTL_SECONDS,
        max_buckets: int = _MAX_SESSION_BUCKETS,
    ):
        self._entries = LockedTTLCache(maxsize=maxsize, ttl=ttl)
        self._health: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._lock = real_threading.RLock()
        self._max_buckets = max_buckets
        self._trading_date: str | None = None

    @staticmethod
    def _key(underlying: str, exchange: str, expiry: str) -> tuple[str, str, str]:
        return (underlying.upper(), exchange.upper(), expiry.upper())

    def ensure_trading_date(self, trading_date: str) -> bool:
        """Clear session buffers when IST trading date rolls over.

        Returns:
            True if buffers were cleared for a new session date.
        """
        with self._lock:
            if self._trading_date is None:
                self._trading_date = trading_date
                return False
            if self._trading_date == trading_date:
                return False
            self._trading_date = trading_date
            self._entries.clear()
            self._health.clear()
            return True

    def put_snapshot(
        self,
        *,
        underlying: str,
        exchange: str,
        expiry: str,
        trading_date: str,
        bucket_ts: int,
        rows: list[GreekRow],
        health: dict[str, Any],
    ) -> None:
        """Store one validated expiry snapshot in L1 RAM."""
        self.ensure_trading_date(trading_date)
        key = self._key(underlying, exchange, expiry)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = {
                    "latest_bucket_ts": int(bucket_ts),
                    "latest_rows": list(rows),
                    "buckets": deque(maxlen=self._max_buckets),
                    "by_ts": {},
                }
                self._entries[key] = entry
            else:
                if int(bucket_ts) >= int(entry["latest_bucket_ts"]):
                    entry["latest_bucket_ts"] = int(bucket_ts)
                    entry["latest_rows"] = list(rows)

            ts_int = int(bucket_ts)
            if ts_int not in entry["by_ts"]:
                if len(entry["buckets"]) == self._max_buckets:
                    evicted_ts = entry["buckets"].popleft()
                    entry["by_ts"].pop(evicted_ts, None)
                entry["buckets"].append(ts_int)
            entry["by_ts"][ts_int] = list(rows)
            self._health[key] = dict(health)

    def put_health(
        self,
        *,
        underlying: str,
        exchange: str,
        expiry: str,
        health: dict[str, Any],
    ) -> None:
        """Update health metadata without mutating cached snapshot rows."""
        key = self._key(underlying, exchange, expiry)
        with self._lock:
            self._health[key] = dict(health)

    def get_latest(
        self, underlying: str, exchange: str, expiry: str
    ) -> tuple[int | None, list[GreekRow], dict[str, Any] | None]:
        """Return `(latest_bucket_ts, rows_copy, health_copy)` from L1 RAM."""
        key = self._key(underlying, exchange, expiry)
        with self._lock:
            entry = self._entries.get(key)
            health = self._health.get(key)
            if entry is None:
                return None, [], (dict(health) if health is not None else None)
            return (
                int(entry["latest_bucket_ts"]),
                list(entry["latest_rows"]),
                (dict(health) if health is not None else None),
            )

    def get_session_series(
        self, underlying: str, exchange: str, expiry: str, strike: float
    ) -> list[GreekRow]:
        """Return ordered CE/PE rows for one strike from the RAM ring buffer."""
        key = self._key(underlying, exchange, expiry)
        target = float(strike)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return []
            result: list[GreekRow] = []
            for ts in entry["buckets"]:
                rows = entry["by_ts"].get(ts, ())
                for row in rows:
                    if abs(float(row["strike"]) - target) < 1e-6:
                        result.append(row)
            return result

    def get_all_health(self) -> dict[tuple[str, str, str], dict[str, Any]]:
        """Return a snapshot copy of health metadata for all tracked expiries."""
        with self._lock:
            return {key: dict(val) for key, val in self._health.items()}

    def clear(self) -> None:
        """Clear all cached snapshots and health entries."""
        with self._lock:
            self._entries.clear()
            self._health.clear()
            self._trading_date = None


memory_store = LiveGreeksMemoryStore()
