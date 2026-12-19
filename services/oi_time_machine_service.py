# -*- coding: utf-8 -*-
"""
HP Algo Service for Multi-Expiry OI Time Machine & Strike State Machine.

Bridges HP Algo's internal market-data services (without loopback HTTP calls)
to the `services.oi_time_machine` analytics engine and shares the DuckDB Time
Machine store (`db/oi_time_machine.duckdb`).
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from database.auth_db import get_auth_token_broker
from services.broker_busy import BrokerBusyError, broker_busy_result, is_broker_busy
from services.expiry_service import get_expiry_dates
from services.history_service import _enforce_rate_limit, get_history
from services.instruments_service import get_instruments
from services.quotes_service import get_multiquotes, import_broker_module
from services.oi_time_machine import (
    OITimeMachineConfig,
    OITimeMachineEngine,
    resolve_exchanges,
)
from utils.constants import VALID_EXCHANGES
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)

_ENGINES: LockedTTLCache = LockedTTLCache(maxsize=8, ttl=3600.0)


def _normalize_history_df(raw: Any, interval: str) -> pd.DataFrame | Dict[str, Any]:
    """Convert raw list-of-dicts or broker DataFrame into IST-indexed DataFrame."""
    if isinstance(raw, pd.DataFrame):
        df = raw.copy()
    elif isinstance(raw, list) and raw:
        df = pd.DataFrame(raw)
    else:
        return {"status": "error", "message": "No historical data"}

    if df.empty or "timestamp" not in df.columns:
        return {"status": "error", "message": "No historical data"}

    if pd.api.types.is_numeric_dtype(df["timestamp"]):
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s", errors="coerce")
    else:
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")

    if interval not in ("D", "W", "M") and df["timestamp"].notna().any():
        if df["timestamp"].dt.tz is None:
            df["timestamp"] = df["timestamp"].dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
        else:
            df["timestamp"] = df["timestamp"].dt.tz_convert("Asia/Kolkata")

    df = df.dropna(subset=["timestamp"]).set_index("timestamp").sort_index()
    return df[~df.index.duplicated(keep="first")]


class InternalOpenAlgoClient:
    """
    In-process OpenAlgo SDK-compatible client adapter.
    Calls HP Algo service functions directly so Flask handlers never make
    blocking self-HTTP requests back into the same worker.
    """

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self._handler_lock = threading.Lock()
        self._cached_creds: Optional[Tuple[str, Optional[str], str]] = None
        self._cached_handler: Any = None
        self._cached_broker: str = ""

    def _get_broker_data_handler(self) -> Tuple[Optional[Any], str, Optional[Tuple[Dict[str, Any], int]]]:
        """Resolve and cache BrokerData instance while validating current auth tokens."""
        auth_token, feed_token, broker_name = get_auth_token_broker(
            self.api_key, include_feed_token=True
        )
        if auth_token is None or not broker_name:
            return None, "", ({"status": "error", "message": "Invalid openalgo apikey"}, 403)

        creds = (auth_token, feed_token, broker_name)
        with self._handler_lock:
            if self._cached_creds == creds and self._cached_handler is not None:
                return self._cached_handler, self._cached_broker, None

            broker_module = import_broker_module(broker_name)
            if broker_module is None:
                return None, broker_name, (
                    {"status": "error", "message": "Broker-specific module not found"},
                    404,
                )

            if hasattr(broker_module.BrokerData.__init__, "__code__"):
                param_count = broker_module.BrokerData.__init__.__code__.co_argcount
                if param_count > 2:
                    handler = broker_module.BrokerData(auth_token, feed_token)
                else:
                    handler = broker_module.BrokerData(auth_token)
            else:
                handler = broker_module.BrokerData(auth_token)

            self._cached_creds = creds
            self._cached_handler = handler
            self._cached_broker = broker_name
            return handler, broker_name, None

    def expiry(self, *, symbol: str, exchange: str, instrumenttype: str) -> Dict[str, Any]:
        _, resp, _ = get_expiry_dates(
            symbol=symbol,
            exchange=exchange,
            instrumenttype=instrumenttype,
            api_key=self.api_key,
        )
        return resp

    def instruments(self, *, exchange: Optional[str] = None) -> pd.DataFrame | Dict[str, Any]:
        ok, resp, _status, _headers = get_instruments(
            exchange=exchange,
            api_key=self.api_key,
            format="json",
        )
        if not ok or not isinstance(resp, dict):
            return resp if isinstance(resp, dict) else {"status": "error", "message": "Failed to load instruments"}
        rows = resp.get("data", [])
        if not rows:
            return {"status": "error", "message": "No instruments found"}
        return pd.DataFrame(rows)

    def multiquotes(
        self,
        *,
        symbols: List[Dict[str, str]],
        prevalidated: bool = True,
    ) -> Dict[str, Any]:
        """
        Fetch batch quotes. When `prevalidated=True`, bypasses redundant per-symbol
        SQLite `validate_symbols_bulk()` checks and invokes the broker's native
        `get_multiquotes()` directly on already-resolved contract symbols.
        """
        if not symbols:
            return {"status": "success", "results": []}

        if prevalidated:
            data_handler, _broker, err = self._get_broker_data_handler()
            if err is not None:
                resp, status = err
                out = dict(resp)
                out["status_code"] = status
                return out
            if hasattr(data_handler, "get_multiquotes"):
                results: List[Dict[str, Any]] = []
                clean_symbols: List[Dict[str, str]] = []
                for item in symbols:
                    sym = str(item.get("symbol", "")).strip()
                    ex = str(item.get("exchange", "")).strip().upper()
                    if not sym or ex not in VALID_EXCHANGES:
                        results.append(
                            {
                                "symbol": sym,
                                "exchange": ex,
                                "error": f"Invalid symbol/exchange '{ex}:{sym}'",
                            }
                        )
                    else:
                        clean_symbols.append({"symbol": sym, "exchange": ex})
                if not clean_symbols:
                    return {"status": "success", "results": results}
                try:
                    quotes = data_handler.get_multiquotes(clean_symbols)
                    if isinstance(quotes, list):
                        return {"status": "success", "results": results + quotes}
                except BrokerBusyError as exc:
                    _, resp, status = broker_busy_result(
                        exc, f"Multi-quote request for {len(clean_symbols)} symbols"
                    )
                    out = dict(resp)
                    out["status_code"] = status
                    return out
                except Exception as exc:
                    logger.debug(f"Fast multiquotes path falling back to service validation: {exc}")

        _, resp, status = get_multiquotes(symbols=symbols, api_key=self.api_key)
        if is_broker_busy(status):
            resp = dict(resp)
            resp["status_code"] = status
        return resp

    def history(
        self,
        *,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: str,
        end_date: str,
        source: str = "api",
    ) -> pd.DataFrame | Dict[str, Any]:
        ok, resp, _status = get_history(
            symbol=symbol,
            exchange=exchange,
            interval=interval,
            start_date=start_date,
            end_date=end_date,
            api_key=self.api_key,
            source=source,
        )
        if not ok or not isinstance(resp, dict) or not resp.get("data"):
            return resp if isinstance(resp, dict) else {"status": "error", "message": "No history data"}

        return _normalize_history_df(resp["data"], interval)

    def oi_history(
        self,
        *,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: str,
        end_date: str,
        background: bool = False,
    ) -> pd.DataFrame | Dict[str, Any]:
        """
        Fetch historical OI series ONLY (`BrokerData.get_oi_history` / Angel `getOIData`),
        cutting historical API calls in half when option OHLC candles are not required.
        """
        data_handler, _broker, err = self._get_broker_data_handler()
        if err is not None:
            return err[0]

        if hasattr(data_handler, "get_oi_history"):
            try:
                _enforce_rate_limit(background=background)
                df = data_handler.get_oi_history(symbol, exchange, interval, start_date, end_date)
                if isinstance(df, pd.DataFrame):
                    return _normalize_history_df(df, interval)
            except BrokerBusyError as exc:
                _, resp, _status = broker_busy_result(
                    exc, f"OI history request for {exchange}:{symbol}"
                )
                return resp
            except Exception as exc:
                logger.warning(f"Error in broker.get_oi_history for {exchange}:{symbol}: {exc}")
                return {"status": "error", "message": str(exc)}

        return self.history(
            symbol=symbol,
            exchange=exchange,
            interval=interval,
            start_date=start_date,
            end_date=end_date,
            source="api",
        )


def _get_or_create_engine(underlying: str, exchange: str, api_key: str) -> OITimeMachineEngine:
    u_ex, o_ex = resolve_exchanges(underlying, exchange)
    key = (underlying.strip().upper(), o_ex)

    def _build() -> OITimeMachineEngine:
        cfg = OITimeMachineConfig(
            underlying=key[0],
            exchange=o_ex,
            underlying_exchange=u_ex,
            api_key=api_key,
            enable_db=True,
            use_hybrid_cache=True,
            current_expiry_only=False,
            discover_all_expiries=True,
            compute_greeks=False,
            prune_inactive_strikes=True,
        )
        client = InternalOpenAlgoClient(api_key)
        return OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)

    eng: OITimeMachineEngine = _ENGINES.get_or_load(key, _build)
    if isinstance(eng.adapter.client, InternalOpenAlgoClient):
        eng.adapter.client.api_key = api_key
    return eng


def run_live_scan(
    underlying: str,
    exchange: str,
    api_key: str,
    *,
    force_refresh_universe: bool = False,
    chart_interval: str = "3m",
    target_expiry: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any], int]:
    """Run one live scan for the selected expiry with L1 RAM + L2 DuckDB write-through."""
    try:
        eng = _get_or_create_engine(underlying, exchange, api_key)
        eng._ensure_universe_fresh(force_refresh=force_refresh_universe)
        if not eng.expiry_slots:
            return (
                False,
                {
                    "status": "error",
                    "message": f"No active F&O expiries found for {eng.config.underlying} on {eng.config.exchange}. Ensure master contracts are downloaded.",
                },
                404,
            )
        persist_flag = eng.db is not None
        snap = eng.capture_live_snapshot(persist=persist_flag, target_expiry=target_expiry)
        payload = snap.to_dict()
        payload["status"] = "success"
        payload["timestamps"] = (
            eng.db.list_timestamps(eng.config.underlying, limit=300)
            if eng.db is not None
            else eng.memory.list_timestamps(eng.config.underlying, limit=300)
        )
        payload["available_expiries"] = [e.to_dict() for e in eng.expiry_slots]
        payload["chart_patch"] = eng.build_live_chart_patch(snap, interval=chart_interval)
        payload["universe_size"] = len(eng.universe)
        payload["backfill_status"] = eng.get_backfill_status()
        payload["data_health"] = snap.data_health or eng.latest_data_health or payload["chart_patch"].get("data_health")
        payload["storage"] = {
            "mode": "HYBRID" if eng._is_hybrid_active() else ("DB" if eng.db is not None else "MEMORY"),
            "source": "LIVE->DB+RAM" if persist_flag else "LIVE->RAM",
            "db_enabled": eng.db is not None,
            "db_persisted": bool(persist_flag and (payload["data_health"] or {}).get("persisted", True)),
        }
        return True, payload, 200
    except Exception as exc:
        logger.exception(f"Error running OI Time Machine live scan: {exc}")
        return False, {"status": "error", "message": str(exc)}, 500


def get_snapshot_view(
    underlying: str,
    exchange: str,
    api_key: str,
    *,
    as_of: Optional[int] = None,
    target_expiry: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any], int]:
    """Return latest in-memory snapshot for selected expiry or reconstruct `as_of` if DB active."""
    try:
        eng = _get_or_create_engine(underlying, exchange, api_key)
        if as_of is not None:
            snap = eng.time_travel_as_of(int(as_of))
        else:
            slot = eng._resolve_target_slot(target_expiry) if target_expiry else None
            snap = eng._snapshots_by_expiry.get(slot.expiry) if slot is not None else None
            if snap is None and eng.db is not None and target_expiry:
                snap = eng.hydrate_latest_snapshot_for_expiry(target_expiry)
            if snap is None:
                snap = eng.latest_snapshot
            if snap is None and eng.db is not None:
                snap = eng.hydrate_latest_snapshot_for_expiry()

        if snap is None:
            return (
                False,
                {
                    "status": "error",
                    "message": "No snapshots recorded yet in OI Time Machine memory.",
                },
                404,
            )
        payload = snap.to_dict()
        payload["status"] = "success"
        payload["is_time_travel"] = as_of is not None
        payload["timestamps"] = (
            eng.db.list_timestamps(eng.config.underlying, limit=300)
            if eng.db is not None
            else eng.memory.list_timestamps(eng.config.underlying, limit=300)
        )
        payload["available_expiries"] = [e.to_dict() for e in eng.expiry_slots] if eng.expiry_slots else payload.get("expiries", [])
        if not payload.get("data_health") and eng.latest_data_health:
            payload["data_health"] = eng.latest_data_health
        return True, payload, 200
    except Exception as exc:
        logger.exception(f"Error retrieving OI Time Machine snapshot: {exc}")
        return False, {"status": "error", "message": str(exc)}, 500


def get_timeline_timestamps(
    underlying: str,
    exchange: str,
    api_key: str,
    *,
    trading_date: Optional[str] = None,
    limit: int = 300,
) -> Tuple[bool, Dict[str, Any], int]:
    try:
        eng = _get_or_create_engine(underlying, exchange, api_key)
        stamps = (
            eng.db.list_timestamps(eng.config.underlying, trading_date=trading_date, limit=limit)
            if eng.db is not None
            else eng.memory.list_timestamps(eng.config.underlying, trading_date=trading_date, limit=limit)
        )
        return True, {"status": "success", "timestamps": stamps}, 200
    except Exception as exc:
        logger.exception(f"Error listing OI Time Machine timestamps: {exc}")
        return False, {"status": "error", "message": str(exc)}, 500


def get_strike_state_view(
    underlying: str,
    exchange: str,
    strike: float,
    api_key: str,
    *,
    expiry: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any], int]:
    """Return past-to-current state machine details & timeline for one strike."""
    try:
        eng = _get_or_create_engine(underlying, exchange, api_key)
        if eng.latest_snapshot is None:
            if eng._is_hybrid_active():
                eng.hydrate_latest_snapshot_for_expiry(expiry)
            else:
                eng.hydrate_from_history()
        details = eng.get_strike_state_details(strike, expiry=expiry)
        details["status"] = "success"
        return True, details, 200
    except Exception as exc:
        logger.exception(f"Error retrieving strike state details: {exc}")
        return False, {"status": "error", "message": str(exc)}, 500


def run_historical_backfill(
    underlying: str,
    exchange: str,
    api_key: str,
    *,
    days_back: int = 3,
    interval: str = "3m",
    top_strikes: int = 18,
    strikes_filter: Optional[List[float]] = None,
    current_expiry_only: bool = True,
    target_expiry: Optional[str] = None,
    force_refresh: bool = False,
    oi_only: bool = True,
    progressive: bool = True,
) -> Tuple[bool, Dict[str, Any], int]:
    """On-demand past OI (+ spot) sync into Hybrid L1 (RAM) + L2 (DuckDB)."""
    try:
        eng = _get_or_create_engine(underlying, exchange, api_key)
        if eng.db is None or eng._is_hybrid_active():
            sync_res = eng.sync_memory_window(
                interval=interval,
                target_expiry=target_expiry or ("CURRENT" if current_expiry_only else None),
                action="ensure_live",
                force_refresh=force_refresh,
                top_strikes_per_expiry=top_strikes,
                strikes_filter=strikes_filter,
            )
            chart_ivl = interval if interval in ("1m", "3m", "5m") else "3m"
            chart_chk = eng.get_live_chart_payload(
                interval=chart_ivl,
                target_expiry=sync_res.get("expiry") or target_expiry,
                action="load",
                bars_limit=800,
                refresh_spot=False,
            )
            bf_status = eng.get_backfill_status()
            out = {
                "status": "success",
                "expiry": sync_res.get("expiry", ""),
                "contracts_fetched": sync_res.get("contracts_fetched", bf_status.get("contracts_fetched", 0)),
                "db_rows_written": sync_res.get("db_rows_written", 0),
                "oi_only": True,
                "phase": bf_status.get("phase", "complete"),
                "wings_pending": bf_status.get("wings_pending", False),
                "data_health": chart_chk.get("data_health"),
                "storage": chart_chk.get("storage"),
            }
            return True, out, 200
        result = eng.backfill_from_openalgo_history(
            days_back=days_back,
            interval=interval,
            top_strikes_per_expiry=top_strikes,
            strikes_filter=strikes_filter,
            current_expiry_only=current_expiry_only,
            force_refresh=force_refresh,
            oi_only=oi_only,
            progressive=progressive,
        )
        if result.get("status") == "success":
            chart_ivl = interval if interval in ("1m", "3m", "5m") else "3m"
            chart_chk = eng.get_live_chart_payload(
                interval=chart_ivl,
                expiry_tier="CURRENT" if current_expiry_only else "ALL",
                bars_limit=300,
                refresh_spot=False,
            )
            result["data_health"] = chart_chk.get("data_health")
        status_code = 200 if result.get("status") == "success" else 404
        return result.get("status") == "success", result, status_code
    except Exception as exc:
        logger.exception(f"Error during OI Time Machine backfill: {exc}")
        return False, {"status": "error", "message": str(exc)}, 500


def get_chart_view(
    underlying: str,
    exchange: str,
    api_key: str,
    *,
    interval: str = "3m",
    expiry_tier: str = "CURRENT",
    target_expiry: Optional[str] = None,
    action: str = "ensure_live",
    before_ts: Optional[int] = None,
    bars_limit: int = 800,
    refresh_spot: bool = False,
) -> Tuple[bool, Dict[str, Any], int]:
    """Return `1m`/`3m` Spot candles + selected expiry OI; supports `scroll_left` & delta sync."""
    try:
        eng = _get_or_create_engine(underlying, exchange, api_key)
        if eng.latest_snapshot is None and eng.db is not None and not eng._is_hybrid_active():
            eng.hydrate_from_history()
        payload = eng.get_live_chart_payload(
            interval=interval,
            expiry_tier=expiry_tier,
            target_expiry=target_expiry,
            action=action,
            before_ts=before_ts,
            bars_limit=bars_limit,
            refresh_spot=refresh_spot,
        )
        payload["status"] = "success"
        return True, payload, 200
    except Exception as exc:
        logger.exception(f"Error building OI Time Machine chart bundle: {exc}")
        return False, {"status": "error", "message": str(exc)}, 500
